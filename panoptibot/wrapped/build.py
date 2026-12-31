"""Individual Wrapped rows (docs/architecture.md, "Planned: individual Wrapped").

One row per member and finished period (week, month or year, in the server's time zone): numbers, member, emoji
and sticker ids, and the ids of messages to quote. No text and no names are stored; the renderer
(panoptibot/wrapped/draw.py) reads those live. Quoted messages are always the member's own and are quoted only
after the screen (panoptibot/observer/editor.py) passed them with their neighbours.

build() is pure and needs no model; screen() runs the local model on the quote candidates and apply() drops every
block whose quote did not pass.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from panoptibot.observer import editor as ED
from panoptibot.observer import facts as F
from panoptibot.observer import findings as FD
from panoptibot.observer import lore as L

VERSION = 1
PERIODS = ("week", "month", "year")
QUIET = {"week": 20, "month": 60, "year": 300}             # fewer messages: numbers and hours only
ELIGIBLE = {"month": (60, 8), "year": (300, 30)}           # messages and active days to hold a distinction
USUAL_BACK = {"week": 12, "month": 6, "year": 1}           # earlier periods that make a member's usual
USUAL_SHOWN = 1.2                                          # shown only when this far above the usual
REACTED_MIN = 3                                            # distinct people reacting before a message is "most reacted"
EXPRESSION = {"month": 5, "year": 15}                      # a member's uses of a term before it is theirs
EXPRESSION_ZIPF = 3.0                                      # rarer than this in general use
EXPRESSION_SHARE = 0.4                                     # share of the server's uses that are the member's
EXPRESSION_SAMPLES = 3
TERM_OK = {"unknown_to_me", "internet_slang_or_meme", "name_of_media_product_person_or_place"}
CUSTOM = re.compile(r"<(a?):[\w~]{2,32}:(\d{15,22})>")
SEED = 20261231


# ---------------------------------------------------------------- periods

def bounds(period: str, day: date) -> tuple[date, date]:
    """The period containing `day`: (first day, first day after), weeks starting on Monday."""
    if period == "week":
        start = day - timedelta(days=day.weekday())
        return start, start + timedelta(days=7)
    if period == "month":
        start = day.replace(day=1)
        return start, (start + timedelta(days=32)).replace(day=1)
    start = day.replace(month=1, day=1)
    return start, start.replace(year=start.year + 1)


def latest(period: str, now: datetime, tz: ZoneInfo) -> tuple[date, date]:
    """The last period that has ended by `now` in the server's time zone."""
    start, _ = bounds(period, now.astimezone(tz).date())
    return bounds(period, start - timedelta(days=1))


def _at(d: date, tz: ZoneInfo) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=tz)


# ---------------------------------------------------------------- rows

def build(h: F.History, stickers: dict[int, list[int]], period: str, start: date, end: date,
          known: dict[str, str] | None = None, to: dict | None = None) -> tuple[list[dict], list[ED.Candidate]]:
    """Rows for every member who wrote in the period, and the quote candidates they refer to by key.
    `stickers`: message id -> sticker ids. `known`: the local model's reading of terms (lore_report.classify);
    terms it has not read are left out. `to` (findings.responding_to) can be passed in when building several
    periods."""
    tz = h.tz
    t0, t1 = _at(start, tz), _at(end, tz)
    msgs = h.between(t0, t1)
    to = FD.responding_to(h) if to is None else to
    by = defaultdict(list)
    for m in msgs:
        by[m.author].append(m)
    ndays = (end - start).days
    usual = _usual(h, period, start, by)
    answered, answered_by = defaultdict(Counter), defaultdict(Counter)
    for m in msgs:
        t = to.get(m.id)
        if t is not None:
            answered[m.author][t.author] += 1
            answered_by[t.author][m.author] += 1
    emoji = defaultdict(Counter)
    animated = {}
    for m in msgs:
        for a, i in CUSTOM.findall(m.text):
            emoji[m.author][int(i)] += 1
            animated[int(i)] = bool(a)
        for u, r in h.reactions.get(m.id, []):
            if e := CUSTOM.fullmatch(r.strip()):
                emoji[u][int(e.group(2))] += 1
                animated[int(e.group(2))] = bool(e.group(1))
    distinctions = _distinctions(h, period, msgs, by, to, stickers) if period in ELIGIBLE else {}
    expressions = _expressions(h, period, msgs, by, known or {}) if period in EXPRESSION else {}
    rows, cands = [], []
    for a, ms in sorted(by.items()):
        per_day = Counter(m.at.astimezone(tz).date() for m in ms)
        busiest, busiest_n = max(per_day.items(), key=lambda kv: (kv[1], -kv[0].toordinal()))
        quiet = len(ms) < QUIET[period]
        row = {"v": VERSION, "period": period, "start": start.isoformat(), "end": end.isoformat(), "tz": tz.key,
               "member": a, "quiet": quiet,
               "numbers": {"messages": len(ms), "active_days": len(per_day), "days": ndays,
                           "busiest_day": busiest.isoformat(), "busiest_day_messages": busiest_n},
               "hours": [sum(m.at.astimezone(tz).hour == k for m in ms) for k in range(24)]}
        if quiet:
            rows.append(row)
            continue
        u = usual.get(a)
        row["usual"] = {"ratio": round(len(ms) / u, 1)} if u and len(ms) / u >= USUAL_SHOWN else None
        row["days"] = [per_day.get(start + timedelta(days=k), 0) for k in range(ndays)] if period != "week" else None
        row["emoji"] = [{"id": i, "animated": animated[i], "count": n} for i, n in emoji[a].most_common(3)]
        st = Counter(s for m in ms for s in stickers.get(m.id, []))
        row["sticker"] = {"id": st.most_common(1)[0][0], "count": st.most_common(1)[0][1]} if st else None
        for key, c in (("answered", answered[a]), ("answered_by", answered_by[a])):
            row[key] = {"member": c.most_common(1)[0][0], "count": c.most_common(1)[0][1]} if c else None
        top = max(ms, key=lambda m: (len({u for u, _ in h.reactions.get(m.id, [])}), -m.id))
        people = len({u for u, _ in h.reactions.get(top.id, [])})
        row["top_message"] = None
        if people >= REACTED_MIN:
            key = f"{period}:{start}:{a}:top"
            cands.append(_cand(h, key, "reacted", {"people": people}, [top], a))
            row["top_message"] = {"message": top.id, "people": people, "_cand": key}
        row["distinction"] = distinctions.get(a)
        row["expressions"] = []
        for term, uses, sample in expressions.get(a, []):
            key = f"{period}:{start}:{a}:term:{term}"
            cands.append(_cand(h, key, "term", {"term": term, "uses": uses}, sample, a))
            row["expressions"].append({"term": term, "uses": uses, "_cand": key})
        if period == "year":
            first = ms[0]
            key = f"{period}:{start}:{a}:first"
            cands.append(_cand(h, key, "first", {}, [first], a))
            row["first_message"] = {"message": first.id, "_cand": key}
            row["longest_wait"] = _longest_wait(h, ms, to, t1)
        rows.append(row)
    return rows, cands


def _cand(h, key, kind, values, msgs, author) -> ED.Candidate:
    return ED.Candidate(key, kind, values, "individual Wrapped quote", [author], [m.id for m in msgs], [],
                        ED._lines(h, msgs, 600))


def _usual(h: F.History, period: str, start: date, by: dict) -> dict[int, float]:
    """A member's mean messages per period over the earlier periods wholly inside the archive."""
    if not h.msgs:
        return {}
    first = h.msgs[0].at.astimezone(h.tz).date()
    spans, s = [], start
    for _ in range(USUAL_BACK[period]):
        s, e = bounds(period, s - timedelta(days=1))
        if s < first:
            break
        spans.append((s, e))
    if not spans:
        return {}
    out = {}
    for a in by:
        counts = [sum(1 for m in h.between(_at(s, h.tz), _at(e, h.tz)) if m.author == a) for s, e in spans]
        if sum(1 for c in counts if c) >= max(1, len(spans) // 2):
            out[a] = statistics.mean(counts)
    return out


def _longest_wait(h, ms, to, t1) -> dict | None:
    """The longest a message of theirs waited before someone answered it (answered before the period ended)."""
    mine = {m.id: m for m in ms}
    first_answer = {}
    for m in h.between(ms[0].at, t1):
        t = to.get(m.id)
        if t is not None and t.id in mine and t.id not in first_answer:
            first_answer[t.id] = m.at
    waits = [(at - mine[i].at).total_seconds() / 60 for i, at in first_answer.items()]
    return {"minutes": int(max(waits))} if waits else None


def _expressions(h, period, msgs, by, known) -> dict[int, list]:
    """Terms that are the member's own: rare in general use, mostly theirs on the server, read by the local model
    as unknown, slang or a name rather than a general or foreign word. Up to three per member, each with a seeded
    sample of the member's uses for the screen."""
    names = frozenset(p.lower() for n in h.names.values() for p in (n or "").split() if len(p) >= 3)
    c = L.count(((m.id, m.author, m.at, m.text) for m in msgs), lambda at: 0, names, min_total=EXPRESSION[period])
    out = {}
    for a, ms in by.items():
        mine = Counter(t for m in ms for t in set(L.terms(m.text, names)))
        picks = []
        for t, n in mine.most_common():
            if n < EXPRESSION[period] or len(picks) >= 3:
                break
            total = sum(c.by_term.get(t, {}).values()) or n
            if t.startswith(":") or L.EMOJI.search(t) or known.get(t) not in TERM_OK or n / total < EXPRESSION_SHARE:
                continue
            if math.log10(L.rarity(t)) + 9 > EXPRESSION_ZIPF:
                continue
            if any(t in p[0].split() or p[0] in t.split() for p in picks):
                continue
            uses = [m for m in ms if t in L.terms(m.text, names)]
            rnd = random.Random(f"{SEED}:{period}:{a}:{t}")
            picks.append((t, n, sorted(rnd.sample(uses, min(EXPRESSION_SAMPLES, len(uses))), key=lambda m: m.id)))
        if picks:
            out[a] = picks
    return out


def expression_candidates(h: F.History, period: str, start: date, end: date) -> list[str]:
    """Terms that could become someone's expression before the model's reading: what classify() must read."""
    t0, t1 = _at(start, h.tz), _at(end, h.tz)
    msgs = h.between(t0, t1)
    by = defaultdict(list)
    for m in msgs:
        by[m.author].append(m)
    names = frozenset(p.lower() for n in h.names.values() for p in (n or "").split() if len(p) >= 3)
    c = L.count(((m.id, m.author, m.at, m.text) for m in msgs), lambda at: 0, names, min_total=EXPRESSION[period])
    out = set()
    for ms in by.values():
        mine = Counter(t for m in ms for t in set(L.terms(m.text, names)))
        for t, n in mine.items():
            total = sum(c.by_term.get(t, {}).values()) or n
            if n >= EXPRESSION[period] and n / total >= EXPRESSION_SHARE and not t.startswith(":") \
                    and not L.EMOJI.search(t) and math.log10(L.rarity(t)) + 9 <= EXPRESSION_ZIPF:
                out.add(t)
    return sorted(out)


def _distinctions(h, period, msgs, by, to, stickers) -> dict[int, dict]:
    """One distinction per eligible member: where they stand out most against the others, greedily so no metric
    is used twice. Captions state the member's value and the server's, so they are true whatever the rank."""
    tz = h.tz
    hr = lambda m: m.at.astimezone(tz).hour                                     # noqa: E731
    days = {a: len({m.at.astimezone(tz).date() for m in ms}) for a, ms in by.items()}
    lo_n, lo_d = ELIGIBLE[period]
    elig = [a for a, ms in by.items() if len(ms) >= lo_n and days[a] >= lo_d]
    if len(elig) < 3:
        return {}
    starts, last_in = Counter(), {}
    for m in msgs:
        p = last_in.get(m.channel)
        if p is None or (m.at - p).total_seconds() >= 3600:
            starts[m.author] += 1
        last_in[m.channel] = m.at
    received, rx, given = Counter(), Counter(), Counter()
    for m in msgs:
        t = to.get(m.id)
        if t is not None:
            received[t.author] += 1
        rx[m.author] += len({u for u, _ in h.reactions.get(m.id, [])})
        for u, _ in h.reactions.get(m.id, []):
            given[u] += 1
    emo = defaultdict(set)
    for m in msgs:
        for _, i in CUSTOM.findall(m.text):
            emo[m.author].add(i)
    n = len(msgs)
    M = {
        "night": ("Night watch", lambda a: sum(hr(m) < 5 for m in by[a]) / len(by[a]),
                  sum(hr(m) < 5 for m in msgs) / n, "{v:.0%} of your messages arrived between midnight and 5 a.m. (server: {s:.0%})"),
        "early": ("First shift", lambda a: sum(5 <= hr(m) < 9 for m in by[a]) / len(by[a]),
                  sum(5 <= hr(m) < 9 for m in msgs) / n, "{v:.0%} of your messages arrived between 5 and 9 a.m. (server: {s:.0%})"),
        "weekend": ("Weekend shift", lambda a: sum(m.at.astimezone(tz).weekday() >= 5 for m in by[a]) / len(by[a]),
                    sum(m.at.astimezone(tz).weekday() >= 5 for m in msgs) / n,
                    "{v:.0%} of your messages came on a Saturday or Sunday (server: {s:.0%})"),
        "starter": ("Breaks the silence", lambda a: starts[a] / len(by[a]), sum(starts.values()) / n,
                    "{v:.0%} of your messages came after an hour or more of quiet in the channel (server: {s:.0%})"),
        "answered": ("Most answered", lambda a: received[a] / len(by[a]), sum(received.values()) / n,
                     "{v:.2f} answers per message you sent (server: {s:.2f})"),
        "reacted": ("Crowd pleaser", lambda a: rx[a] / len(by[a]), sum(rx.values()) / n,
                    "{v:.2f} reactions per message (server: {s:.2f})"),
        "giver": ("Reaction machine", lambda a: given[a] / days[a], None,
                  "{v:.1f} reactions given per active day (median: {s:.1f})"),
        "sticker": ("Sticker department", lambda a: sum(bool(stickers.get(m.id)) for m in by[a]) / len(by[a]),
                    sum(bool(stickers.get(m.id)) for m in msgs) / n, "{v:.0%} of your messages were stickers (server: {s:.0%})"),
        "explorer": ("Patrols every wing", lambda a: len({m.channel for m in by[a]}), None,
                     "you posted in {v:.0f} channels (median: {s:.0f})"),
        "attendance": ("Perfect attendance", lambda a: days[a], None, "{v:.0f} days with at least one message (median: {s:.0f})"),
        "emoji": ("Emoji range", lambda a: len(emo[a]), None, "{v:.0f} different custom emoji in your messages (median: {s:.0f})"),
    }
    vals = {k: {a: f(a) for a in elig} for k, (_, f, _, _) in M.items()}
    z = {}
    for k, v in vals.items():
        mu, sd = statistics.mean(v.values()), statistics.pstdev(v.values()) or 1
        for a, x in v.items():
            z[(a, k)] = (x - mu) / sd
    out, used_k = {}, set()
    for (a, k), sc in sorted(z.items(), key=lambda kv: (-kv[1], kv[0])):
        if a in out or k in used_k or sc < 0.5:
            continue
        used_k.add(k)
        title, _, server, tmpl = M[k]
        ref = server if server is not None else statistics.median(vals[k].values())
        first = vals[k][a] >= max(vals[k].values())
        out[a] = {"title": title, "caption": tmpl.format(v=vals[k][a], s=ref) + (" Highest on the server." if first else "")}
    return out


# ---------------------------------------------------------------- screening

def fingerprint(c: ED.Candidate) -> str:
    return hashlib.sha256(json.dumps([c.key, [line["id"] for line in c.lines]]).encode()).hexdigest()[:16]


def usable(c: ED.Candidate) -> bool:
    """The screen allowed the candidate and named none of its lines."""
    sc = c.screen or {}
    return bool(sc.get("publishable")) and not (set(sc.get("unsafe_ids") or []) & {line["id"] for line in c.lines})


def apply(rows: list[dict], cands: list[ED.Candidate], h: F.History) -> list[dict]:
    """Rows with every quote that did not pass removed, expressions given a reference into a passing message of
    the member's, and the candidate keys dropped. Unscreened candidates count as not passing."""
    ok = {c.key: c for c in cands if usable(c)}
    out = []
    for row in rows:
        row = dict(row)
        for key in ("top_message", "first_message"):
            if row.get(key):
                row[key] = {k: v for k, v in row[key].items() if k != "_cand"} if row[key]["_cand"] in ok else None
        exprs = []
        for e in row.get("expressions") or []:
            c = ok.get(e["_cand"])
            ref = _span(h, c, e["term"]) if c else None
            if ref:
                exprs.append(ref | {"uses": e["uses"]})
        if "expressions" in row:
            row["expressions"] = exprs
        out.append(row)
    return out


def _span(h: F.History, c: ED.Candidate, term: str) -> dict | None:
    """(message, start, end) of the term's first appearance in one of the candidate's messages."""
    words = term.split()
    pat = re.compile(r"(?<![\w'])" + r"[\W_]+".join(re.escape(w) for w in words) + r"(?![\w'])", re.I)
    for i in c.messages:
        m = h.by_id.get(i)
        if m and (s := pat.search(m.text)):
            return {"message": m.id, "start": s.start(), "end": s.end()}
    return None


async def screen(llm, h: F.History, cands: list[ED.Candidate], cache: dict) -> int:
    """Screens the candidates not in `cache` (fingerprint -> screen) and adds them to it. Returns how many ran."""
    from panoptibot.observer import issue as OI
    todo = [c for c in cands if fingerprint(c) not in cache]
    await ED.screen(llm, todo, OI.context_of(h))
    for c in todo:
        cache[fingerprint(c)] = c.screen
    for c in cands:
        c.screen = cache.get(fingerprint(c))
    return len(todo)
