"""Culture Atlas, first version: how the community talks to itself, over its whole history, from observations only.

- The interaction network per month: explicit replies and mentions between members (directed, weighted), with its
  density and reciprocity, the strongest ties, and ties that formed or faded since the month before.
- Observable behaviour per member, with sample sizes: how often they start a session (the first message after a
  channel has been silent for two hours), how often they reply, how many people they reply to, when they are
  active, how much they bridge otherwise separate people (betweenness), reactions given and received, and the
  words that are distinctly theirs (weighted log-odds against everyone else, with the server as the prior).

These describe behaviour that was observed, never character: no personality types, no psychological inference.
Numbers carry their sample sizes, and small samples are marked. Topic clustering (where earlier demonstrations
over-merged) needs embeddings and is not in this version. Nothing here prints text.
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta

from panoptibot.observer import facts as F
from panoptibot.observer import lore as L

SESSION_GAP = timedelta(hours=2)
SMALL = 200              # messages: below this, a member's numbers are marked as a small sample
DISTINCT_MIN = 8         # uses of a word by a member before it can be called theirs


def month(at, tz) -> str:
    return at.astimezone(tz).strftime("%Y-%m")


def network(h: F.History) -> dict[str, Counter]:
    """month -> Counter((from, to) -> weight): replies count 1, mentions 0.5."""
    out: dict[str, Counter] = defaultdict(Counter)
    for m in h.msgs:
        k = month(m.at, h.tz)
        p = h.by_id.get(m.reply_to) if m.reply_to else None
        if p and p.author != m.author:
            out[k][(m.author, p.author)] += 1.0
        for u in m.mentions:
            if u != m.author and u in h.names:
                out[k][(m.author, u)] += 0.5
    return out


def graph_stats(edges: Counter, people: set[int]) -> dict:
    pairs = {frozenset(e) for e in edges}
    n = max(len(people), 1)
    recip = sum(1 for (a, b) in edges if (b, a) in edges) / max(len(edges), 1)
    return {"people": len(people), "ties": len(pairs), "density": round(2 * len(pairs) / max(n * (n - 1), 1), 3),
            "reciprocity": round(recip, 3), "weight": round(sum(edges.values()), 1)}


def betweenness(edges: Counter, people: list[int]) -> dict[int, float]:
    import igraph as ig
    index = {p: k for k, p in enumerate(people)}
    und: Counter = Counter()
    for (a, b), w in edges.items():
        if a in index and b in index:
            und[frozenset((a, b))] += w
    g = ig.Graph(n=len(people), edges=[tuple(index[x] for x in e) for e in und])
    if not und:
        return {p: 0.0 for p in people}
    g.es["distance"] = [1.0 / und[e] for e in und]          # strong ties are short
    b = g.betweenness(weights="distance")
    norm = max(b) or 1.0
    return {p: round(b[index[p]] / norm, 3) for p in people}


@dataclass
class Person:
    id: int
    name: str
    messages: int
    sessions_started: int
    start_rate: float          # sessions started per 100 messages
    reply_share: float         # share of messages that are explicit replies
    reach: int                 # distinct people replied to
    median_hour: int
    night_share: float
    bridge: float              # normalised betweenness, recent three months
    reactions_given: int
    reactions_received: int
    distinct_words: list[tuple[str, float, int]]
    small_sample: bool


def people(h: F.History, counts_by_author: dict[int, Counter], since=None) -> list[Person]:
    msgs = [m for m in h.msgs if since is None or m.at >= since]
    last_in_channel: dict[int, object] = {}
    started: Counter = Counter()
    n: Counter = Counter()
    replies: Counter = Counter()
    reach: dict[int, set] = defaultdict(set)
    hours: dict[int, list] = defaultdict(list)
    for m in msgs:
        prev = last_in_channel.get(m.channel)
        if prev is None or m.at - prev >= SESSION_GAP:
            started[m.author] += 1
        last_in_channel[m.channel] = m.at
        n[m.author] += 1
        p = h.by_id.get(m.reply_to) if m.reply_to else None
        if p and p.author != m.author:
            replies[m.author] += 1
            reach[m.author].add(p.author)
        hours[m.author].append(m.at.astimezone(h.tz).hour)
    given: Counter = Counter()
    received: Counter = Counter()
    ids = {m.id: m for m in msgs}
    for mid, rs in h.reactions.items():
        if mid in ids:
            for u, _ in rs:
                given[u] += 1
                if u != ids[mid].author:
                    received[ids[mid].author] += 1
    recent = [m for m in msgs if m.at >= msgs[-1].at - timedelta(days=91)] if msgs else []
    edges: Counter = Counter()
    for m in recent:
        p = h.by_id.get(m.reply_to) if m.reply_to else None
        if p and p.author != m.author:
            edges[(m.author, p.author)] += 1
    active = sorted(n)
    bridge = betweenness(edges, active) if active else {}
    words = distinct(counts_by_author)
    out = []
    for a in active:
        hs = hours[a]
        out.append(Person(a, h.names.get(a, "?"), n[a], started[a], round(100 * started[a] / n[a], 1),
                          round(replies[a] / n[a], 3), len(reach[a]), int(statistics.median(hs)),
                          round(sum(1 for x in hs if x < 6) / len(hs), 3), bridge.get(a, 0.0), given[a], received[a],
                          words.get(a, []), n[a] < SMALL))
    return sorted(out, key=lambda p: -p.messages)


def distinct(by_author: dict[int, Counter], k: int = 8) -> dict[int, list[tuple[str, float, int]]]:
    """Words distinctly each member's: weighted log-odds (Monroe et al. 2008) of the member against everyone else,
    with the whole server as the informative prior. Here every word has background uses, so the z-score is well
    behaved (unlike new coinages in lore.py)."""
    total = Counter()
    for c in by_author.values():
        total.update(c)
    n_all = sum(total.values())
    alpha0 = 1000.0
    out = {}
    for a, c in by_author.items():
        n_i = sum(c.values())
        n_j = n_all - n_i
        if n_i < 500 or n_j <= 0:
            continue
        scored = []
        for w, y_i in c.items():
            if y_i < DISTINCT_MIN or " " in w:
                continue
            y_j = total[w] - y_i
            alpha_w = alpha0 * total[w] / n_all
            scored.append((w, L.log_odds(y_i, n_i, y_j, n_j, alpha_w, alpha0), y_i))
        scored.sort(key=lambda x: -x[1])
        out[a] = [(w, round(z, 1), y) for w, z, y in scored[:k] if z > 3]
    return out


def by_author_terms(h: F.History) -> dict[int, Counter]:
    names = frozenset(p.lower() for n in h.names.values() for p in n.split() if len(p) >= 3)
    out: dict[int, Counter] = defaultdict(Counter)
    for m in h.msgs:
        out[m.author].update(t for t in L.terms(m.text, names) if " " not in t)
    return out


def report(h: F.History) -> tuple[str, dict]:
    import html

    from panoptibot.observer.render import CSS
    E = html.escape
    net = network(h)
    months = sorted(net)
    active_by_month: dict[str, set] = defaultdict(set)
    for m in h.msgs:
        active_by_month[month(m.at, h.tz)].add(m.author)
    rows, prev = [], Counter()
    for k in months:
        s = graph_stats(net[k], active_by_month[k])
        cur_pairs = Counter()
        for (a, b), w in net[k].items():
            cur_pairs[frozenset((a, b))] += w
        prev_pairs = Counter()
        for (a, b), w in prev.items():
            prev_pairs[frozenset((a, b))] += w
        formed = [p for p, w in cur_pairs.items() if w >= 10 and prev_pairs.get(p, 0) < 2]
        faded = [p for p, w in prev_pairs.items() if w >= 10 and cur_pairs.get(p, 0) < 2]
        top = ", ".join(" & ".join(E(h.names.get(x, "?")) for x in sorted(p)) + f" ({w:.0f})"
                        for p, w in cur_pairs.most_common(3))
        rows.append(f"<tr><td>{k}</td><td>{s['people']}</td><td>{s['ties']}</td><td>{s['density']}</td>"
                    f"<td>{s['reciprocity']}</td><td>{top}</td><td>{len(formed)}</td><td>{len(faded)}</td></tr>")
        prev = net[k]
    ppl = people(h, by_author_terms(h))
    prow = "".join(
        f"<tr{' class=dropped' if p.small_sample else ''}><td>{E(p.name)}</td><td>{p.messages}</td>"
        f"<td>{p.start_rate}</td><td>{100 * p.reply_share:.0f}%</td><td>{p.reach}</td><td>{p.median_hour:02d}:00</td>"
        f"<td>{100 * p.night_share:.0f}%</td><td>{p.bridge:.2f}</td><td>{p.reactions_given}</td>"
        f"<td>{p.reactions_received}</td><td>{E(', '.join(w for w, _, _ in p.distinct_words))}</td></tr>" for p in ppl)
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Culture Atlas (private)</title>
<style>{CSS}</style></head><body><header><div class="kicker">Panoptibot · Culture Atlas · private report</div>
<h1>How the server talks to itself</h1><div class="meta">Observed behaviour only, over the whole history. Ties are
explicit replies (1) and mentions (0.5) between members, per month. A session starts with the first message after a
channel has been silent for two hours. Bridge is betweenness over the last three months of replies (1 = the member
most often on the shortest path between two others). Distinct words: weighted log-odds of the member against
everyone else, z above 3, used at least {DISTINCT_MIN} times. Greyed rows: fewer than {SMALL} messages, a small
sample. None of this is a judgement of character.</div></header><main>
<h2 style="margin-top:20px">The network, month by month</h2><table class="cands"><tr><th>month</th><th>people</th>
<th>ties</th><th>density</th><th>reciprocity</th><th>strongest ties (weight)</th><th>formed</th><th>faded</th></tr>
{''.join(rows)}</table>
<h2 style="margin-top:28px">Members, as observed</h2><table class="cands"><tr><th>member</th><th>messages</th>
<th>sessions started per 100</th><th>replies</th><th>reach</th><th>median hour</th><th>night</th><th>bridge</th>
<th>reactions given</th><th>received</th><th>distinct words</th></tr>{prow}</table></main></body></html>"""
    return page, {"months": len(months), "members": len(ppl), "small_samples": sum(p.small_sample for p in ppl),
                  "with_distinct_words": sum(bool(p.distinct_words) for p in ppl)}
