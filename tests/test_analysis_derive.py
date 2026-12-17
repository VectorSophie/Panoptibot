"""Spec 2, sections 6.4 and 6.5: vectors, subtopics and titles. Synthetic messages, a tag-based fake
encoder (one direction per leading tag) and an in-memory stand-in for Qdrant."""
import re
import unittest
from datetime import UTC, datetime, timedelta
from unittest import mock

import numpy as np

from panoptibot.analysis import derive as D
from dbtest import requires_db
from test_analysis_pipeline import ANN, BEN, CHANNEL, P, PipelineFixture, S, TagModel, rows

DIM = 16


def encode(texts: list[str]) -> np.ndarray:
    out = np.zeros((len(texts), DIM), dtype=np.float32)
    for k, t in enumerate(texts):
        body = t.split("Query:", 1)[-1]
        body = re.sub(r"^[^:]+: (?=\w+:)", "", body)          # graph text: drop the author name
        tag = body.split(":", 1)[0]
        out[k, sum(map(ord, tag)) % (DIM - 1)] = 1.0
        out[k, DIM - 1] = 0.3 * ((k * 7919) % 5) / 5           # a little per-message variation
    return out / np.linalg.norm(out, axis=1, keepdims=True)


class FakeQdrant:
    def __init__(self) -> None:
        self.points: dict[int, dict] = {}

    def patch(self):
        return mock.patch.multiple(
            D.V, ensure_collection=lambda *a: None,
            point_ids=lambda *a, **k: set(self.points),
            upsert_points=lambda u, k, pts: self.points.update({p["id"]: p for p in pts}),
            delete_points=lambda u, k, ids: [self.points.pop(i, None) for i in ids],
            set_conversation=lambda u, k, c, ids: [self.points[i]["payload"].update(conversation=c) for i in ids])


class PureTest(unittest.TestCase):
    def test_subtopics_split_two_semantic_threads(self) -> None:
        ids = list(range(1, 25))
        vecs = encode([f"{'a' if i % 2 else 'b'}: m" for i in ids])
        levels = D.subtopic_levels(ids, {3: 1}, vecs)
        self.assertEqual(len(levels), len(D.RESOLUTIONS))
        for groups in levels:
            for g in groups:                                   # no group mixes the two threads
                self.assertEqual(len({i % 2 for i in g}), 1)
        self.assertGreaterEqual(len(levels[1]), 2)


class TitleModel:
    def __init__(self, evidence: list[int]) -> None:
        self.evidence, self.prompts = evidence, []

    async def json(self, prompt, schema, *, think, max_tokens, temperature=0.0):
        self.prompts.append(prompt)
        return {"title": "synthetic title", "description": "synthetic description", "evidence": self.evidence,
                "subtopics": [{"group": 0, "title": "first group"}]}


@requires_db
class DeriveDbTest(PipelineFixture):
    async def assign_all(self, model=None) -> int:
        run_id, _, _ = await self.run_stream(model or TagModel())
        return run_id

    async def test_vectors_written_payloads_updated_and_swept(self) -> None:
        for mid, text in ((1, "a: x"), (2, "b: y"), (3, "a: z")):
            await self.post(mid, text)
        run_id = await self.assign_all()
        q = FakeQdrant()
        with q.patch():
            stats = await D.sync_vectors(self.conn, encode, DIM, "q", "k", run_id)
            self.assertEqual(stats["vectors_written"], 3)
            self.assertEqual({p["id"]: p["payload"]["container"] for p in q.points.values()}, {1: 100, 2: 100, 3: 100})
            self.assertEqual(q.points[1]["payload"]["conversation"], q.points[3]["payload"]["conversation"])
            q.points[99] = {"id": 99, "payload": {}}                           # a point whose message is gone
            run2 = await S.begin_run(self.conn, "rebuild", config={})
            await P.rebuild(self.conn, TagModel(merge_all=True), run2, CHANNEL.id, datetime.min.replace(tzinfo=UTC),
                            datetime.now(UTC), P.Tally())
            stats = await D.sync_vectors(self.conn, encode, DIM, "q", "k", run2)
            self.assertEqual(await D.sweep_vectors(self.conn, "q", "k"), {"vectors_swept": 1})
        self.assertEqual(stats["vectors_written"], 0)
        self.assertEqual(stats["vector_payloads_updated"], 3)
        self.assertEqual(len({p["payload"]["conversation"] for p in q.points.values()}), 1)

    async def test_subtopics_relations_and_titles(self) -> None:
        for mid in range(1, 25):
            await self.post(mid, f"{'a' if mid % 2 else 'b'}: m{mid}", ANN if mid % 3 else BEN)
        for mid in range(30, 34):
            await self.post(mid, "c: other")
        run_id = await self.assign_all(TagModel(merge_all=True))
        touched = await D.touched_conversations(self.conn)
        self.assertEqual(len(touched), 1)                                    # merge_all: one conversation
        stats = await D.write_subtopics(self.conn, encode, run_id, touched)
        self.assertEqual(stats["conversations_with_subtopics"], 1)
        self.assertGreaterEqual(stats["subtopics_level1"], 2)
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.subtopics WHERE level = 1"
                                               " AND parent_id IS NULL"), [(0,)])
        model = TitleModel(evidence=[1, 2, 999])
        stats = await D.write_titles(self.conn, model, run_id, touched)
        self.assertEqual((stats["titles_written"], stats["subtopic_titles"]), (1, 1))
        self.assertNotIn("m1\n", model.prompts[0].split("[1] ", 1)[0])       # numbered locally, not by message id
        self.assertEqual(await D.touched_conversations(self.conn), [])
        self.assertEqual(await rows(self.conn, "SELECT title, description, text_stale, cardinality(text_source_ids)"
                                               " FROM analysis.conversations WHERE id = %s", touched[0]),
                         [("synthetic title", "synthetic description", False, 28)])
        # ungrounded: no valid evidence, so the description is dropped and the title kept
        await D.write_titles(self.conn, TitleModel(evidence=[999]), run_id, touched)
        self.assertEqual(await rows(self.conn, "SELECT description FROM analysis.conversations WHERE id = %s",
                                    touched[0]), [(None,)])
        # deleting a shown message clears the text through the guard and forget
        await self.admin.execute("UPDATE messages SET deleted_at = now(), content = NULL, raw = NULL,"
                                 " content_state = 'deleted' WHERE id = 2")
        self.assertEqual(await rows(self.conn, "SELECT title, text_stale FROM analysis.conversations WHERE id = %s",
                                    touched[0]), [(None, True)])
        self.assertEqual(await D.touched_conversations(self.conn), touched)


if __name__ == "__main__":
    unittest.main()
