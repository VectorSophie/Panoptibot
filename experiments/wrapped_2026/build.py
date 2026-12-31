"""Panoptibot 2026 Wrapped: the annual edition as private drafts (Discord-ready messages, charts, evidence).

  ANALYSIS_ENV_FILE=.env.analysis WRAPPED_DIR=<private dir> python experiments/wrapped_2026/build.py [--synthetic]
      [--no-screen] [--asof ISO]

Reads only the views (through facts.load plus sticker and attachment counts). The year is 1 January 2026 00:00 KST
to the earlier of now (or --asof) and 1 January 2027 00:00 KST; before the cutoff the edition says it is provisional.
Every quoted message goes through the Observer's screen (editor.screen: main screen plus two sampled repeats, the
severe-dissent rule) with its neighbours as context. Screens are cached by candidate and line ids, so the refresh
after midnight screens only what is new. All prose is fixed captions filled in from computed values; no model writes
text. Writes, mode 0600 in a 0700 directory: wrapped.html (preview, exact messages, chart downloads, evidence per
card, coverage, supplement), messages.json, messages.md, charts/*.png, stats.json, screens.json, assets/ (custom
emoji and sticker images from Discord's own CDN, cached). Prints counts only.

--synthetic builds the same edition from generated data (no database, no model, no network) and labels it so; that
is the version anyone may look at to check layout and charts.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import math
import os
import random
import re
import statistics
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from html import escape as _escape
E = lambda x: _escape(str(x))                                     # noqa: E731
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import charts as CH                                              # noqa: E402

from panoptibot.observer import cards as CD                      # noqa: E402
from panoptibot.observer import editor as ED                     # noqa: E402
from panoptibot.observer import facts as F                       # noqa: E402
from panoptibot.observer import findings as FD                   # noqa: E402
from panoptibot.observer import issue as OI                      # noqa: E402
from panoptibot.observer import lore as L                        # noqa: E402

KST = ZoneInfo("Asia/Seoul")
Y0, Y1 = datetime(2026, 1, 1, tzinfo=KST), datetime(2027, 1, 1, tzinfo=KST)
SEED = 20261231
STABLE = datetime(2026, 12, 31, tzinfo=KST)   # uses sampled from before this, so the refresh keeps them
CUSTOM = re.compile(r"<?(a?):?([\w~]{2,32}):(\d{15,22})>?")
MENTION = re.compile(r"<@!?(\d+)>")
URLS = re.compile(r"(?<![<(])(https?://\S+)")
ELIGIBLE = (300, 30)            # messages and active days in the year before a member can hold a distinction
QUOTE_MAX = 280
VOCAB = {"min_people": 5, "min_uses": 40, "max_zipf": 3.0}
NEW = {"after": datetime(2026, 2, 1, tzinfo=KST), "min_uses": 30, "min_people": 4}
GONE = {"q1_min": 30, "q1_people": 3, "ratio": 0.15}


def write(path: Path, data: bytes | str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data.encode() if isinstance(data, str) else data)


# ---------------------------------------------------------------- data

async def load_real():
    import psycopg
    from dotenv import load_dotenv
    load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))
    url = os.environ.get("ANALYSIS_DATABASE_URL") or os.environ["DATABASE_URL"]
    async with await psycopg.AsyncConnection.connect(url) as conn:
        h = await F.load(conn, KST)
        extra = {r[0]: (r[1], list(r[2] or [])) for r in await (await conn.execute(
            "SELECT id, jsonb_array_length(attachment_meta), sticker_ids FROM v_messages WHERE created_at >= %s",
            (Y0 - timedelta(days=1),))).fetchall()}
        cov = await (await conn.execute(
            "SELECT count(*) FILTER (WHERE a.message_id IS NOT NULL), count(*) FROM v_messages m LEFT JOIN"
            " analysis.assignments a ON a.message_id = m.id WHERE m.created_at >= %s", (Y0,))).fetchone()
        timed = await (await conn.execute(
            "SELECT count(*), count(r.reacted_at) FROM v_reactions r JOIN v_messages m ON m.id = r.message_id"
            " WHERE m.created_at >= %s", (Y0,))).fetchone()
    return h, extra, {"graph_assigned": cov[0], "graph_total": cov[1], "reactions": timed[0], "reactions_timed": timed[1]}


def load_synthetic():
    """A made-up server: twelve members, invented words, a busier autumn. Labelled synthetic everywhere."""
    rnd = random.Random(SEED)
    names = {i: f"Member {chr(64 + i)}" for i in range(1, 13)}
    chans = {100 + k: (f"channel-{k}", None) for k in range(5)}
    lexicon = "the a it was so we just lol yes no maybe what that one time again tonight later".split()
    lore = ["blorptastic", "snorkwave", "glimmerjank", "vexbottle", "quorple", "flimbus"]
    msgs, react, extra = [], defaultdict(list), {}
    mid, t = 10_000, datetime(2025, 10, 20, tzinfo=KST)
    weight = {i: rnd.uniform(0.3, 3) for i in names}
    night = {i: rnd.uniform(0, 0.25) for i in names}
    last = None
    while t < datetime(2026, 12, 31, 18, tzinfo=KST):
        season = 1.6 if t.month in (8, 10, 11) else 1.0
        t += timedelta(seconds=rnd.expovariate(season / 140))
        hr = t.astimezone(KST).hour
        a = rnd.choices(list(names), [weight[i] * (night[i] * 6 if hr < 5 else 1) for i in names])[0]
        if 1 <= hr < 8 and rnd.random() > night[a]:
            continue
        words = rnd.choices(lexicon, k=rnd.randint(2, 12))
        if rnd.random() < 0.08:
            k = 0 if t.month < 4 else 3 if t.month > 6 else rnd.randrange(6)
            words.insert(rnd.randrange(len(words) + 1), lore[k] if rnd.random() < 0.7 else rnd.choice(lore))
        mid += 1
        reply = last.id if last and rnd.random() < 0.25 else None
        m = F.Msg(mid, a, rnd.choice(list(chans)), t, reply, " ".join(words), rnd.random() < 0.05)
        msgs.append(m)
        extra[mid] = (int(m.media), [9000 + rnd.choices(range(8), [8, 5, 4, 3, 2, 2, 1, 1])[0]]
                      if rnd.random() < 0.04 else [])
        for _ in range(np.random.default_rng(mid).poisson(0.05)):
            u = rnd.choice(list(names))
            react[mid].append((u, rnd.choice(["<:synthA:900000000000000001>", "<:synthB:900000000000000002>",
                                              "<:synthC:900000000000000003>", "\U0001F602", "\U0001F480"])))
        last = m
    h = F.History(KST, msgs, names, chans, dict(react))
    return h, extra, {"graph_assigned": 0, "graph_total": len(h.between(Y0, Y1)), "reactions": sum(map(len, react.values())),
                      "reactions_timed": 0}


# ---------------------------------------------------------------- statistics

def parse_emoji(s: str):
    m = CUSTOM.fullmatch(s.strip())
    return (bool(m.group(1)), m.group(2), m.group(3)) if m else None


def emoji_markup(e) -> str:
    return f"<{'a' if e[0] else ''}:{e[1]}:{e[2]}>"


def stats(h: F.History, extra: dict, end: datetime) -> dict:
    year = h.between(Y0, end)
    ids = {m.id for m in year}
    day = lambda m: m.at.astimezone(KST).date()                  # noqa: E731
    per_day = Counter(map(day, year))
    per_month = Counter(m.at.astimezone(KST).month for m in year)
    per_hour_bucket = Counter(m.at.astimezone(KST).replace(minute=0, second=0, microsecond=0) for m in year)
    grid = np.zeros((7, 24), int)
    for m in year:
        x = m.at.astimezone(KST)
        grid[x.weekday(), x.hour] += 1
    gaps = [(b.at - a.at).total_seconds() / 3600 for a, b in zip(year, year[1:])]
    k_gap = int(np.argmax(gaps)) if gaps else 0
    authors = Counter(m.author for m in year)
    reacts = [(mid, u, e) for mid in ids for u, e in h.reactions.get(mid, [])]
    s = {
        "messages": len(year), "members": len(authors), "reactions": len(reacts),
        "attachments": sum(extra.get(m.id, (0, []))[0] for m in year),
        "sticker_sends": sum(len(extra.get(m.id, (0, []))[1]) for m in year),
        "channels": len({m.channel for m in year}),
        "months": [per_month.get(k, 0) for k in range(1, end.astimezone(KST).month + 1 if end < Y1 else 13)],
        "days": {d.isoformat(): n for d, n in sorted(per_day.items())},
        "zero_days": sum(1 for k in range((min(end, Y1).astimezone(KST).date() - Y0.date()).days)
                         if per_day.get(Y0.date() + timedelta(days=k), 0) == 0),
        "longest_silence_h": round(gaps[k_gap], 1) if gaps else 0,
        "longest_silence_at": year[k_gap].at.astimezone(KST).isoformat() if gaps else "",
        "grid": grid.tolist(),
    }
    busiest = max(per_day.items(), key=lambda kv: kv[1])
    s["busiest_day"] = {"date": busiest[0].isoformat(), "n": busiest[1],
                        "median_day": statistics.median(per_day.values()),
                        "weekday": busiest[0].strftime("%A")}
    bh = max(per_hour_bucket.items(), key=lambda kv: kv[1])
    s["busiest_hour"] = {"at": bh[0].isoformat(), "n": bh[1]}
    hours = grid.sum(0)
    s["clock"] = {"peak_hour": int(hours.argmax()), "quiet_hour": int(hours.argmin()),
                  "night_share": float(hours[:5].sum() / max(hours.sum(), 1)),
                  "peak_weekday": CH.DAYS[int(grid.sum(1).argmax())], "quiet_weekday": CH.DAYS[int(grid.sum(1).argmin())],
                  "peak_cell": [int(x) for x in np.unravel_index(grid.argmax(), grid.shape)],
                  "peak_cell_ratio": float(grid.max() / max(grid.mean(), 1))}

    # then and now: the first and last full quarter of the observed year
    def quarter(lo, hi):
        ms = h.between(lo, hi)
        g = Counter(m.at.astimezone(KST).hour for m in ms)
        em = Counter()
        for m in ms:
            em.update(emoji_markup(x) for x in ((bool(a), n, i) for a, n, i in CUSTOM.findall(m.text)))
            em.update(emoji_markup(e) for u, r in h.reactions.get(m.id, []) if (e := parse_emoji(r)))
        days = max((min(hi, end) - lo).days, 1)
        return {"per_day": round(len(ms) / days), "members": len({m.author for m in ms}),
                "peak_hour": max(g, key=g.get) if g else 0, "night_share": sum(g[x] for x in range(5)) / max(len(ms), 1),
                "top_emoji": em.most_common(1)[0][0] if em else ""}
    s["then_now"] = {"then": quarter(Y0, datetime(2026, 4, 1, tzinfo=KST)),
                     "now": quarter(datetime(2026, 10, 1, tzinfo=KST), end)}
    return s


def emoji_stats(h, extra, year):
    """Custom emoji in messages and reactions, unicode reactions, stickers."""
    custom, people, uni, stick, stick_people = Counter(), defaultdict(set), Counter(), Counter(), defaultdict(set)
    for m in year:
        for a, n, i in CUSTOM.findall(m.text):
            e = (bool(a), n, i)
            custom[e[2]] += 1
            people[e[2]].add(m.author)
            meta[e[2]] = e
        for u, r in h.reactions.get(m.id, []):
            if e := parse_emoji(r):
                custom[e[2]] += 1
                people[e[2]].add(u)
                meta[e[2]] = e
            else:
                uni[r] += 1
        for sid in extra.get(m.id, (0, []))[1]:
            stick[sid] += 1
            stick_people[sid].add(m.author)
    top = [(meta[i], n, len(people[i])) for i, n in custom.most_common()]
    return {"custom": top, "unicode": uni.most_common(10),
            "stickers": [(sid, n, len(stick_people[sid])) for sid, n in stick.most_common(12)]}


meta: dict = {}


def vocabulary(h, year, names):
    """Server vocabulary (rare in general use, used by many members), arrivals and departures, monthly series."""
    month_of = lambda at: at.astimezone(KST).month                   # noqa: E731
    c = L.count(((m.id, m.author, m.at, m.text) for m in year), month_of, names, min_total=VOCAB["min_uses"] // 2)
    tokens = dict(zip(c.periods, c.tokens))
    total = sum(c.tokens) or 1
    first_ever = {}
    for m in h.msgs:                                                 # first observed use in the whole archive
        if m.at >= Y0:
            break
        for t in set(L.terms(m.text, names)):
            first_ever.setdefault(t, m.at)

    def ok(t):
        return not (t.startswith(":") or L.EMOJI.search(t))

    def series(t):
        return [1e4 * c.by_term[t].get(p, 0) / tokens[p] if tokens.get(p) else 0 for p in range(1, 13)]
    rows = []
    for t, by in c.by_term.items():
        uses = sum(by.values())
        ppl = len(set().union(*c.people[t].values()))
        if not ok(t) or uses < 20:
            continue
        rows.append((t, uses, ppl))
    zipf = lambda t: math.log10(L.rarity(t)) + 9                     # noqa: E731
    own = sorted(((t, u, p, math.log10(u / total) + 9 - zipf(t)) for t, u, p in rows
                  if p >= VOCAB["min_people"] and u >= VOCAB["min_uses"] and zipf(t) <= VOCAB["max_zipf"]),
                 key=lambda r: -(r[3] * math.log(r[1])))
    picked = []
    for r in own:
        if not any(r[0] in q[0].split() or q[0] in r[0].split() for q in picked):
            picked.append(r)
    new = sorted((r for r in rows if r[0] not in first_ever and c.first[r[0]][0] >= NEW["after"]
                  and r[1] >= NEW["min_uses"] and r[2] >= NEW["min_people"] and zipf(r[0]) <= 3.5),
                 key=lambda r: -r[1])
    gone = []
    for t, u, p in rows:
        q1 = sum(c.by_term[t].get(k, 0) for k in (1, 2, 3))
        q4 = sum(c.by_term[t].get(k, 0) for k in (10, 11, 12))
        n1, n4 = sum(tokens.get(k, 0) for k in (1, 2, 3)), sum(tokens.get(k, 0) for k in (10, 11, 12))
        q1p = len(set().union(*(c.people[t].get(k, set()) for k in (1, 2, 3))))
        if q1 >= GONE["q1_min"] and q1p >= GONE["q1_people"] and n4 and zipf(t) <= 3.5 and \
                (q4 / n4) <= GONE["ratio"] * (q1 / n1):
            gone.append((t, q1, q1p, q4))
    gone.sort(key=lambda r: -r[1])
    dedupe = lambda rs: [r for k, r in enumerate(rs) if not any(r[0] in q[0].split() or q[0] in r[0].split()
                                                                for q in rs[:k])]   # noqa: E731
    uses_of = defaultdict(list)
    want = {r[0] for r in picked[:30] + dedupe(new)[:15] + dedupe(gone)[:15]}
    for m in year:
        for t in set(L.terms(m.text, names)) & want:
            uses_of[t].append(m.id)
    return {"own": picked[:30], "new": dedupe(new)[:15], "gone": dedupe(gone)[:15],
            "series": {t: series(t) for t in want}, "uses": dict(uses_of)}


def interactions(h, year, ids):
    to = FD.responding_to(h)
    pair, deg = Counter(), Counter()
    for m in year:
        t = to.get(m.id)
        if t is not None:
            k = tuple(sorted((m.author, t.author)))
            pair[k] += 1
            deg[m.author] += 1
            deg[t.author] += 1
    two_m = sum(deg.values()) or 1
    rows = [{"a": a, "b": b, "n": n, "lift": n / (deg[a] * deg[b] / two_m)} for (a, b), n in pair.items()]
    rows.sort(key=lambda r: -r["n"])
    strong = [r for r in rows if r["n"] >= 100]
    top = strong[:3]
    surprising = sorted((r for r in strong if r not in top), key=lambda r: -r["lift"])[:2]
    return {"pairs": rows, "top": top, "surprising": surprising, "to": to}


def distinctions(h, extra, year, to, labels):
    """One distinction per eligible member: the metric where they stand out most against the others, greedily so
    no metric is used twice. Every caption states the member's value and the server's, so it is true whatever the
    rank; it claims first place only when the member is first."""
    by = defaultdict(list)
    for m in year:
        by[m.author].append(m)
    days = {a: len({m.at.astimezone(KST).date() for m in ms}) for a, ms in by.items()}
    elig = [a for a, ms in by.items() if len(ms) >= ELIGIBLE[0] and days[a] >= ELIGIBLE[1]]
    last_in: dict[int, datetime] = {}
    starts = Counter()
    for m in year:
        p = last_in.get(m.channel)
        if p is None or (m.at - p).total_seconds() >= 3600:
            starts[m.author] += 1
        last_in[m.channel] = m.at
    received, rx, given, delay, old = Counter(), Counter(), Counter(), defaultdict(list), Counter()
    for m in year:
        t = to.get(m.id)
        if t is not None:
            received[t.author] += 1
            delay[m.author].append((m.at - t.at).total_seconds())
        rx[m.author] += len({u for u, _ in h.reactions.get(m.id, [])})
        for u, _ in h.reactions.get(m.id, []):
            given[u] += 1
        r = h.by_id.get(m.reply_to) if m.reply_to else None
        if r is not None and (m.at - r.at).days >= 30:
            old[m.author] += 1
    emo = defaultdict(set)
    for m in year:
        for _, _, i in CUSTOM.findall(m.text):
            emo[m.author].add(i)
    hr = lambda m: m.at.astimezone(KST).hour                                    # noqa: E731
    M = {
        "night": ("Night watch", lambda a: sum(hr(m) < 5 for m in by[a]) / len(by[a]),
                  "{v:.0%} of their messages arrived between midnight and 5 a.m. KST (server: {s:.0%})"),
        "early": ("First shift", lambda a: sum(5 <= hr(m) < 9 for m in by[a]) / len(by[a]),
                  "{v:.0%} of their messages arrived between 5 and 9 a.m. KST (server: {s:.0%})"),
        "weekend": ("Weekend shift", lambda a: sum(m.at.astimezone(KST).weekday() >= 5 for m in by[a]) / len(by[a]),
                    "{v:.0%} of their messages came on a Saturday or Sunday (server: {s:.0%})"),
        "starter": ("Breaks the silence", lambda a: starts[a] / len(by[a]),
                    "{v:.0%} of their messages came after an hour or more of quiet in the channel (server: {s:.0%})"),
        "answered": ("Most answered", lambda a: received[a] / len(by[a]),
                     "{v:.2f} answers per message they sent (server: {s:.2f})"),
        "reacted": ("Crowd pleaser", lambda a: rx[a] / len(by[a]),
                    "{v:.2f} reactions per message (server: {s:.2f})"),
        "giver": ("Reaction machine", lambda a: given[a] / days[a],
                  "{v:.1f} reactions given per active day (server: {s:.1f})"),
        "sticker": ("Sticker department", lambda a: sum(bool(extra.get(m.id, (0, []))[1]) for m in by[a]) / len(by[a]),
                    "{v:.0%} of their messages were stickers (server: {s:.0%})"),
        "media": ("Evidence locker", lambda a: sum(extra.get(m.id, (0, []))[0] for m in by[a]) / len(by[a]),
                  "{v:.2f} attachments per message (server: {s:.2f})"),
        "memory": ("Long memory", lambda a: old[a], "{v:.0f} replies to messages more than a month old (median: {s:.0f})"),
        "explorer": ("Patrols every wing", lambda a: len({m.channel for m in by[a]}),
                     "posted in {v:.0f} channels (median: {s:.0f})"),
        "attendance": ("Perfect attendance", lambda a: days[a], "{v:.0f} days with at least one message (median: {s:.0f})"),
        "long": ("Long form", lambda a: statistics.median(len(m.text.split()) for m in by[a]),
                 "a median message of {v:.0f} words (server median: {s:.0f})"),
        "quick": ("Quick draw", lambda a: -statistics.median(delay[a]) if len(delay[a]) >= 50 else -1e9,
                  "a median answer {v:.0f} seconds after the message it answered (median: {s:.0f})"),
        "emoji": ("Emoji range", lambda a: len(emo[a]), "{v:.0f} different custom emoji in their messages (median: {s:.0f})"),
    }
    vals = {k: {a: f(a) for a in elig} for k, (_, f, _) in M.items()}
    server = {"night": sum(hr(m) < 5 for m in year) / len(year),
              "early": sum(5 <= hr(m) < 9 for m in year) / len(year),
              "weekend": sum(m.at.astimezone(KST).weekday() >= 5 for m in year) / len(year),
              "starter": sum(starts.values()) / len(year), "answered": sum(received.values()) / len(year),
              "reacted": sum(rx.values()) / len(year)}
    z = {}
    for k, v in vals.items():
        xs = [x for x in v.values() if x > -1e8]
        mu, sd = (statistics.mean(xs), statistics.pstdev(xs) or 1) if len(xs) > 2 else (0, 1)
        for a, x in v.items():
            z[(a, k)] = (x - mu) / sd if x > -1e8 else -99
    out, used_a, used_k = [], set(), set()
    for (a, k), sc in sorted(z.items(), key=lambda kv: -kv[1]):
        if a in used_a or k in used_k or sc < 0.5:
            continue
        used_a.add(a)
        used_k.add(k)
        v = vals[k][a]
        ranked = sorted(vals[k].values(), reverse=True)
        ref = server.get(k, statistics.median(abs(x) for x in vals[k].values() if x > -1e8))
        title, _, tmpl = M[k]
        out.append({"member": a, "label": labels.get(h.names.get(a, ""), "someone"), "metric": k, "title": title,
                    "text": tmpl.format(v=abs(v), s=ref), "rank": ranked.index(v) + 1, "of": len(ranked),
                    "z": round(sc, 2)})
    table = {h.names.get(a, "someone"): {k: vals[k][a] for k in M} for a in elig}
    return sorted(out, key=lambda d: d["title"]), table, len(elig)


# ---------------------------------------------------------------- candidates for quotation

def cand(h, key, kind, values, method, msgs, people=()):
    return ED.Candidate(key, kind, values, method, list(people), [m.id for m in msgs], [], ED._lines(h, msgs, 600))


def quote_candidates(h, year, ids, to, vocab, end):
    cs = []
    react = sorted(year, key=lambda m: -len({u for u, _ in h.reactions.get(m.id, [])}))[:30]
    for m in react:
        n = len({u for u, _ in h.reactions.get(m.id, [])})
        if n < 3:
            break
        parent = to.get(m.id)
        top = Counter(e for _, e in h.reactions.get(m.id, [])).most_common(1)[0][0]
        cs.append(cand(h, f"react:{m.id}", "reacted", {"people": n, "emoji": top},
                       "Messages of the year by distinct people reacting (reactions still present; backfilled "
                       "reactions carry no time).", ([parent] if parent else []) + [m], [m.author]))
    for f in sorted((f for f in FD.callbacks(h) if Y0 <= f.at < end and f.values["how"] == "reply"
                     and not f.values["same_person"]), key=lambda f: -f.values["days"])[:10]:
        cs.append(cand(h, f.key, "callback", f.values, f.method, [h.by_id[i] for i in f.messages], f.people))
    for f in FD.records(h):
        if Y0 <= f.at < end:
            ms = [h.by_id[i] for i in f.messages if i in h.by_id]
            cs.append(cand(h, f.key, "record", f.values | {"date": f.at.astimezone(KST).strftime("%d %B")},
                           f.method, ms[:1] if f.values["record"] == "chain" else ms[:2], f.people))
    first = h.between(Y0, Y0 + timedelta(hours=6))[:3]
    if first:
        cs.append(cand(h, "first", "first", {"at": first[0].at.astimezone(KST).strftime("%H:%M:%S")},
                       "The first messages after midnight KST on 1 January 2026.", first))
    if end >= Y1:
        last = h.between(Y1 - timedelta(days=7), Y1)[-3:]
        if last:
            cs.append(cand(h, "last", "last", {"at": last[-1].at.astimezone(KST).strftime("%H:%M:%S")},
                           "The last messages before midnight KST on 31 December 2026.", last))
    for t in sorted({r[0] for r in vocab["own"][:24] + vocab["new"][:10] + vocab["gone"][:10]}):
        rnd = random.Random(f"{SEED}:{t}")          # per expression, so a refresh reuses the cached screens
        pool = [i for i in vocab["uses"].get(t, []) if h.by_id[i].at < STABLE] or vocab["uses"].get(t, [])
        sample = rnd.sample(pool, min(3, len(pool)))
        cs.append(cand(h, f"term:{t}", "term", {"term": t}, "Three random uses of the expression, screened with "
                       "their neighbours; the expression is shown only if all three pass.",
                       [h.by_id[i] for i in sorted(sample)]))
    return cs


def fingerprint(c) -> str:
    return hashlib.sha256(json.dumps([c.key, [l["id"] for l in c.lines]]).encode()).hexdigest()[:16]


TERM_OK = {"unknown_to_me", "internet_slang_or_meme", "name_of_media_product_person_or_place"}


async def screen_all(h, cs, cache_path: Path, synthetic: bool, enabled: bool) -> dict:
    """Screens every candidate not in the cache. Before that, the local model reads each expression on its own
    (lore_report.classify: is it known outside the server?), seeded from the lore report's cache; general words
    (including misspellings and elongations) and foreign words are never shown and not screened."""
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    kpath = cache_path.with_name("known.json")
    known = json.loads(kpath.read_text()) if kpath.exists() else {}
    lore_known = Path(os.environ.get("OBSERVER_DIR", "/nonexistent")) / "lore_known.json"
    if lore_known.exists():
        known = json.loads(lore_known.read_text()) | known
    terms = [c for c in cs if c.kind == "term"]
    if synthetic:
        known |= {c.values["term"]: "unknown_to_me" for c in terms}
    todo = [c for c in cs if fingerprint(c) not in cache]
    for c in cs:
        if fingerprint(c) in cache:
            c.screen = cache[fingerprint(c)]
    info = {"cached": len(cs) - len(todo), "screened": 0, "model": None}
    if synthetic or not enabled:
        for c in todo:
            c.screen = {"publishable": synthetic, "categories": [], "unsafe_ids": [],
                        "reason": "synthetic data, not screened" if synthetic else "not screened yet (--no-screen)"}
        todo = []
    missing = [c.values["term"] for c in terms if c.values["term"] not in known] if enabled and not synthetic else []
    if todo or missing:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from panoptibot.observer import lore_report as LR
        from panoptibot.analysis.llm import LLM
        from scripts.analysis import model_loaded, unload
        name = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")
        before = model_loaded(name)
        llm = LLM(os.environ["LLM_ENDPOINT"], name, concurrency=int(os.environ.get("LLM_CONCURRENCY", "8")))
        try:
            async with llm:
                if missing:
                    known |= await LR.classify(llm, missing)
                    write(kpath, json.dumps(known))
                for c in terms:
                    c.values["known"] = known.get(c.values["term"])
                skip = [c for c in todo if c.kind == "term" and c.values["known"] not in TERM_OK]
                for c in skip:
                    c.screen = {"publishable": False, "categories": [], "unsafe_ids": [],
                                "reason": f"not shown: the model reads it as {c.values['known'] or 'unclassified'}"}
                todo = [c for c in todo if c not in skip]
                await ED.screen(llm, todo, OI.context_of(h))
        finally:
            if not before and llm.usage.calls:
                unload(name)
        info |= {"screened": len(todo), "classified": len(missing), "model": name, "usage": llm.usage.as_dict(),
                 "prompt_sha": hashlib.sha256(ED.SCREEN_PROMPT.encode()).hexdigest()[:12]}
        for c in todo:
            cache[fingerprint(c)] = c.screen
        write(cache_path, json.dumps(cache))
    for c in terms:
        c.values["known"] = known.get(c.values["term"])
        if c.values["known"] not in TERM_OK:
            c.screen = {"publishable": False, "categories": [], "unsafe_ids": [],
                        "reason": f"not shown: the model reads it as {c.values['known'] or 'unclassified'}"}
    return info


def usable_key(by: dict, key: str) -> bool:
    return key in by and usable(by[key])


def usable(c) -> bool:
    """Every line of the candidate passed: the screen allowed it and named none of its messages."""
    sc = c.screen or {}
    return bool(sc.get("publishable")) and not (set(sc.get("unsafe_ids") or []) & {l["id"] for l in c.lines})


# ---------------------------------------------------------------- cards

def quote(h, labels, m_id: int) -> str:
    m = h.by_id[m_id]
    t = m.text.strip() or "[attachment]"
    t = MENTION.sub(lambda x: "@" + labels.get(h.names.get(int(x.group(1)), ""), "someone"), t)
    t = re.sub(r"@(everyone|here)", "@\u200b\\1", t).replace("<@&", "<@\u200b&")
    t = URLS.sub(r"<\1>", t)
    if len(t) > QUOTE_MAX:
        t = t[:QUOTE_MAX].rsplit(" ", 1)[0] + " [...]"
    label = labels.get(h.names.get(m.author, ""), "someone")
    return "\n".join(f"> **{label}:** {line}" if k == 0 else f"> {line}" for k, line in enumerate(t.split("\n")))


def build_cards(h, s, em, vocab, net, awards, cs, labels, end, provisional, synthetic, public=False):
    by = {c.key: c for c in cs}
    ok = lambda k: k in by and usable(by[k])                     # noqa: E731
    L_ = lambda a: labels.get(h.names.get(a, ""), "someone")     # noqa: E731
    asof = min(end, Y1).astimezone(KST)
    cards = []

    def card(cid, title, text, chart="", evidence=(), quotes=()):
        cards.append({"id": cid, "title": title, "text": text, "chart": chart, "evidence": list(evidence),
                      "quotes": list(quotes)})

    bd = s["busiest_day"]
    months = s["months"]
    top_m = CH.MONTHS[int(np.argmax(months))]
    note = ("" if not provisional else f"\n-# Figures run to {asof:%H:%M} KST on {asof:%d %B}." if public else
            f"\n-# Provisional: these figures stop at {asof:%H:%M} KST on {asof:%d %B} and get refreshed after midnight.")
    card("opening", "Panoptibot 2026 Wrapped",
         f"A year under observation. {s['messages']:,} messages from {s['members']} members, "
         f"{s['reactions']:,} reactions, {s['attachments']:,} attachments and {s['sticker_sends']:,} stickers across "
         f"{s['channels']} channels. {top_m} was the busiest month.{note}", "monthly.png")
    if ok("first"):
        cards[-1].update(evidence=["first"], quotes=[l["id"] for l in by["first"].lines],
                         footer=f"-# The first messages of 2026, from {by['first'].values['at']} KST.")
    bd_date = date.fromisoformat(bd["date"])
    silence = ("Not a single day without messages." if s["zero_days"] == 0 else
               f"{s['zero_days']} days passed without a message.")
    card("calendar", "", f"{silence} The longest silence lasted {s['longest_silence_h']:.0f} hours. The busiest day was "
         f"{bd['weekday']} {bd_date:%d %B}, with {bd['n']:,} messages, {bd['n'] / bd['median_day']:.1f} times a "
         "typical day.", "calendar.png")
    ck = s["clock"]
    tn = s["then_now"]
    wd = "Mondays Tuesdays Wednesdays Thursdays Fridays Saturdays Sundays".split()[ck["peak_cell"][0]]
    card("clock", "", f"The busiest hour of the week: {wd} at {ck['peak_cell'][1]}:00 KST, "
         f"{ck['peak_cell_ratio']:.1f} times an average hour. Quietest hour of the day: {ck['quiet_hour']}:00. "
         f"{ck['night_share']:.0%} of all messages were sent between midnight and 5 a.m. KST. "
         f"{ck['peak_weekday']} was the busiest weekday and {ck['quiet_weekday']} the quietest.\n"
         f"-# January to March: {tn['then']['per_day']:,} messages a day, peak at {tn['then']['peak_hour']}:00. "
         f"October to {asof:%B}: {tn['now']['per_day']:,} a day, peak at {tn['now']['peak_hour']}:00.", "clock.png")
    if em["custom"]:
        e0, n0, p0 = em["custom"][0]
        uni = " ".join(e for e, _ in em["unicode"][:5])
        st = em["stickers"]
        card("emoji", "", f"{emoji_markup(e0)} was used {n0:,} times by {p0} people, in messages and reactions. "
             + (f"Top standard reactions: {uni}. " if uni else "")
             + (f"{len(st)} stickers got sent at least once; the favourite went out {st[0][1]:,} times." if st else ""),
             "emoji.png")
        if st:
            cards[-1]["extra_chart"] = "stickers.png"
    own = [r for r in vocab["own"] if ok(f"term:{r[0]}") and by[f"term:{r[0]}"].values.get("known") == "unknown_to_me"][:8]
    new = [r for r in vocab["new"] if ok(f"term:{r[0]}")][:3]
    gone = [r for r in vocab["gone"] if ok(f"term:{r[0]}")][:3]
    if own or new:
        card("words", "", ("Words this server uses far more than the rest of the internet: "
                           + ", ".join(f"`{r[0]}`" for r in own) + "." if own else "")
             + (f"\nNew this year: {', '.join(f'`{r[0]}`' for r in new)}." if new else "")
             + (f"\nGone quiet since spring: {', '.join(f'`{r[0]}`' for r in gone)}." if gone else ""),
             "words.png" if (new or gone) else "", [f"term:{r[0]}" for r in own + new + gone])
    if net["top"]:
        t0 = net["top"][0]
        sp = net["surprising"][0] if net["surprising"] else None
        card("network", "", f"{L_(t0['a'])} and {L_(t0['b'])} answered each other {t0['n']:,} times, more than any "
             "other pair."
             + (f" {L_(sp['a'])} and {L_(sp['b'])} did it {sp['lift']:.1f} times as often as their overall activity "
                "would predict." if sp else ""), "network.png")
    rec = [c for c in cs if c.kind == "record" and ok(c.key)]
    if rec:
        def what(v):
            return {"chain": f"{v['value']} people posted the same message in a row",
                    "jinx": f"two people sent the same {v['value']}-word message {v.get('seconds', 0):.0f} seconds apart",
                    "rally": f"two people traded {v['value']} messages with nobody else getting a word in"}[v["record"]]
        show = next((c for c in reversed(rec) if c.values["record"] == "jinx"), None) or \
            next((c for c in reversed(rec) if c.values["record"] == "chain"), None)
        card("records", "Records set in 2026", "\n".join(
            f"- {c.values['date']}: {what(c.values)} (previous record: {c.values['previous_record']})" for c in rec[-5:]),
             evidence=[c.key for c in rec], quotes=[l["id"] for l in show.lines] if show else [])
    hof = [c for c in cs if c.kind == "reacted" and ok(c.key)][:3]
    if hof:
        blocks = []
        for c in hof:
            blocks += [l["id"] for l in c.lines]
            blocks.append(f"-# {c.values['people']} people reacted" + (f", mostly {c.values['emoji']}" if c.values["emoji"] else ""))
        card("hall", "Hall of fame", "Some of the most reacted messages of the year.",
             evidence=[c.key for c in hof], quotes=blocks)
    if awards:
        card("awards", "Distinctions", "\n".join(
            f"- **{a['title']}**: {a['label']}. {a['text'][0].upper() + a['text'][1:]}."
            + (" Highest on the server." if a["rank"] == 1 else "") for a in awards))
    cb = next((c for c in cs if c.kind == "callback" and ok(c.key)), None)
    if cb:
        card("callback", "Longest wait for a reply", f"{cb.values['days']} days.", evidence=[cb.key],
             quotes=[l["id"] for l in cb.lines])
    if not provisional and ok("last"):
        card("closing", "", f"How 2026 ended, at {by['last'].values['at']} KST:", evidence=["last"],
             quotes=[l["id"] for l in by["last"].lines])
        cards[-1]["footer"] = "-# Observation continues in 2027."
    else:
        cards[-1]["footer"] = (cards[-1].get("footer", "") + "\n" if cards[-1].get("footer") else "") + \
            "-# Observation continues in 2027."
    if synthetic:
        for c in cards:
            c["text"] = "[SYNTHETIC] " + c["text"]
    return cards


def discord_message(h, labels, c) -> str:
    parts = ([f"## {c['title']}"] if c["title"] else []) + ([c["text"]] if c["text"] else [])
    parts += [i if isinstance(i, str) else quote(h, labels, i) for i in c["quotes"]] + ([c["footer"]] if c.get("footer") else [])
    msg = "\n".join(parts)
    return msg if len(msg) <= CD.DISCORD_LIMIT else msg[:CD.DISCORD_LIMIT - 5] + " [...]"


# ---------------------------------------------------------------- assets

def fetch(url: str, path: Path) -> bytes | None:
    if path.exists():
        return path.read_bytes() or None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "panoptibot-wrapped"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = r.read() if r.headers.get_content_type().startswith("image/") else b""
    except OSError:
        data = b""
    write(path, data)
    return data or None


# ---------------------------------------------------------------- page

PAGE_CSS = """body{background:#111214;color:#dbdee1;font:15px/1.45 Inter,-apple-system,'Segoe UI',sans-serif;margin:0}
main{max-width:980px;margin:0 auto;padding:24px}h1,h2{color:#fff;font-weight:700}h2{margin-top:40px;border-top:1px solid #2e2f34;padding-top:18px}
.banner{background:#4a3a22;color:#ffe2a8;padding:10px 14px;border-radius:6px}.syn{background:#5a1f1f;color:#ffd0d0}
.cols{display:grid;grid-template-columns:minmax(0,420px) minmax(0,1fr);gap:20px;align-items:start;margin:16px 0}
.dc{background:#313338;border-radius:8px;padding:12px 14px;font-size:15px}.dc h4{margin:0 0 4px;font-size:18px;color:#fff}
.dc .q{border-left:4px solid #4e5058;padding-left:8px;margin:2px 0}.dc .s{font-size:12px;color:#949ba4}
.dc img{max-width:100%;border-radius:6px;margin-top:8px;display:block}
pre{background:#1e1f22;padding:10px;border-radius:6px;white-space:pre-wrap;word-break:break-word;font-size:12.5px}
button{background:#5865f2;color:#fff;border:0;border-radius:4px;padding:4px 10px;cursor:pointer}
table{border-collapse:collapse;font-size:13px}td,th{border-bottom:1px solid #2e2f34;padding:3px 8px;text-align:left}
.ev{font-size:13px;color:#b5bac1}.bad{color:#f28b82}.good{color:#8bd18b}a{color:#8ab4f8}details{margin:6px 0}"""


EMOJI_IMG: dict[str, bytes] = {}


def md_html(s: str) -> str:
    out = []
    for line in s.split("\n"):
        x = E(line)
        x = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", x)
        x = re.sub(r"`(.+?)`", r"<code>\1</code>", x)
        x = re.sub(r"&lt;(a?):(\w+):(\d+)&gt;", lambda g: (
            f"<img alt=':{g.group(2)}:' style='height:20px;vertical-align:middle' src='data:image/png;base64,"
            f"{base64.b64encode(EMOJI_IMG[g.group(3)]).decode()}'>" if EMOJI_IMG.get(g.group(3)) else f":{g.group(2)}:"), x)
        if line.startswith("## "):
            out.append(f"<h4>{x[3:]}</h4>")
        elif line.startswith("> "):
            out.append(f"<div class=q>{x[5:]}</div>")
        elif line.startswith("-# "):
            out.append(f"<div class=s>{x[3:]}</div>")
        else:
            out.append(f"<div>{x or '&nbsp;'}</div>")
    return "".join(out)


def page(h, cards, msgs, png, cs, s, extra_tables, coverage, provisional, synthetic, info, out) -> str:
    by = {c.key: c for c in cs}
    img = lambda n: f"data:image/png;base64,{base64.b64encode(png[n]).decode()}"      # noqa: E731
    head = ("<div class='banner syn'>SYNTHETIC DATA: layout and chart check only.</div>" if synthetic else "") + \
           (f"<div class=banner>Provisional edition. {E(coverage['asof_text'])} Refresh after midnight KST "
            "(see the procedure at the bottom).</div>" if provisional else "")
    body = [f"<h1>Panoptibot 2026 Wrapped: review copy</h1>{head}",
            f"<p>{len(msgs)} Discord messages, {len(png)} charts. Nothing has been posted. Images in the preview "
            "load custom emoji from Discord's CDN when online; the charts are embedded.</p><h2>Publication</h2>"]
    for k, (c, m) in enumerate(zip(cards, msgs), 1):
        charts = [n for n in (c.get("chart"), c.get("extra_chart")) if n and n in png]
        ims = "".join(f"<img src='{img(n)}'>" for n in charts)
        dl = " ".join(f"<a download='{n}' href='{img(n)}'>{n}</a>" for n in charts)
        body.append(f"<div class=cols><div class=dc>{md_html(m)}{ims}</div><div><b>Message {k}</b> "
                    f"({len(m)} characters) <button onclick=\"navigator.clipboard.writeText(document.getElementById("
                    f"'m{k}').textContent)\">copy</button> {('attach: ' + dl) if dl else ''}"
                    f"<pre id=m{k}>{E(m)}</pre><a href='#ev-{c['id']}'>evidence</a></div></div>")
    body.append("<h2>Evidence per card</h2><p class=ev>Each quoted message was screened with up to four "
                "neighbouring messages on either side; a card quotes only candidates whose main screen and both "
                "repeat screens allowed every line (a severe dissent excludes). Figures come from the statistics "
                "below; no model wrote any text.</p>")
    for c in cards:
        rows = []
        for key in dict.fromkeys(c["evidence"] + [cc.key for cc in cs if any(l["id"] in c["quotes"] for l in cc.lines)]):
            cc = by.get(key)
            if cc is None:
                continue
            sc = cc.screen or {}
            d = sc.get("dissent", {})
            lines = "".join(f"<div>{'<span class=bad>[out] </span>' if l['id'] in set(sc.get('unsafe_ids') or []) else ''}"
                            f"<b>{E(l['author'])}</b> <span class=ev>{E(l['at'])}</span> {E(l['text'])}</div>"
                            for l in cc.lines)
            ctx = OI.context_of(h)(cc) if cc.lines else []
            ctxh = "".join(f"<div class=ev><b>{E(l['author'])}</b> {E(l['at'])} {E(l['text'])}</div>" for l in ctx)
            rows.append(f"<details open><summary>{E(cc.key)}: <span class={'good' if usable(cc) else 'bad'}>"
                        f"{'usable' if usable(cc) else 'not usable'}</span> · screen: "
                        f"{E(sc.get('reason', ''))} {E(', '.join(sc.get('categories') or []))}"
                        f"{' · dissent: ' + E(d.get('kind')) if d else ''}</summary><p class=ev>{E(cc.method)}</p>"
                        f"{lines}<details><summary class=ev>context the screen saw ({len(ctx)} lines)</summary>"
                        f"{ctxh}</details></details>")
        body.append(f"<h3 id='ev-{c['id']}'>{E(c['title'] or c['id'])}</h3>" + ("".join(rows) or
                    "<p class=ev>Statistics only; no quoted material. Values in the supplement.</p>"))
    body.append("<h2>Coverage and limits</h2><ul>" + "".join(f"<li>{E(x)}</li>" for x in coverage["notes"]) + "</ul>")
    body.append("<h2>Supplement</h2>" + extra_tables)
    left_out = [c for c in cs if not usable(c)]
    body.append(f"<h3>Left out by the screen ({len(left_out)})</h3><table><tr><th>candidate</th><th>reason</th></tr>"
                + "".join(f"<tr><td>{E(c.key)}</td><td>{E((c.screen or {}).get('reason', ''))} "
                          f"{E(ED.sensitive_reason(c.screen) if c.screen and not c.screen.get('publishable') else '')}</td></tr>"
                          for c in left_out) + "</table>")
    body.append(f"<h2>Refresh after midnight</h2><pre>{E(REFRESH.format(out=out))}</pre><h3>Provenance</h3><pre>{E(json.dumps(info, indent=1, default=str))}</pre>")
    return f"<!doctype html><meta charset=utf-8><title>2026 Wrapped review</title><style>{PAGE_CSS}</style><main>{''.join(body)}</main>"


REFRESH = """After 00:10 KST on 1 January 2027 (ten minutes for ingestion to settle), on the GPU host:
  cd ~/panoptibot && ANALYSIS_ENV_FILE=.env.analysis WRAPPED_DIR={out} \\
    .venv/bin/python experiments/wrapped_2026/build.py
The cutoff is detected automatically; the provisional banner and notes disappear, the last messages of the year
are screened and the closing card switches to them. Cached screens are reused, so only new candidates reach the
model (a few minutes). Then copy wrapped.html to the bot host's private folder and review it."""


def table(headers, rows) -> str:
    return ("<table><tr>" + "".join(f"<th>{E(x)}</th>" for x in headers) + "</tr>"
            + "".join("<tr>" + "".join(f"<td>{E(x)}</td>" for x in r) + "</tr>" for r in rows) + "</table>")


# ---------------------------------------------------------------- main

async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--synthetic", action="store_true")
    ap.add_argument("--no-screen", action="store_true")
    ap.add_argument("--asof", default="")
    ap.add_argument("--public", action="store_true", help="wording for posting before the cutoff, into <dir>/public")
    a = ap.parse_args()
    t0 = time.monotonic()
    out = Path(os.environ.get("WRAPPED_DIR", "wrapped_2026")).expanduser()
    if a.synthetic:
        out = out / "synthetic"
    for d in (out, out / "charts", out / "assets"):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    h, extra, cov = load_synthetic() if a.synthetic else await load_real()
    now = datetime.fromisoformat(a.asof) if a.asof else datetime.now(UTC)
    end = min(now, Y1)
    provisional = end < Y1
    year = h.between(Y0, end)
    ids = {m.id for m in year}
    labels = CD.labels(sorted(h.names.values()))
    names = frozenset(p.lower() for n in h.names.values() for p in n.split() if len(p) >= 3)
    timings = {"load": round(time.monotonic() - t0, 1)}

    s = stats(h, extra, end)
    em = emoji_stats(h, extra, year)
    vocab = vocabulary(h, year, names)
    net = interactions(h, year, ids)
    awards, award_table, n_elig = distinctions(h, extra, year, net["to"], labels)
    timings["stats"] = round(time.monotonic() - t0, 1)
    cs = quote_candidates(h, year, ids, net["to"], vocab, end)
    info = await screen_all(h, cs, out / "screens.json", a.synthetic, not a.no_screen)
    timings["screen"] = round(time.monotonic() - t0, 1)
    cards = build_cards(h, s, em, vocab, net, awards, cs, labels, end, provisional, a.synthetic, a.public)

    # charts
    asof = end.astimezone(KST)
    sub = "1 Jan to 31 Dec 2026, KST" if not provisional else \
        f"1 Jan to {asof:%d %b %H:%M} KST" + ("" if a.public else " (provisional)")
    png = {"monthly.png": CH.monthly(s["months"], provisional, sub)}
    days = {date.fromisoformat(d): n for d, n in s["days"].items()}
    bd = date.fromisoformat(s["busiest_day"]["date"])
    png["calendar.png"] = CH.calendar(days, 2026, (bd.month, bd.day), "Messages per day; outlined: the busiest")
    png["clock.png"] = CH.clock(np.array(s["grid"]), "Messages by weekday and hour")
    if em["custom"]:
        rows = []
        for e, n, _ in em["custom"][:8]:
            img = None if a.synthetic else fetch(f"https://cdn.discordapp.com/emojis/{e[2]}.png?size=96",
                                                 out / "assets" / f"e{e[2]}.png")
            rows.append((img, n))
        png["emoji.png"] = CH.emoji_bars(rows, "Uses in messages and reactions")
    if em["stickers"]:
        rows = []
        for sid, n, p in em["stickers"][:6]:
            img = None if a.synthetic else (fetch(f"https://media.discordapp.net/stickers/{sid}.png?size=160",
                                                  out / "assets" / f"s{sid}.png")
                                            or fetch(f"https://media.discordapp.net/stickers/{sid}.gif?size=160",
                                                     out / "assets" / f"s{sid}.gif"))
            rows.append((img, n, p))
        png["stickers.png"] = CH.sticker_grid(rows, "Times sent, and by how many people")
    by = {c.key: c for c in cs}
    nw = [(r[0], vocab["series"][r[0]]) for r in vocab["new"] if usable_key(by, f"term:{r[0]}")][:3]
    gw = [(r[0], vocab["series"][r[0]]) for r in vocab["gone"] if usable_key(by, f"term:{r[0]}")][:3]
    if nw or gw:
        png["words.png"] = CH.words(nw, gw, "Uses per 10,000 words, by month")
    if net["top"]:
        posts = Counter(m.author for m in year)
        members = [x for x, n in posts.most_common() if n >= 200][:14]
        order = sorted(members, key=lambda x: h.names.get(x, ""))
        idx = {x: k for k, x in enumerate(order)}
        edges = [(idx[r["a"]], idx[r["b"]], r["n"]) for r in net["pairs"] if r["a"] in idx and r["b"] in idx and r["n"] >= 30]
        hl = {(idx[r["a"]], idx[r["b"]]) for r in net["top"][:1] + net["surprising"][:1] if r["a"] in idx and r["b"] in idx}
        png["network.png"] = CH.network([labels.get(h.names.get(x, ""), "someone") for x in order], [posts[x] for x in order],
                                        edges, hl, "Lines: how often two members answered each other")
    timings["charts"] = round(time.monotonic() - t0, 1)
    cards = [c for c in cards if not c["chart"] or c["chart"] in png]
    msgs = [discord_message(h, labels, c) for c in cards]
    if not a.synthetic:
        for i in {i for m in msgs for i in re.findall(r"<a?:\w+:(\d+)>", m)}:
            EMOJI_IMG[i] = fetch(f"https://cdn.discordapp.com/emojis/{i}.png?size=48", out / "assets" / f"e{i}-48.png")

    coverage = {"asof_text": f"Figures run from 1 January 00:00 to {asof:%d %B %H:%M} KST.",
                "notes": [
                    f"The archive starts {h.msgs[0].at.astimezone(KST):%d %B %Y}; all of 2026 is observed, with "
                    f"{s['zero_days']} days without a message and a longest silence of {s['longest_silence_h']} hours.",
                    "Counts include only messages in scope that are still present: deleted, withheld and opted-out "
                    "messages are never counted.",
                    f"Reactions: {cov['reactions']:,} on this year's messages, {cov['reactions_timed']:,} with a time. "
                    "Backfilled reactions are the state at backfill time, with no time of their own: reactions are "
                    "counted per message, never by when they were given; reactions removed before the backfill "
                    "are missing.",
                    f"Conversation graph: {cov['graph_assigned']:,} of {cov['graph_total']:,} messages of the year are "
                    "reconstructed, so nothing here relies on it; every figure is from the full observation archive.",
                    f"Distinctions consider the {n_elig} members with at least {ELIGIBLE[0]} messages on at least "
                    f"{ELIGIBLE[1]} days, and compare rates, not totals, so members who joined or left during the "
                    "year are not ranked on time they were absent.",
                    "Vocabulary: expressions used at least "
                    f"{VOCAB['min_uses']} times by {VOCAB['min_people']} or more members and rare in general use in the "
                    "server's languages (wordfreq, as lore.py); 'new' means first seen on or after 1 February 2026, "
                    f"in an archive starting {h.msgs[0].at.astimezone(KST):%B %Y}; 'gone quiet' compares October to "
                    "December with January to March, per word used.",
                    "Custom emoji and sticker images come from Discord's own CDN, cached privately; animated "
                    "(Lottie) stickers have no image there and show as a placeholder.",
                    "The pair statements count answers (a reply, or a message within three minutes of someone else's "
                    "in the same channel) and say nothing about why.",
                ] + ([] if not provisional else ["Provisional: the year is not over; nothing claims a full year."])}
    sup = []
    sup.append("<h3>Months</h3>" + table(["month", "messages"], zip(CH.MONTHS, s["months"])))
    sup.append("<h3>Busiest days</h3>" + table(["date", "messages"], sorted(s["days"].items(), key=lambda kv: -kv[1])[:10]))
    sup.append("<h3>Custom emoji</h3>" + table(["emoji", "uses", "people"], [(":" + e[1] + ":", n, p) for e, n, p in em["custom"][:25]]))
    sup.append("<h3>Standard reactions</h3>" + table(["emoji", "uses"], em["unicode"]))
    sup.append("<h3>Server vocabulary</h3>" + table(["term", "uses", "people", "log10 over general", "screen"],
               [(t, u, p, f"{sp:.1f}", "ok" if usable_key(by, f"term:{t}") else "-") for t, u, p, sp in vocab["own"]]))
    sup.append("<h3>New in 2026</h3>" + table(["term", "uses", "people"], vocab["new"]))
    sup.append("<h3>Gone quiet</h3>" + table(["term", "Jan-Mar uses", "people", "Oct-Dec uses"], vocab["gone"]))
    lab = lambda x: labels.get(h.names.get(x, ""), "someone")       # noqa: E731
    sup.append("<h3>Pairs</h3>" + table(["pair", "answers", "x expected"],
               [(f"{lab(r['a'])} + {lab(r['b'])}", r["n"], f"{r['lift']:.2f}") for r in net["pairs"][:25]]))
    metrics = sorted(next(iter(award_table.values()), {}))
    sup.append("<h3>Distinction metrics (eligible members)</h3>" + table(["member"] + metrics,
               [[labels.get(n, n)] + [f"{v[k]:.3g}" if v[k] > -1e8 else "-" for k in metrics] for n, v in award_table.items()]))
    info |= {"timings": timings, "seed": SEED, "asof": end.isoformat(), "provisional": provisional,
             "thresholds": {"eligible": ELIGIBLE, "vocab": VOCAB, "new": {**NEW, "after": NEW["after"].isoformat()}, "gone": GONE}}
    dest = out / "public" if a.public else out
    for d in (dest, dest / "charts"):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    for n, b in png.items():
        write(dest / "charts" / n, b)
    write(dest / "messages.json", json.dumps([{"text": m, "attach": [n for n in (c.get("chart"), c.get("extra_chart")) if n]}
                                              for c, m in zip(cards, msgs)], ensure_ascii=False, indent=1))
    write(dest / "messages.md", "\n\n---\n\n".join(msgs))
    write(dest / "stats.json", json.dumps({"stats": s, "awards": awards, "info": info}, default=str, ensure_ascii=False))
    write(dest / "wrapped.html", page(h, cards, msgs, png, cs, s, "".join(sup), coverage, provisional, a.synthetic, info, out))
    write(dest / "edition.json", json.dumps({"provisional": provisional, "public": a.public, "asof": end.isoformat(),
                                            "synthetic": a.synthetic, "screened_now": info.get("screened", 0)}))
    print(json.dumps({"messages_out": len(msgs), "charts": len(png), "candidates": len(cs),
                      "usable": sum(usable(c) for c in cs), "screen": {k: v for k, v in info.items() if k in ("cached", "screened")},
                      "by_kind": {k: [sum(1 for c in cs if c.kind == k), sum(1 for c in cs if c.kind == k and usable(c))]
                                  for k in sorted({c.kind for c in cs})},
                      "awards": len(awards), "eligible": n_elig, "max_message_chars": max(map(len, msgs)),
                      "provisional": provisional, "timings": timings}))


if __name__ == "__main__":
    asyncio.run(main())
