"""Audit probe: are the weekly audit's "separate" verdicts topic shifts inside one sitting? (bounded experiment)

measure   structural evidence for every proposed split (crossing replies, interleaving, gaps, shared people) and
          the sittings of the audited conversations. No model.
judge     the audit's own prompt with the local model, on three sets, in two presentations:
            proposed  the boundaries the audit's protocol draws in the conversations it audited
            separate  positive control: consecutive conversations in one channel, at least 6 hours apart
            sitting   negative control: one conversation of 40 to 149 messages with no gap over 20 minutes,
                      cut at its midpoint, so no topic boundary was selected
          presentations:
            original    8 messages of one coarse subtopic and 8 of the next, other messages hidden (as audited)
            contiguous  the 16 messages before and 16 from the boundary in order, nothing hidden, reply links shown
report    private HTML with representative cases (message text: private directory only)

Runs on the GPU host. Prints counts and rates only. Env: ANALYSIS_ENV_FILE, AUDIT_PROBE_DIR (private output).
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import random
import sys
from collections import Counter
from datetime import timedelta
from pathlib import Path

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis import audit as A          # noqa: E402
from panoptibot.analysis.llm import LLM              # noqa: E402
from panoptibot.analysis.pipeline import MSG_SQL, _msg   # noqa: E402

SEED = 20261228
SITTING_GAP = timedelta(minutes=30)
CONTROL_N = 60
WINDOW = 16
CONTIGUOUS_PROMPT = A.PROMPT.replace(
    "Excerpt B comes later than excerpt A; other unrelated messages may have been posted in between and are not "
    "shown.",
    "Excerpt B follows excerpt A directly: nothing was posted in between. Each message has a number; reply_to "
    "gives the number of the message it explicitly replies to, when it is shown.")


def private(name: str) -> Path:
    d = Path(os.environ.get("AUDIT_PROBE_DIR", "audit_probe")).expanduser()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d / name


def save(name: str, obj) -> None:
    fd = os.open(private(name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=str)


async def members(conn, conv: int) -> list:
    return await A._members(conn, conv)


def sittings(ms) -> list[list]:
    out: list[list] = []
    for m in ms:
        if out and m.at - out[-1][-1].at < SITTING_GAP:
            out[-1].append(m)
        else:
            out.append([m])
    return out


def structure(ms, leaving: set[int]) -> dict:
    """Evidence about one proposed split: how separable is the set it would move?"""
    pos = {m.id: k for k, m in enumerate(ms)}
    L = [m for m in ms if m.id in leaving]
    R = [m for m in ms if m.id not in leaving]
    inside = [m for m in ms if m.reply_to_id in pos]
    crossing = sum(1 for m in inside if (m.id in leaving) != (m.reply_to_id in leaving))
    flags = [m.id in leaving for m in ms]
    switches = sum(1 for a, b in zip(flags, flags[1:]) if a != b)
    first = pos[L[0].id]
    gap = (ms[first].at - ms[first - 1].at).total_seconds() if first else 0.0
    la, ra = {m.author_id for m in L}, {m.author_id for m in R}
    lo, hi = L[0].at, L[-1].at
    r_inside = sum(1 for m in R if lo <= m.at <= hi)
    return {"size": len(ms), "leaving": len(L), "leaving_present": len(L) / max(len(leaving), 1),
            "replies": len(inside), "crossing": crossing, "switches": switches, "gap_s": gap,
            "at_sitting_gap": gap >= SITTING_GAP.total_seconds(),
            "sittings": len(sittings(ms)), "shared_authors": len(la & ra) / max(len(la), 1),
            "r_within_leaving_span": r_inside / max(len(R), 1)}


async def proposals(conn) -> list[tuple[int, int, set[int]]]:
    rows = await (await conn.execute(
        "SELECT p.id, a.conversation_id, p.args->'leaving' FROM analysis.corrections p"
        " JOIN analysis.audits a ON a.id = p.audit_id WHERE p.op = 'split' AND p.status = 'proposed' ORDER BY p.id"
    )).fetchall()
    return [(pid, conv, set(leaving)) for pid, conv, leaving in rows]


def q(values: list[float], p: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(p * len(s)))] if s else float("nan")


async def measure(conn) -> None:
    props = await proposals(conn)
    rows, cache = [], {}
    for pid, conv, leaving in props:
        if conv not in cache:
            cache[conv] = await members(conn, conv)
        ms = cache[conv]
        if not any(m.id in leaving for m in ms):
            continue
        rows.append({"proposal": pid, "conversation": conv, **structure(ms, leaving)})
    save("structure.json", rows)
    n = len(rows)
    print(f"proposals {len(props)} measurable {n} conversations {len(cache)}")
    for k in ("crossing", "switches", "replies", "leaving", "size"):
        v = [r[k] for r in rows]
        print(f"  {k}: median {q(v, .5)} p25 {q(v, .25)} p75 {q(v, .75)}")
    print(f"  crossing >= 1: {sum(r['crossing'] >= 1 for r in rows)}  >= 3: {sum(r['crossing'] >= 3 for r in rows)}")
    print(f"  contiguous (at most 2 switches): {sum(r['switches'] <= 2 for r in rows)}")
    print(f"  boundary at a gap of 30+ min: {sum(r['at_sitting_gap'] for r in rows)}")
    print(f"  gap before the moved set, median s: {q([r['gap_s'] for r in rows], .5)}")
    print(f"  share of moved set's authors also in the rest, median: {q([r['shared_authors'] for r in rows], .5):.2f}")
    print(f"  share of remaining messages inside the moved set's time span, median: "
          f"{q([r['r_within_leaving_span'] for r in rows], .5):.2f}")
    sizes = [(len(ms), len(sittings(ms)), (ms[-1].at - ms[0].at).total_seconds() / 3600) for ms in cache.values()]
    print(f"  audited conversations with proposals: {len(sizes)}, one sitting (no 30-min gap): "
          f"{sum(s == 1 for _, s, _ in sizes)}, median hours {q([h for *_, h in sizes], .5):.1f}")


def contiguous_excerpt(ms) -> str:
    num = {m.id: k for k, m in enumerate(ms, 1)}
    return json.dumps([{"n": num[m.id], "timestamp": m.at.strftime("%Y-%m-%dT%H:%M:%S"), "speaker": m.author_name,
                        "reply_to": num.get(m.reply_to_id),
                        "message": (m.text or ("[attachment]" if m.has_media else ""))[:A.MESSAGE_MAX]} for m in ms],
                      ensure_ascii=False, indent=1)


async def build_sets(conn) -> list[dict]:
    rng = random.Random(SEED)
    items = []
    audited = [c for (c,) in await (await conn.execute(
        "SELECT DISTINCT conversation_id FROM analysis.audits WHERE kind = 'coherence'")).fetchall()]
    for conv in audited:
        ms = await members(conn, conv)
        if len(ms) < A.AUDIT_MIN:
            continue
        by_id = {m.id: m for m in ms}
        groups = [g for (g,) in await (await conn.execute(
            "SELECT array_agg(sm.message_id ORDER BY sm.message_id) FROM analysis.subtopics s"
            " JOIN analysis.subtopic_members sm ON sm.subtopic_id = s.id WHERE s.conversation_id = %s"
            " AND s.level = 0 GROUP BY s.id", (conv,))).fetchall()]
        for a, b, leaving in A.boundaries([m.id for m in ms], [[i for i in g if i in by_id] for g in groups]):
            k = next(i for i, m in enumerate(ms) if m.id == b[0])
            items.append({"set": "proposed", "conversation": conv, "a": a, "b": b,
                          "window": [m.id for m in ms[max(0, k - WINDOW):k + WINDOW]], "cut": b[0],
                          "structure": structure(ms, set(leaving))})
    pairs = await (await conn.execute(
        "WITH s AS (SELECT a.conversation_id c, c.container_id k, min(a.message_id) lo, max(a.message_id) hi,"
        " count(*) n FROM analysis.assignments a JOIN analysis.conversations c ON c.id = a.conversation_id"
        " WHERE c.status = 'active' GROUP BY 1, 2 HAVING count(*) >= 20),"
        " o AS (SELECT c, k, lo, hi, lead(c) OVER w nc, lead(lo) OVER w nlo FROM s WINDOW w AS (PARTITION BY k ORDER BY lo))"
        " SELECT o.c, o.nc FROM o JOIN v_messages x ON x.id = o.hi JOIN v_messages y ON y.id = o.nlo"
        " WHERE o.nc IS NOT NULL AND y.created_at - x.created_at >= interval '6 hours'")).fetchall()
    for c1, c2 in rng.sample(pairs, min(CONTROL_N, len(pairs))):
        m1, m2 = await members(conn, c1), await members(conn, c2)
        items.append({"set": "separate", "conversation": c1, "a": [m.id for m in m1[-A.SEG:]],
                      "b": [m.id for m in m2[:A.SEG]],
                      "window": [m.id for m in m1[-WINDOW:]] + [m.id for m in m2[:WINDOW]], "cut": m2[0].id})
    mids = [c for (c,) in await (await conn.execute(
        "SELECT a.conversation_id FROM analysis.assignments a JOIN analysis.conversations c ON c.id = a.conversation_id"
        " WHERE c.status = 'active' GROUP BY 1 HAVING count(*) BETWEEN 40 AND 149 ORDER BY 1")).fetchall()]
    rng.shuffle(mids)
    for conv in mids:
        if sum(i["set"] == "sitting" for i in items) == CONTROL_N:
            break
        ms = await members(conn, conv)
        if len(sittings([m for m in ms])) != 1 or any(b.at - a.at > timedelta(minutes=20) for a, b in zip(ms, ms[1:])):
            continue
        k = len(ms) // 2
        items.append({"set": "sitting", "conversation": conv, "a": [m.id for m in ms[k - A.SEG:k]],
                      "b": [m.id for m in ms[k:k + A.SEG]], "window": [m.id for m in ms[max(0, k - WINDOW):k + WINDOW]],
                      "cut": ms[k].id})
    return items


async def judge(conn) -> None:
    items = await build_sets(conn)
    ids = sorted({i for it in items for i in it["window"] + it["a"] + it["b"]})
    by_id = {r[0]: _msg(r) for r in await (await conn.execute(MSG_SQL + " WHERE m.id = ANY(%s)", (ids,))).fetchall()}
    model = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")
    print(f"items {Counter(i['set'] for i in items)} model {model}", flush=True)
    async with LLM(os.environ["LLM_ENDPOINT"], model, concurrency=8) as llm:
        async def ask(prompt: str) -> dict | None:
            for _ in range(3):
                out = await llm.json(prompt, A.SCHEMA, think=False, max_tokens=400)
                if isinstance(out, dict) and out.get("relation") in ("continuation", "subtopic_shift", "separate"):
                    return out
            return None

        async def one(it: dict) -> None:
            a = [by_id[i] for i in it["a"] if i in by_id]
            b = [by_id[i] for i in it["b"] if i in by_id]
            w = [by_id[i] for i in it["window"] if i in by_id]
            k = next((n for n, m in enumerate(w) if m.id == it["cut"]), len(w) // 2)
            it["original"] = await ask(A.PROMPT.format(a=A.excerpt(a), b=A.excerpt(b)))
            it["contiguous"] = await ask(CONTIGUOUS_PROMPT.format(a=contiguous_excerpt(w[:k]),
                                                                  b=contiguous_excerpt(w[k:])))
        await asyncio.gather(*map(one, items))
    save("judged.json", items)
    print(f"llm calls {llm.usage.calls} retries {llm.usage.retries} seconds {llm.usage.seconds:.0f}")
    for s in ("proposed", "separate", "sitting"):
        sub = [i for i in items if i["set"] == s]
        for v in ("original", "contiguous"):
            c = Counter((i[v] or {}).get("relation", "failed") for i in sub)
            print(f"  {s:9s} {v:10s} n={len(sub):3d} separate {c['separate']:3d} subtopic_shift "
                  f"{c['subtopic_shift']:3d} continuation {c['continuation']:3d} failed {c['failed']}")
    prop = [i for i in items if i["set"] == "proposed" and i["original"] and i["contiguous"]]
    flips = sum(i["original"]["relation"] == "separate" and i["contiguous"]["relation"] != "separate" for i in prop)
    print(f"  proposed: separate in original but not contiguous: {flips} of "
          f"{sum(i['original']['relation'] == 'separate' for i in prop)}")
    for lab, cond in (("crossing >= 1", lambda s: s["crossing"] >= 1), ("crossing 0", lambda s: s["crossing"] == 0)):
        sub = [i for i in prop if cond(i["structure"])]
        print(f"  proposed {lab}: n={len(sub)} separate original "
              f"{sum(i['original']['relation'] == 'separate' for i in sub)} contiguous "
              f"{sum(i['contiguous']['relation'] == 'separate' for i in sub)}")


async def report(conn) -> None:
    """Representative proposed boundaries: the most crossing replies, the most interleaved, a clean one, and
    flips, each shown as the contiguous window with the moved set marked and reply links."""
    items = [i for i in json.loads(private("judged.json").read_text()) if i["set"] == "proposed"]
    picks: dict[str, dict] = {}
    by_cross = sorted(items, key=lambda i: -i["structure"]["crossing"])
    for label, it in (("most explicit replies across the boundary", by_cross[0] if by_cross else None),
                      ("most interleaved moved set", max(items, key=lambda i: i["structure"]["switches"], default=None)),
                      ("cleanest: contiguous, no crossing replies", next((i for i in items if i["structure"]["crossing"] == 0
                                                                          and i["structure"]["switches"] <= 2), None)),
                      ("separate as audited, not separate in context", next((i for i in by_cross if i.get("original")
                       and i["original"]["relation"] == "separate" and i.get("contiguous")
                       and i["contiguous"]["relation"] != "separate"), None)),
                      ("separate in both presentations", next((i for i in by_cross if i.get("original")
                       and i["original"]["relation"] == "separate" and i.get("contiguous")
                       and i["contiguous"]["relation"] == "separate"), None))):
        if it:
            picks[label] = it
    ids = sorted({i for it in picks.values() for i in it["window"]})
    by_id = {r[0]: _msg(r) for r in await (await conn.execute(MSG_SQL + " WHERE m.id = ANY(%s)", (ids,))).fetchall()}
    leaving_of = {}
    for it in picks.values():
        rows = await (await conn.execute(
            "SELECT p.args->'leaving' FROM analysis.corrections p JOIN analysis.audits a ON a.id = p.audit_id"
            " WHERE a.conversation_id = %s AND p.op = 'split' AND (p.args->'leaving') @> %s::jsonb",
            (it["conversation"], json.dumps([it["b"][0]])))).fetchall()
        leaving_of[id(it)] = set(rows[0][0]) if rows else set(it["b"])
    out = ["<!doctype html><meta charset=utf-8><title>Audit probe (private)</title><style>"
           "body{font:14px system-ui;max-width:1000px;margin:2em auto;padding:0 1em}"
           ".m{padding:2px 6px;border-left:4px solid #ccc;margin:1px 0}.L{border-color:#c33;background:#fff3f3}"
           ".cut{border-top:2px dashed #333}.x{color:#c33;font-weight:600}small{color:#666}</style>",
           "<h1>Audit probe: representative proposed splits</h1><p>Private. Red: the messages the split would move. "
           "Dashed line: where the audit's excerpt B starts. A reply arrow in red crosses the proposed boundary.</p>"]
    for label, it in picks.items():
        s, L = it["structure"], leaving_of[id(it)]
        num = {i: k for k, i in enumerate(it["window"], 1)}
        out.append(f"<h2>{html.escape(label)}</h2><p><small>conversation {it['conversation']}: {s['size']} messages, "
                   f"{s['leaving']} would move, {s['crossing']} of {s['replies']} explicit replies cross, "
                   f"{s['switches']} switches between kept and moved, gap before the moved set "
                   f"{s['gap_s']:.0f} s.</small></p>")
        for v in ("original", "contiguous"):
            o = it.get(v) or {}
            out.append(f"<p><b>{v}</b>: {html.escape(str(o.get('relation')))}: {html.escape(o.get('reason', ''))}</p>")
        for i in it["window"]:
            m = by_id.get(i)
            if not m:
                continue
            cross = m.reply_to_id and ((i in L) != (m.reply_to_id in L))
            rep = f" <span class={'x' if cross else ''}>↩ {num.get(m.reply_to_id, 'earlier')}</span>" if m.reply_to_id else ""
            out.append(f"<div class='m{' L' if i in L else ''}{' cut' if i == it['cut'] else ''}'><small>{num[i]} "
                       f"{m.at:%H:%M}</small> <b>{html.escape(m.author_name)}</b>: "
                       f"{html.escape((m.text or '[attachment]')[:400])}{rep}</div>")
    fd = os.open(private("cases.html"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(out))
    print(f"cases {len(picks)} written")


async def main(cmd: str) -> None:
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"], connect_timeout=20) as conn:
        await {"measure": measure, "judge": judge, "report": report}[cmd](conn)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "measure"))
