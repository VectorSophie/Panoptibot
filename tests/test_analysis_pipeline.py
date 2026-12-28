"""Spec 2, sections 6.2, 6.6 and 6.7: incremental, resumable, correction-aware assignment against a real database,
run as the restricted analysis role. Messages and the model are synthetic: the fake model joins a message to the
dialogue whose messages share its leading tag ("a: ...") and starts a new one otherwise."""
import json
import time
import unittest
from unittest import mock
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
from psycopg.types.json import Jsonb
from psycopg.conninfo import make_conninfo

from dbtest import fresh_database, requires_db
from factories import CHANNEL, make_author, make_message
from panoptibot.analysis import pipeline as P
from panoptibot.analysis import store as S
from panoptibot.db.roles import ensure_analysis_role
from panoptibot.ingest import store
from test_analysis_role import PASSWORD, analysis_role

BASE = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=3)
ANN, BEN = make_author(10, "ann"), make_author(11, "ben")


def tag(text: str) -> str:
    return text.split(":", 1)[0]


class TagModel:
    def __init__(self, merge_all: bool = False) -> None:
        self.calls, self.merge_all = 0, merge_all

    async def json(self, prompt, schema, *, think, max_tokens):
        self.calls += 1
        target = json.loads(prompt.split("## Target utterance\n", 1)[1].split("\n\n## Subsequent", 1)[0])
        dialogues = json.loads(prompt.split("## Previous dialogues\n", 1)[1].split("\n\n## ", 1)[0])
        if "\n\n## Earlier dialogues\n" in prompt:
            dialogues += json.loads(prompt.rsplit("## Earlier dialogues\n", 1)[1].split("\n\n## Target", 1)[0])
        for d in dialogues:
            if self.merge_all or any(tag(u["message"]) == tag(target["message"]) for u in d["utterances"]):
                return {"is_new_dialogue": False, "dialogue_id": d["dialogue_id"], "reason": "same tag"}
        return {"is_new_dialogue": True, "dialogue_id": "", "reason": "new tag"}


async def rows(conn, query, *params):
    return await (await conn.execute(query, params)).fetchall()


class PipelineFixture(unittest.IsolatedAsyncioTestCase):
    """A fresh database with one channel and the restricted role; tests post synthetic messages."""
    async def asyncSetUp(self) -> None:
        self._role = analysis_role()
        role = await self._role.__aenter__()
        self._db = fresh_database()
        url = await self._db.__aenter__()
        self.admin = await psycopg.AsyncConnection.connect(url, autocommit=True)
        await store.upsert_channel(self.admin, CHANNEL, in_scope=True)
        await ensure_analysis_role(self.admin, PASSWORD, role=role)
        self.conn = await psycopg.AsyncConnection.connect(make_conninfo(url, user=role, password=PASSWORD),
                                                          autocommit=True)

    async def asyncTearDown(self) -> None:
        await self.conn.close()
        await self.admin.close()
        await self._db.__aexit__(None, None, None)
        await self._role.__aexit__(None, None, None)

    async def post(self, mid: int, text: str, author=ANN, reply_to: int | None = None, channel: int = CHANNEL.id) -> None:
        m = replace(make_message(mid, author=author, content=text, channel_id=channel),
                    created_at=BASE + timedelta(minutes=mid), reply_to_id=reply_to)
        await store.upsert_message(self.admin, m, gate_open=True, source="live")

    async def run_stream(self, model, **kw) -> tuple[int, P.Tally, bool]:
        run_id = await S.begin_run(self.conn, "nightly", config=P.run_config("test-model"))
        await P.start_container(self.conn, CHANNEL.id, BASE - timedelta(days=1))
        tally = P.Tally()
        done = await P.stream(self.conn, model, run_id, CHANNEL.id, tally, **kw)
        return run_id, tally, done

    async def groups(self) -> dict[str, set[int]]:
        out: dict[str, set[int]] = {}
        for mid, cid in await rows(self.conn, "SELECT message_id, conversation_id FROM analysis.assignments"):
            out.setdefault(cid, set()).add(mid)
        return out



@requires_db
class PipelineTest(PipelineFixture):
    async def test_stream_assigns_resumes_and_flips_ambient_seed(self) -> None:
        for mid, text, who in ((1, "lol", ANN), (2, "a: first", BEN), (3, "b: other", ANN), (4, "a: second", ANN),
                               (5, "b: more", BEN)):
            await self.post(mid, text, who)
        model = TagModel()
        _, tally, done = await self.run_stream(model)
        self.assertTrue(done)
        self.assertEqual(sorted(map(sorted, (await self.groups()).values())), [[1], [2, 4], [3, 5]])
        self.assertEqual(tally.counts["assigned"], 5)
        self.assertEqual(await rows(self.conn, "SELECT decision FROM analysis.assignments WHERE message_id = 1"),
                         [("ambient",)])
        self.assertEqual(await rows(self.conn, "SELECT assigned_through FROM analysis.containers"), [(5,)])
        # nothing new: no model calls; then only the new messages are assigned, joining existing conversations
        before = model.calls
        await self.run_stream(model)
        self.assertEqual(model.calls, before)
        await self.post(6, "lol: yes", BEN)  # joins the ambient seed, which becomes a real conversation start
        await self.post(7, "b: again", BEN, reply_to=3)
        _, tally, _ = await self.run_stream(model)
        self.assertEqual(model.calls - before, 2)
        self.assertEqual(sorted(map(sorted, (await self.groups()).values())), [[1, 6], [2, 4], [3, 5, 7]])
        self.assertEqual(await rows(self.conn, "SELECT decision FROM analysis.assignments WHERE message_id = 1"),
                         [("new",)])
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.reply_links"), [(1,)])
        from scripts.analysis import stats
        got = await stats(self.conn.info.dsn + " password=" + PASSWORD)
        self.assertEqual({k: got[k] for k in ("assignments", "decision_ambient", "replies_both_assigned", "reply_links",
                                                "replies_same_conversation", "size_max", "backlog_phase_a")},
                         {"assignments": 7, "decision_ambient": 0, "replies_both_assigned": 1, "reply_links": 1,
                          "replies_same_conversation": 1, "size_max": 3, "backlog_phase_a": 0})

    async def test_deadline_stops_and_next_run_continues(self) -> None:
        for mid in range(1, 4):
            await self.post(mid, f"a: m{mid}")
        _, tally, done = await self.run_stream(TagModel(), deadline=time.monotonic() - 1)
        self.assertFalse(done)
        self.assertEqual(tally.counts["assigned"], 0)
        _, tally, done = await self.run_stream(TagModel())
        self.assertTrue(done)
        self.assertEqual(tally.counts["assigned"], 3)

    async def test_reconcile_assigns_late_and_edited_messages(self) -> None:
        for mid, text in ((1, "a: x"), (2, "b: y"), (4, "a: z")):
            await self.post(mid, text)
        await self.run_stream(TagModel())
        await self.post(3, "b: late")                                         # behind the cursor
        edited = replace(make_message(4, author=ANN, content="b: edited"), created_at=BASE + timedelta(minutes=4),
                         edited_at=BASE + timedelta(minutes=30))
        await store.upsert_message(self.admin, edited, gate_open=True, source="live")
        self.assertEqual(await rows(self.conn, "SELECT stale FROM analysis.assignments WHERE message_id = 4"), [(True,)])
        run_id = await S.begin_run(self.conn, "nightly", config={})
        tally = P.Tally()
        await P.reconcile(self.conn, TagModel(), run_id, tally)
        self.assertEqual((tally.counts["reconciled_late"], tally.counts["reconciled_stale"]), (1, 1))
        self.assertEqual(sorted(map(sorted, (await self.groups()).values())), [[1], [2, 3, 4]])
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.assignments WHERE stale"), [(0,)])

    async def test_rebuild_keeps_ids_pins_and_records_lineage(self) -> None:
        for mid, text in ((1, "a: x"), (2, "b: y"), (3, "a: z"), (4, "b: w")):
            await self.post(mid, text)
        await self.run_stream(TagModel())
        conv_a, conv_b = [r[0] for r in await rows(
            self.conn, "SELECT conversation_id FROM analysis.assignments WHERE message_id IN (1, 2) ORDER BY message_id")]
        # an admin correction pins message 4 into conversation a
        corr = (await rows(self.admin, "INSERT INTO analysis.corrections (op, args, status, origin) VALUES"
                                       " ('move', '{}', 'accepted', 'admin') RETURNING id"))[0][0]
        await self.admin.execute("UPDATE analysis.assignments SET conversation_id = %s, pinned_by = %s"
                                 " WHERE message_id = 4", (conv_a, corr))
        run_id = await S.begin_run(self.conn, "rebuild", config={})
        stats = await P.rebuild(self.conn, TagModel(), run_id, CHANNEL.id, BASE, BASE + timedelta(hours=1), P.Tally())
        self.assertEqual(await self.groups(), {conv_a: {1, 3, 4}, conv_b: {2}})
        self.assertEqual((stats["inherited_ids"], stats.get("lineage_rows", 0), stats["retired"]), (2, 0, 0))
        # a rebuild that merges everything keeps the larger id, retires the other and records lineage
        run_id = await S.begin_run(self.conn, "rebuild", config={})
        stats = await P.rebuild(self.conn, TagModel(merge_all=True), run_id, CHANNEL.id, BASE,
                                BASE + timedelta(hours=1), P.Tally())
        self.assertEqual(await self.groups(), {conv_a: {1, 2, 3, 4}})
        self.assertEqual(stats["retired"], 1)
        self.assertEqual(await rows(self.conn, "SELECT conversation_id, predecessor_id, kind FROM analysis.lineage"),
                         [(conv_a, conv_b, "rebuild")])
        self.assertEqual(await rows(self.conn, "SELECT status FROM analysis.conversations WHERE id = %s", conv_b),
                         [("retired",)])

    async def test_backfill_phase_b_seam_rebuild_and_autostart(self) -> None:
        for mid, text in ((1, "a: old"), (2, "b: old"), (3, "b: old"), (4, "a: new"), (5, "c: new"), (6, "a: new")):
            await self.post(mid, text)
        model = TagModel()
        run_id = await S.begin_run(self.conn, "backfill", config={})
        await P.start_container(self.conn, CHANNEL.id, BASE + timedelta(minutes=4))        # phase A from message 4
        self.assertEqual(await rows(self.conn, "SELECT assigned_through, seam_id, backfill_complete"
                                               " FROM analysis.containers"), [(3, 3, False)])
        self.assertTrue(await P.stream(self.conn, model, run_id, CHANNEL.id, P.Tally()))
        self.assertEqual(sorted(map(sorted, (await self.groups()).values())), [[4, 6], [5]])
        conv_new_a = (await rows(self.conn, "SELECT conversation_id FROM analysis.assignments WHERE message_id = 4"))[0][0]
        self.assertTrue(await P.stream(self.conn, model, run_id, CHANNEL.id, P.Tally(), phase="b"))
        self.assertEqual(sorted(map(sorted, (await self.groups()).values())), [[1], [2, 3], [4, 6], [5]])
        stats = await P.seam(self.conn, model, run_id, CHANNEL.id, P.Tally())
        # the conversation that crossed the seam joins up; the phase-A-only id is retired with lineage
        self.assertEqual(sorted(map(sorted, (await self.groups()).values())), [[1, 4, 6], [2, 3], [5]])
        self.assertEqual(stats["retired"], 1)
        self.assertEqual(await rows(self.conn, "SELECT predecessor_id FROM analysis.lineage"), [(conv_new_a,)])
        self.assertEqual(await rows(self.conn, "SELECT backfill_complete FROM analysis.containers"), [(True,)])
        # a channel created after the backfill started is picked up from its first message; old ones are not
        new_channel = replace(CHANNEL, id=300, name="new")
        await store.upsert_channel(self.admin, new_channel, in_scope=True)
        await self.post(10, "d: fresh", channel=300)
        await self.admin.execute("UPDATE analysis.containers SET started_at = %s", (BASE + timedelta(minutes=5),))
        self.assertEqual(await P.autostart(self.conn), 1)
        self.assertEqual(await rows(self.conn, "SELECT container_id, assigned_through, backfill_complete"
                                               " FROM analysis.containers ORDER BY 1"), [(100, 6, True), (300, 0, True)])

    async def test_phase_b_in_stages_moves_the_seam_and_obsoletes_changed_proposals(self) -> None:
        tags = ["a: old", "b: old", "a: old", "a: mid", "b: mid", "a: mid", "a: new", "c: new", "a: new"]
        for mid, text in enumerate(tags, start=1):
            await self.post(mid, text)
        model = TagModel()
        run_id = await S.begin_run(self.conn, "backfill", config={})
        await P.start_container(self.conn, CHANNEL.id, BASE + timedelta(minutes=7))        # phase A from message 7
        self.assertTrue(await P.stream(self.conn, model, run_id, CHANNEL.id, P.Tally()))
        conv7 = (await rows(self.conn, "SELECT conversation_id FROM analysis.assignments WHERE message_id = 7"))[0][0]
        (aid,), = await rows(self.admin, "INSERT INTO analysis.audits (conversation_id, run_id, model, verdict, kind)"
                                         f" VALUES ({conv7}, {run_id}, 'judge', 'over_merged', 'coherence') RETURNING id")
        await self.admin.execute("INSERT INTO analysis.corrections (op, args, audit_id) VALUES ('split', %s, %s)",
                                 (Jsonb({"member": 7, "leaving": [9]}), aid))
        # stage 1: from message 4 up to the seam; older history stays untouched
        self.assertEqual(await P.stage_floor(self.conn, CHANNEL.id, BASE + timedelta(minutes=4)), 3)
        self.assertTrue(await P.stream(self.conn, model, run_id, CHANNEL.id, P.Tally(), phase="b"))
        stats = await P.seam(self.conn, model, run_id, CHANNEL.id, P.Tally(), floor=3)
        self.assertEqual(sorted(map(sorted, (await self.groups()).values())), [[4, 6, 7, 9], [5], [8]])
        self.assertEqual(await rows(self.conn, "SELECT seam_id, backfill_through, backfill_complete"
                                               " FROM analysis.containers"), [(3, 0, False)])
        self.assertEqual(stats["proposals_obsoleted"], 1)                  # its conversation changed at the seam
        (status, args), = await rows(self.admin, "SELECT status, args FROM analysis.corrections")
        self.assertEqual((status, args["obsoleted"]["previous_status"], args["leaving"]), ("obsolete", "proposed", [9]))
        # the same stage again finds nothing to do
        self.assertIsNone(await P.stage_floor(self.conn, CHANNEL.id, BASE + timedelta(minutes=4)))
        # stage 2: everything older; it reaches the first message, so the backfill completes
        self.assertEqual(await P.stage_floor(self.conn, CHANNEL.id, BASE), 0)
        self.assertTrue(await P.stream(self.conn, model, run_id, CHANNEL.id, P.Tally(), phase="b"))
        await P.seam(self.conn, model, run_id, CHANNEL.id, P.Tally(), floor=0)
        self.assertEqual(sorted(map(sorted, (await self.groups()).values())), [[1, 3, 4, 6, 7, 9], [2, 5], [8]])
        self.assertEqual(await rows(self.conn, "SELECT backfill_complete FROM analysis.containers"), [(True,)])
        self.assertIsNone(await P.stage_floor(self.conn, CHANNEL.id, BASE))

    async def test_a_stage_in_parallel_lanes_matches_one_lane(self) -> None:
        tags = ["a", "b", "a", "b", "a", "c", "a", "b", "c", "a", "b", "a"]
        for mid, t in enumerate(tags, start=1):
            await self.post(mid, f"{t}: m{mid}")
        model = TagModel()
        run_id = await S.begin_run(self.conn, "backfill", config={})
        await P.start_container(self.conn, CHANNEL.id, BASE + timedelta(minutes=11))      # phase A from message 11
        self.assertTrue(await P.stream(self.conn, model, run_id, CHANNEL.id, P.Tally()))
        floor = await P.stage_floor(self.conn, CHANNEL.id, BASE)
        with mock.patch.object(P, "LANE_MIN", 3), mock.patch.object(P, "LANE_DAYS", 3 / 1440):    # 3-minute lanes
            bounds = await P.lane_bounds(self.conn, CHANNEL.id, BASE)
        self.assertEqual(bounds, [(0, 2), (2, 5), (5, 8), (8, 10)])                         # cuts at fixed times
        # the last lane first and one lane stopped half way: order and interruption do not matter
        self.assertTrue(await P.stream(self.conn, model, run_id, CHANNEL.id, P.Tally(), phase="b", lane=bounds[3]))
        self.assertFalse(await P.stream(self.conn, model, run_id, CHANNEL.id, P.Tally(), phase="b", lane=bounds[1],
                                        deadline=0.0))
        for b in bounds[:3]:
            self.assertTrue(await P.stream(self.conn, model, run_id, CHANNEL.id, P.Tally(), phase="b", lane=b))
        self.assertEqual(await rows(self.conn, "SELECT backfill_through FROM analysis.containers"), [(0,)])  # untouched
        stats = await P.finish_lanes(self.conn, model, run_id, CHANNEL.id, bounds, P.Tally())
        self.assertEqual(stats["lane_cuts_rebuilt"], 3)
        await P.seam(self.conn, model, run_id, CHANNEL.id, P.Tally(), floor=floor)
        by_tag = sorted(sorted(m for m, t in enumerate(tags, start=1) if t == x) for x in "abc")
        self.assertEqual(sorted(map(sorted, (await self.groups()).values())), by_tag)        # stitched across the cuts
        self.assertEqual(await rows(self.conn, "SELECT backfill_complete FROM analysis.containers"), [(True,)])

    async def test_nothing_starts_before_a_backfill(self) -> None:
        await self.post(1, "a: x")
        self.assertEqual(await P.autostart(self.conn), 0)

    async def test_housekeeping_expires_reasons_and_removes_empty_conversations(self) -> None:
        await self.post(1, "a: x")
        run_id, _, _ = await self.run_stream(TagModel())
        await self.admin.execute("UPDATE analysis.assignments SET assigned_at = now() - interval '31 days'")
        await self.conn.execute("INSERT INTO analysis.conversations (container_id, run_id) VALUES (100, %s)", (run_id,))
        self.assertEqual(await P.housekeeping(self.conn, run_id),
                         {"reasons_expired": 1, "empty_conversations_removed": 1})
        self.assertEqual(await rows(self.conn, "SELECT count(*) FROM analysis.conversations"), [(1,)])


class MatchIdsTest(unittest.TestCase):
    def test_overlap_rules(self) -> None:
        old = {1: 10, 2: 10, 3: 10, 4: 20, 5: 20}
        self.assertEqual(P.match_ids({1: -1, 2: -1, 3: -1, 4: -2, 5: -2}, old), {-1: 10, -2: 20})
        # a split: the larger part keeps the id, the smaller part is new
        self.assertEqual(P.match_ids({1: -1, 2: -1, 3: -2, 4: -3, 5: -3}, old), {-1: 10, -3: 20})
        # clusters that joined a context conversation never take another id, and that id is not reused
        self.assertEqual(P.match_ids({1: 10, 2: -1, 3: -1, 4: -2, 5: -2}, old), {-2: 20})
        # unless the only message there is pinned
        self.assertEqual(P.match_ids({1: 10, 2: -1, 3: -1, 4: -2, 5: -2}, old, frozenset({1})), {-1: 10, -2: 20})


if __name__ == "__main__":
    unittest.main()
