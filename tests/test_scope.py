from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import mkdtemp
import unittest

import psycopg

from dbtest import fresh_database, requires_db
from factories import make_scope
from panoptibot.scope.gate import GateAction, advance_gate, load_gate, next_gate_action
from panoptibot.scope.policy import (
    ScopeError,
    channel_in_scope,
    content_state_for,
    load_scope,
    render_policy,
    split_message,
)

VALID = """
version = 3
approved = true
guild_id = 1
announce_channel_id = 2
notice_days = 7
[channels]
include = [100, 200]
exclude_categories = [900]
[processing]
locations = ["bot-host", "gpu-host"]
external_apis = false
publish_model_weights = false
"""

NOW = datetime(2026, 12, 9, tzinfo=UTC)


def write(text: str) -> Path:
    path = Path(mkdtemp()) / "scope.toml"
    path.write_text(text, encoding="utf-8")
    return path


class PolicyTest(unittest.TestCase):
    def test_load_valid(self) -> None:
        loaded = load_scope(write(VALID))
        self.assertEqual(loaded.version, 3)
        self.assertEqual(loaded.include, frozenset({100, 200}))
        self.assertEqual(loaded.exclude_categories, frozenset({900}))

    def test_rejects_external_apis(self) -> None:
        with self.assertRaises(ScopeError):
            load_scope(write(VALID.replace("external_apis = false", "external_apis = true")))

    def test_rejects_unset_ids(self) -> None:
        with self.assertRaises(ScopeError):
            load_scope(write(VALID.replace("guild_id = 1", "guild_id = 0")))

    def test_approved_must_be_a_real_boolean(self) -> None:
        for bad in ('approved = "false"', "approved = 1", 'approved = "true"'):
            with self.assertRaises(ScopeError, msg=bad):
                load_scope(write(VALID.replace("approved = true", bad)))

    def test_processing_flags_must_be_real_booleans(self) -> None:
        with self.assertRaises(ScopeError):
            load_scope(write(VALID.replace("external_apis = false", 'external_apis = "false"')))

    def test_policy_for_a_big_scope_splits_under_the_discord_limit(self) -> None:
        ids = [100000000000000000 + i * 7919 for i in range(135)]
        chunks = split_message(render_policy(make_scope(include=frozenset(ids))))
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 2000 for c in chunks))
        joined = "\n".join(chunks)
        self.assertTrue(all(f"<#{i}>" in joined for i in ids))
        self.assertTrue(all(f"<#{i}>" in c or f"<#{i}" not in c for c in chunks for i in ids))  # no mention is cut

    def test_split_message_prefers_newlines_and_keeps_short_text(self) -> None:
        self.assertEqual(split_message("short"), ["short"])
        self.assertEqual(split_message("aaa\nbbb\nccc", limit=7), ["aaa\nbbb", "ccc"])

    def test_approved_requires_channels(self) -> None:
        with self.assertRaises(ScopeError):
            load_scope(write(VALID.replace("include = [100, 200]", "include = []")))

    def test_channel_in_scope(self) -> None:
        s = load_scope(write(VALID))
        self.assertTrue(channel_in_scope(s, channel_id=100, parent_id=None, category_id=1))
        self.assertTrue(channel_in_scope(s, channel_id=555, parent_id=100, category_id=1))  # thread
        self.assertFalse(channel_in_scope(s, channel_id=300, parent_id=None, category_id=1))
        self.assertFalse(channel_in_scope(s, channel_id=100, parent_id=None, category_id=900))

    def test_content_state_for(self) -> None:
        self.assertEqual(content_state_for(gate_open=True, author_is_bot=False, author_opted_out=False), "stored")
        self.assertEqual(content_state_for(gate_open=False, author_is_bot=False, author_opted_out=False), "pending")
        self.assertEqual(content_state_for(gate_open=True, author_is_bot=True, author_opted_out=False), "withheld")
        self.assertEqual(content_state_for(gate_open=True, author_is_bot=False, author_opted_out=True), "withheld")

    def test_render_policy_fits_one_discord_message(self) -> None:
        text = render_policy(load_scope(write(VALID)))
        self.assertIn("v3", text)
        self.assertIn("<#100>", text)
        self.assertLess(len(text), 2000)
    def test_render_policy_notice_wording(self) -> None:
        seven = render_policy(load_scope(write(VALID)))
        self.assertIn("Text collection starts 7 days after this notice.", seven)
        zero = render_policy(load_scope(write(VALID.replace("notice_days = 7", "notice_days = 0"))))
        self.assertIn("Text collection starts immediately after this notice.", zero)
        self.assertNotIn("0 days", zero)

    def test_notice_days_zero_loads_negative_rejected(self) -> None:
        self.assertEqual(load_scope(write(VALID.replace("notice_days = 7", "notice_days = 0"))).notice_days, 0)
        with self.assertRaises(ScopeError):
            load_scope(write(VALID.replace("notice_days = 7", "notice_days = -1")))


class GateActionTest(unittest.TestCase):
    def action(self, **kwargs: object) -> GateAction:
        values = dict(now=NOW, approved=True, notice_days=7, notice_posted_at=None, content_enabled_at=None)
        values.update(kwargs)
        return next_gate_action(**values)

    def test_sequence(self) -> None:
        self.assertIs(self.action(approved=False), GateAction.WAIT_APPROVAL)
        self.assertIs(self.action(), GateAction.POST_NOTICE)
        self.assertIs(self.action(notice_posted_at=NOW - timedelta(days=6)), GateAction.WAIT_NOTICE)
        self.assertIs(self.action(notice_posted_at=NOW - timedelta(days=7)), GateAction.ENABLE)
        self.assertIs(self.action(notice_posted_at=NOW - timedelta(days=9), content_enabled_at=NOW), GateAction.OPEN)

    def test_zero_notice_days_enables_right_after_notice(self) -> None:
        self.assertIs(
            self.action(notice_days=0, notice_posted_at=NOW, content_enabled_at=None),
            GateAction.ENABLE,
        )

    def test_unapproving_closes_an_open_gate(self) -> None:
        self.assertIs(
            self.action(approved=False, notice_posted_at=NOW, content_enabled_at=NOW),
            GateAction.WAIT_APPROVAL,
        )


@requires_db
class AdvanceGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_full_gate_walk(self) -> None:
        posted: list[str] = []

        async def post(text: str) -> None:
            posted.append(text)

        s = load_scope(write(VALID))
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                self.assertIs(await advance_gate(conn, s, now=NOW, post_notice=post), GateAction.POST_NOTICE)
                self.assertEqual(len(posted), 1)
                self.assertIs(
                    await advance_gate(conn, s, now=NOW + timedelta(days=1), post_notice=post), GateAction.WAIT_NOTICE
                )
                self.assertEqual(len(posted), 1)
                self.assertIs(
                    await advance_gate(conn, s, now=NOW + timedelta(days=7), post_notice=post), GateAction.ENABLE
                )
                self.assertIs(
                    await advance_gate(conn, s, now=NOW + timedelta(days=8), post_notice=post), GateAction.OPEN
                )
                gate = await load_gate(conn, s.version)
        self.assertEqual(gate.content_enabled_at, NOW + timedelta(days=7))

    async def test_zero_notice_days_opens_in_one_call(self) -> None:
        posted: list[str] = []

        async def post(text: str) -> None:
            posted.append(text)

        s = load_scope(write(VALID.replace("notice_days = 7", "notice_days = 0")))
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                self.assertIs(await advance_gate(conn, s, now=NOW, post_notice=post), GateAction.ENABLE)
                self.assertEqual(len(posted), 1)
                self.assertIs(await advance_gate(conn, s, now=NOW, post_notice=post), GateAction.OPEN)
                self.assertEqual(len(posted), 1)

    async def test_revoked_approval_closes_an_open_gate(self) -> None:
        async def post(text: str) -> None:
            pass

        s = load_scope(write(VALID.replace("notice_days = 7", "notice_days = 0")))
        async with fresh_database() as url:
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                await advance_gate(conn, s, now=NOW, post_notice=post)
                revoked = load_scope(write(VALID.replace("approved = true", "approved = false")))
                self.assertIs(await advance_gate(conn, revoked, now=NOW, post_notice=post), GateAction.WAIT_APPROVAL)


if __name__ == "__main__":
    unittest.main()
