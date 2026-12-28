"""Chronicle, first version: which events mattered, as distinct from which were loud.

Two measures per conversation of the graph, both as of a date and using only evidence that existed then:
- prominence: how big it was at the time (messages, people, reactions, laughter), as a percentile among the
  conversations of its own week;
- significance: what happened afterwards. Later conversations whose judged relation points back to it
  (continues, references, recurring topic), explicit replies into it from later conversations, and server
  expressions first observed inside it, weighted by how widely they were adopted afterwards.
A sleeper has much more significance than prominence: the short exchange that started a running joke.

Significance counts only evidence within HORIZON of a conversation's last message, so an old conversation does not
outscore a recent one merely by having been observed for longer. Conversations whose horizon has not yet passed are
marked incomplete and left out of sleepers and of the correlation.

Lore births extend the Chronicle over the whole history (the graph covers only recent weeks): each distinctly
server expression's first observed use is an event, weighted by its later life.

Every run stores a snapshot (scores and the evidence behind them), so a later run can show how an interpretation
changed and why, without rewriting the earlier one. Nothing here prints text.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

import psycopg

from panoptibot.observer import facts as F
from panoptibot.observer import lore as L

RELATION_WEIGHT = {"continues": 1.0, "references": 1.5, "recurring_topic": 0.5}
UNCOMMON = 10 ** (3 - 9)        # general frequency below Zipf 3: a word the server could plausibly have coined
HORIZON = timedelta(days=14)
SLEEPER_EVIDENCE = 2            # pieces (relations, replies in, expressions): one model-judged relation is too thin    # inside the relation window (30 days), so every kind of evidence can occur in it


@dataclass
class Event:
    key: str                          # conv:<id> or lore:<term>
    kind: str                         # conversation | lore_birth
    at: datetime
    title: str | None
    channel: str
    people: list[int]
    prominence: float                 # 0..1
    significance: float               # 0..inf, log-scaled evidence
    evidence: dict = field(default_factory=dict)

    sleeper: bool = False
    horizon_complete: bool = True     # HORIZON has passed since its last message, as of the snapshot


def mark_sleepers(events: list[Event]) -> None:
    """Quiet at the time (prominence at most 0.5) and in the top tenth of significance among conversations with any
    later evidence and a complete horizon, with at least SLEEPER_EVIDENCE independent pieces of evidence (on
    2026-12-28 every candidate rested on a single judged relation). Relative, so the bar rises as the history and
    its evidence grow."""
    eligible = [e for e in events if e.kind == "conversation" and e.horizon_complete]
    sig = sorted(e.significance for e in eligible if e.significance > 0)
    if not sig:
        return
    bar = sig[int(0.9 * (len(sig) - 1))]
    for e in eligible:
        pieces = sum(len(e.evidence.get(k, [])) for k in ("later_relations", "replies_in_from_later",
                                                           "lore_first_observed_here"))
        e.sleeper = e.prominence <= 0.5 and e.significance >= bar > 0 and pieces >= SLEEPER_EVIDENCE


async def conversations(conn: psycopg.AsyncConnection, h: F.History, counts: L.Counts, asof: datetime) -> list[Event]:
    rows = await (await conn.execute(
        "SELECT a.conversation_id, a.message_id, c.title FROM analysis.assignments a"
        " JOIN analysis.conversations c ON c.id = a.conversation_id AND c.status = 'active'")).fetchall()
    members: dict[int, list[F.Msg]] = defaultdict(list)
    titles = {}
    for cid, mid, title in rows:
        m = h.by_id.get(mid)
        if m is not None and m.at < asof:
            members[cid].append(m)
            titles[cid] = title
    for ms in members.values():
        ms.sort(key=lambda m: m.at)
    start = {cid: ms[0].at for cid, ms in members.items() if ms}
    until = {cid: min(ms[-1].at + HORIZON, asof) for cid, ms in members.items() if ms}   # evidence counted before this

    later_refs: dict[int, list] = defaultdict(list)
    for a, b, kind, ev in await (await conn.execute(
            "SELECT a_id, b_id, kind, evidence FROM analysis.relations"
            " WHERE kind IN ('continues', 'references', 'recurring_topic')")).fetchall():
        if a in start and b in start:
            early, late = (a, b) if start[a] <= start[b] else (b, a)
            if start[late] < until[early]:
                cited = {"confidence": ev.get("confidence"), "cited_early": ev.get("evidence_a" if early == a else "evidence_b", []),
                         "cited_late": ev.get("evidence_b" if early == a else "evidence_a", [])}
                later_refs[early].append((kind, late, cited))
    of = {m.id: cid for cid, ms in members.items() for m in ms}
    replies_in: dict[int, list] = defaultdict(list)
    for cid, ms in members.items():
        for m in ms:
            parent = of.get(m.reply_to) if m.reply_to else None
            if parent is not None and parent != cid and start.get(parent, asof) < start[cid] and m.at < until[parent]:
                replies_in[parent].append(m.id)
    born: dict[int, list] = defaultdict(list)
    candidates = {t: of[mid] for t, (at, _, mid) in counts.first.items()
                  if mid in of and at < asof and L.rarity(t) < UNCOMMON}
    later: dict[str, list[tuple[int, int]]] = defaultdict(list)     # uses outside the birth conversation, in its horizon
    names = frozenset(p.lower() for n in h.names.values() for p in n.split() if len(p) >= 3)
    first_at = min((start[c] for c in set(candidates.values())), default=asof)
    for m in h.msgs:
        if m.at < first_at:
            continue
        if m.at >= asof:
            break
        for t in set(L.terms(m.text, names)) & candidates.keys():
            if of.get(m.id) != candidates[t] and m.at < until[candidates[t]]:
                later[t].append((m.id, m.author))
    for t, cid in candidates.items():
        people = {a for _, a in later.get(t, [])}
        if len(people) >= 2:
            born[cid].append((t, len(later[t]), len(people)))

    by_week: dict = defaultdict(list)
    feats = {}
    for cid, ms in members.items():
        f = F.features(h, ms, len(ms))
        feats[cid] = f
        local = ms[0].at.astimezone(h.tz)
        by_week[local.isocalendar()[:2]].append(cid)
    raw = {cid: math.log1p(f["messages"]) + 0.5 * f["people"] + 0.3 * math.log1p(f["reactions"]) + 2 * f["laugh_rate"]
           for cid, f in feats.items()}
    prominence = {}
    for cids in by_week.values():
        ranked = sorted(cids, key=lambda c: raw[c])
        for k, cid in enumerate(ranked):
            prominence[cid] = (k + 1) / len(ranked)
    out = []
    for cid, ms in members.items():
        refs = later_refs.get(cid, [])
        lore_born = born.get(cid, [])
        sig = (sum(RELATION_WEIGHT[k] for k, _, _ in refs) + 0.5 * len(replies_in.get(cid, []))
               + sum(math.log10(1 + uses) * people / 3 for _, uses, people in lore_born))
        out.append(Event(f"conv:{cid}", "conversation", ms[0].at, titles.get(cid), h.channel_name(ms[0].channel),
                         sorted({m.author for m in ms}), round(prominence[cid], 3), round(math.log1p(sig), 3),
                         {"later_relations": [{"kind": k, "conversation": c, **cited} for k, c, cited in refs],
                          "replies_in_from_later": replies_in.get(cid, [])[:20],
                          "lore_first_observed_here": [{"term": t, "uses_since": n, "people": p}   # outside it, before asof
                                                       for t, n, p in lore_born],
                          "messages": len(ms), "features": feats[cid]},
                         horizon_complete=ms[-1].at + HORIZON <= asof))
    return out


def lore_births(h: F.History, counts: L.Counts, limit: int = 60) -> list[Event]:
    lives = [l for t in counts.by_term if (l := L.life(counts, t)) and l.specificity >= 2 and l.people >= 3
             and l.total >= 10]
    lives.sort(key=lambda l: -L.score(l))
    out = []
    for l in lives[:limit]:
        at, author, mid = counts.first[l.term]
        m = h.by_id.get(mid)
        out.append(Event(f"lore:{l.term}", "lore_birth", at, l.term, h.channel_name(m.channel) if m else "unknown",
                         [author], 0.0, round(math.log1p(L.score(l) / 10), 3),
                         {"first_message": mid, "uses_since": l.total, "people": l.people, "status": l.status,
                          "peak_week": str(counts.periods[l.peak_period]), "revivals": l.revivals}))
    return out


def snapshot(events: list[Event], asof: datetime, previous: dict | None) -> dict:
    """Scores and evidence as of `asof`, and what changed since the previous snapshot."""
    now = {e.key: {"prominence": e.prominence, "significance": e.significance} for e in events}
    changed = []
    if previous:
        for k, v in now.items():
            before = previous["scores"].get(k)
            if before and v["significance"] - before["significance"] >= 0.5:
                changed.append({"key": k, "from": before["significance"], "to": v["significance"]})
    return {"asof": asof.isoformat(), "scores": now, "changed": changed,
            "events": [asdict(e) | {"at": e.at.isoformat()} for e in events]}


def dumps(snap: dict) -> str:
    return json.dumps(snap, ensure_ascii=False, indent=1, default=str)


def spearman(xs: list[float], ys: list[float]) -> float:
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        k = 0
        while k < len(order):
            j = k
            while j + 1 < len(order) and v[order[j + 1]] == v[order[k]]:
                j += 1
            for i in order[k:j + 1]:
                r[i] = (k + j) / 2
            k = j + 1
        return r
    if len(xs) < 3:
        return float("nan")
    rx, ry = ranks(xs), ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    var = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return cov / var if var else float("nan")


def report(h: F.History, events: list[Event], snap: dict) -> str:
    import html

    from panoptibot.observer.render import CSS, REVIEW_JS, _radios, savebar
    E = html.escape
    convs = [e for e in events if e.kind == "conversation"]
    births = sorted((e for e in events if e.kind == "lore_birth"), key=lambda e: e.at)
    titles = {e.key: e.title or "untitled" for e in convs}
    complete = [e for e in convs if e.horizon_complete]
    rho = spearman([e.prominence for e in complete], [e.significance for e in complete])

    def line(mid: int) -> str:
        m = h.by_id.get(mid)
        if m is None:
            return "<div class='m'>(no longer visible)</div>"
        return (f"<div class='m'><small>{m.at.astimezone(h.tz):%d %b %H:%M}</small> <b>{E(h.names.get(m.author, '?'))}</b>: "
                f"{E((m.text or '[attachment]')[:300])}</div>")

    def evidence(e: Event) -> str:
        """Everything behind a sleeper's score, message by message, so a reader can judge whether it holds."""
        ev, parts = e.evidence, []
        for r in ev["later_relations"]:
            parts.append(f"<h3>{E(r['kind'])} (confidence {E(str(r.get('confidence')))}) from: "
                         f"{E(titles.get('conv:' + str(r['conversation']), 'untitled'))}</h3><div>cited here:</div>"
                         + "".join(map(line, r.get("cited_early", []))) + "<div>cited in the later one:</div>"
                         + "".join(map(line, r.get("cited_late", []))))
        for mid in ev["replies_in_from_later"]:
            m = h.by_id.get(mid)
            parts.append("<h3>explicit reply from a later conversation</h3>" + line(mid)
                         + (f"<div>replying to:</div>{line(m.reply_to)}" if m and m.reply_to else ""))
        for x in ev["lore_first_observed_here"]:
            parts.append(f"<h3>first observed here: {E(x['term'])}, then {x['uses_since']} uses by {x['people']} "
                         "people within the horizon</h3>")
        return (f"<div class='row'><div><h2>{E(e.title or 'untitled')}</h2><div class='meta'>"
                f"{e.at.astimezone(h.tz):%a %d %b %Y %H:%M} · {E(e.channel)} · {ev['messages']} messages · prominence "
                f"{e.prominence:.2f} · significance {e.significance:.2f}</div></div><div class='ev'>{''.join(parts)}"
                "</div></div>")

    def card(e: Event) -> str:
        ev = e.evidence
        rel = "".join(f"<div>{E(r['kind'])} from: {E(titles.get('conv:' + str(r['conversation']), 'untitled'))}</div>"
                      for r in ev["later_relations"])
        lore = ", ".join(f"{E(x['term'])} ({x['uses_since']} uses, {x['people']} people)"
                         for x in ev["lore_first_observed_here"])
        names = ", ".join(E(h.names.get(p, "?")) for p in e.people[:8])
        return (f"<div class='row'><div><h2>{E(e.title or 'untitled')}{' <span class=badge>sleeper</span>' if e.sleeper else ''}"
                f"</h2><div class='meta'>{e.at.astimezone(h.tz):%a %d %b %Y %H:%M} · {E(e.channel)} · {ev['messages']} "
                f"messages · {names}</div></div><div class='ev'><table><tr><td>prominence</td><td>{e.prominence:.2f} "
                f"(percentile in its week)</td></tr><tr><td>significance</td><td>{e.significance:.2f}</td></tr>"
                f"<tr><td>later relations</td><td>{rel or 'none'}</td></tr><tr><td>replies from later</td>"
                f"<td>{len(ev['replies_in_from_later'])}</td></tr><tr><td>expressions first observed here</td>"
                f"<td>{lore or 'none'}</td></tr></table><fieldset class='review' data-kind='chronicle' "
                f"data-item='{E(e.key)}'>{_radios('c' + e.key, 'assessment', ['mattered', 'did_not_matter', 'unsure'])}"
                f"<textarea data-f='note' placeholder='why, in a few words'></textarea></fieldset></div></div>")

    hindsight = sorted((e for e in convs if e.significance > 0), key=lambda e: -e.significance)[:25]
    loud = sorted(convs, key=lambda e: -e.prominence * (e.evidence["messages"] ** 0.5))[:10]
    birth_rows = "".join(
        f"<tr><td>{e.at.astimezone(h.tz):%Y-%m-%d}</td><td>{E(e.title)}</td><td>{E(h.names.get(e.people[0], '?'))}</td>"
        f"<td>{e.evidence['uses_since']}</td><td>{e.evidence['people']}</td><td>{E(e.evidence['status'])}</td></tr>"
        for e in births)
    changed = "".join(f"<div>{E(titles.get(c['key'], c['key']))}: {c['from']:.2f} to {c['to']:.2f}</div>"
                      for c in snap["changed"]) or "no earlier snapshot, or nothing changed by 0.5 or more"
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Chronicle (private)</title><style>{CSS}</style>
</head><body data-page="chronicle">{savebar("chronicle")}<header><div class="kicker">Panoptibot · Chronicle · private report · as of {E(snap['asof'][:16])}</div>
<h1>What mattered, and what was merely loud</h1><div class="meta">{len(convs)} conversations of the graph and
{len(births)} expression births over the whole history. Prominence is a conversation's size, people, reactions and
laughter as a percentile within its week; significance is what came after (later conversations relating back,
replies from later conversations, expressions first observed in it and their later adoption), counting only
evidence within {HORIZON.days} days of its last message and before the snapshot date. {len(complete)} conversations
have a complete {HORIZON.days}-day horizon; the rest are shown but not ranked as sleepers. Spearman correlation
between the two, complete horizons only: {rho:.2f}. Sleepers: {sum(e.sleeper for e in convs)}. The graph covers
recent weeks only.</div></header><main>
<h2 style="margin-top:20px">Sleepers: the evidence behind each</h2>{''.join(evidence(e) for e in convs if e.sleeper) or '<p>None.</p>'}
<h2 style="margin-top:20px">In hindsight</h2>{''.join(card(e) for e in hindsight) or '<p>No conversation has later evidence yet.</p>'}
<h2 style="margin-top:28px">Loud at the time</h2>{''.join(card(e) for e in loud)}
<h2 style="margin-top:28px">Expression births, whole history</h2><table class="cands"><tr><th>first observed</th>
<th>expression</th><th>by</th><th>uses since</th><th>people</th><th>status</th></tr>{birth_rows}</table>
<h2 style="margin-top:28px">Changed since the previous snapshot</h2><div class="ev">{changed}</div></main>
<script>{REVIEW_JS}</script></body></html>"""
