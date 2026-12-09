from types import SimpleNamespace as NS
from unittest import mock
import unittest

import discord

from factories import make_scope
from panoptibot.ingest.discord_adapter import DiscordHistorySource


class ThreadAsyncIter:
    def __init__(self, items=(), exc: Exception | None = None) -> None:
        self.items, self.exc = list(items), exc

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.exc is not None:
            raise self.exc
        if not self.items:
            raise StopAsyncIteration
        return self.items.pop(0)


def text_channel(channel_id: int, *, archived) -> mock.Mock:
    channel = mock.Mock(spec=discord.TextChannel)
    channel.id, channel.name, channel.parent_id, channel.category_id = channel_id, f"c{channel_id}", None, 1
    channel.threads = []
    channel.archived_threads = lambda limit=None: archived
    return channel


class ChannelsTest(unittest.IsolatedAsyncioTestCase):
    async def test_one_forbidden_channel_does_not_hide_the_others(self) -> None:
        forbidden = discord.Forbidden(NS(status=403, reason="Forbidden"), "Missing Access")
        bad = text_channel(100, archived=ThreadAsyncIter(exc=forbidden))
        good = text_channel(200, archived=ThreadAsyncIter())
        guild = NS(get_channel={100: bad, 200: good}.get)
        scope = make_scope(include=frozenset({100, 200}))
        source = DiscordHistorySource(NS(get_guild=lambda _id: guild), scope)
        found = await source.channels()
        self.assertEqual([c.id for c in found], [100, 200])


if __name__ == "__main__":
    unittest.main()
