"""How many findings would each family report by chance? Reruns families on shuffled copies of the archive and
prints the counts next to the real ones (numbers only). Writes OBSERVER_DIR/discoveries_null.json.

  habit     each member's reply targets shuffled among their own replies (situations no longer match replies)
  ritual    every message moved by a random -3..+3 days (weeks kept, weekdays broken)
  reaction  each reactor's emoji shuffled among their own reactions
  record    message order within each channel shuffled within the day (chains and rallies broken)
Seeds are fixed; three repeats each.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.observer import facts as F              # noqa: E402
from panoptibot.observer import findings as FD          # noqa: E402

SEED, REPEATS = 20261230, 3


def history(h: F.History, msgs, reactions=None) -> F.History:
    return F.History(h.tz, sorted(msgs, key=lambda m: (m.at, m.id)), h.names, h.channels,
                     h.reactions if reactions is None else reactions)


async def main() -> None:
    tz = ZoneInfo(os.environ.get("SERVER_TZ", "UTC"))
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        h = await F.load(conn, tz)
    names = frozenset(p.lower() for n in h.names.values() for p in n.split() if len(p) >= 3)
    z = FD.Zipf()
    real = {"habit": len(FD.habits(h, names)), "ritual": len(FD.rituals(h, names, z)),
            "reaction": len(FD.reactions(h)), "record": len(FD.records(h))}
    null = {k: [] for k in real}
    for r in range(REPEATS):
        rng = random.Random(SEED + r)
        to = FD.responding_to(h)
        by_author: dict[int, list[int]] = {}
        for mid in to:
            by_author.setdefault(h.by_id[mid].author, []).append(mid)
        shuffled = {}
        for mids in by_author.values():
            targets = [to[m] for m in mids]
            rng.shuffle(targets)
            shuffled.update(zip(mids, targets))
        null["habit"].append(len(FD.habits(h, names, shuffled)))
        moved = history(h, [replace(m, at=m.at + timedelta(days=rng.randint(-3, 3))) for m in h.msgs])
        null["ritual"].append(len(FD.rituals(moved, names, z)))
        per_user: dict[int, list] = {}
        for mid, rs in h.reactions.items():
            for k, (u, e) in enumerate(rs):
                per_user.setdefault(u, []).append((mid, k, e))
        emojis = {u: [e for _, _, e in xs] for u, xs in per_user.items()}
        for u in emojis:
            rng.shuffle(emojis[u])
        rx: dict[int, list] = {mid: list(rs) for mid, rs in h.reactions.items()}
        for u, xs in per_user.items():
            for (mid, k, _), e in zip(xs, emojis[u]):
                rx[mid][k] = (u, e)
        null["reaction"].append(len(FD.reactions(history(h, h.msgs, rx))))
        day: dict[tuple, list] = {}
        for m in h.msgs:
            day.setdefault((m.channel, m.at.date()), []).append(m)
        out = []
        for ms in day.values():
            times = [m.at for m in ms]
            rng.shuffle(ms)
            out += [replace(m, at=t) for m, t in zip(ms, sorted(times))]
        null["record"].append(len(FD.records(history(h, out))))
        print(f"repeat {r + 1}", file=sys.stderr)
    res = {"real": real, "null": null, "repeats": REPEATS, "seed": SEED}
    p = Path(os.environ["OBSERVER_DIR"]) / "discoveries_null.json"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(res, f)
    print(json.dumps(res))


if __name__ == "__main__":
    asyncio.run(main())
