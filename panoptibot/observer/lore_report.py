"""Lore Evolution, first private report: the server's own expressions over its whole history.

For each term that is distinctly the server's (specificity), used by several people, the report shows its weekly
history, its first observed use in context, how it spread (who adopted it when, and whom they had plausibly just
seen use it), its peak, silences and revivals, and its status now. No model is involved; everything is counts over
the filtered views, so it is cheap to recompute and reproducible. Meaning change is not measured yet.
"""
from __future__ import annotations

import html
from collections import Counter, defaultdict
from datetime import timedelta
from zoneinfo import ZoneInfo

from panoptibot.observer import facts as F
from panoptibot.observer import lore as L
from panoptibot.observer.render import CSS

E = html.escape
MIN_PEOPLE, MIN_TOTAL, MIN_SPECIFICITY, SHOWN = 3, 10, 2.0, 80


def spark(series: list[int], width: int = 360, height: int = 38, mark: set[int] = frozenset()) -> str:
    top = max(series) or 1
    w = width / len(series)
    bars = "".join(
        f'<rect x="{k * w:.1f}" y="{height - v / top * height:.1f}" width="{max(w - 1, 1):.1f}" '
        f'height="{v / top * height:.1f}" fill="{"#3a6ea5" if k in mark else "#9db3cc"}"/>'
        for k, v in enumerate(series) if v)
    return (f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img">'
            f'<rect width="{width}" height="{height}" fill="#f2f1ec"/>{bars}</svg>')


def build(h: F.History) -> tuple[str, dict]:
    tz: ZoneInfo = h.tz
    week_start = lambda at: (at.astimezone(tz) - timedelta(days=at.astimezone(tz).weekday())).date()
    names = frozenset(p.lower() for n in h.names.values() for p in n.split() if len(p) >= 3)
    counts = L.count(((m.id, m.author, m.at, m.text) for m in h.msgs), week_start, names)
    lives = [l for t in counts.by_term if (l := L.life(counts, t)) and l.people >= MIN_PEOPLE
             and l.total >= MIN_TOTAL and l.specificity >= MIN_SPECIFICITY]
    lives.sort(key=lambda l: -L.score(l))
    shown = lives[:SHOWN]
    wanted = {l.term for l in shown}
    uses: dict[str, list] = defaultdict(list)
    for m in h.msgs:
        for t in set(L.terms(m.text, names)) & wanted:
            uses[t].append((m.id, m.author, m.channel, m.at))
    exporters: Counter = Counter()
    rows = []
    for l in shown:
        chain = L.borrowing(uses, l.term)
        for _, src, _, _ in chain:
            if src is not None:
                exporters[src] += 1
        first = uses[l.term][0]
        origin = h.by_id[first[0]]
        k = h.pos[origin.id]
        ctx = [x for x in h.msgs[max(0, k - 30):k + 10] if x.channel == origin.channel]
        j = next(i for i, x in enumerate(ctx) if x.id == origin.id)
        ctx = ctx[max(0, j - 3):j + 3]
        context = "".join(
            f"<div class='line{' q' if x.id == origin.id else ''}'><strong>{E(h.names.get(x.author, '?'))}</strong> "
            f"<span class='meta'>{x.at.astimezone(tz):%Y-%m-%d %H:%M} · {x.id}</span><br>{E(x.text[:300])}</div>"
            for x in ctx)
        adopters = "".join(
            f"<tr><td>{h.by_id[m].at.astimezone(tz):%Y-%m-%d}</td><td>{E(h.names.get(a, '?'))}</td>"
            f"<td>{E(h.names.get(s, '?')) + ' (exposure, same channel, 14 days)' if s else 'no visible source'}</td></tr>"
            for a, s, m, _ in chain[:12])
        series = L.series(counts, l.term)
        rows.append(f"""<div class="row"><div><h2>{E(l.term)} <span class="badge">{l.status}</span></h2>
{spark(series, mark={l.peak_period})}
<div class="meta">first observed {counts.periods[l.first_period]:%d %b %Y} · peak week of
{counts.periods[l.peak_period]:%d %b %Y} ({l.peak_uses} uses) · {l.total} uses by {l.people} people in
{l.active_weeks} weeks · longest silence {l.longest_silence} weeks · revivals {l.revivals} · specificity
{l.specificity:.1f}</div>
<details><summary>first observed use, in context</summary>{context}</details></div>
<div class="ev"><table><tr><td>adopted</td><td>by</td><td>likely seen from</td></tr>{adopters}</table>
{'<div class="meta">and ' + str(len(chain) - 12) + ' more</div>' if len(chain) > 12 else ''}</div></div>""")
    births = Counter(counts.periods[l.first_period].strftime("%Y-%m") for l in lives)
    status = Counter(l.status for l in lives)
    months = sorted(births)
    births_html = "".join(f"<tr><td>{m}</td><td>{births[m]}</td><td>{'&#9608;' * births[m]}</td></tr>" for m in months)
    exp_html = "".join(f"<tr><td>{E(h.names.get(a, '?'))}</td><td>{n}</td></tr>" for a, n in exporters.most_common(10))
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Lore Evolution (private)</title>
<style>{CSS}</style></head><body><header><div class="kicker">Panoptibot · Lore Evolution · private report</div>
<h1>The server's own words, {counts.periods[0]:%b %Y} to {counts.periods[-1]:%b %Y}</h1>
<div class="meta">{len(lives)} expressions are distinctly this server's (specificity at least {MIN_SPECIFICITY}),
used at least {MIN_TOTAL} times by at least {MIN_PEOPLE} people; the {len(shown)} with the most cultural weight
(uses, people, lifespan, specificity) are shown. Status now: {', '.join(f'{n} {s}' for s, n in status.most_common())}.
"First observed" is the earliest visible use, not necessarily the origin. "Likely seen from" is exposure in the same
channel within 14 days, not proof.</div></header><main>{''.join(rows)}
<div class="row"><div><h2>New expressions per month</h2><p class="meta">By the month each was first observed (only
expressions that later met the thresholds).</p><table class="cands">{births_html}</table></div>
<div class="ev"><h2>Whose words travel</h2><p class="meta">How often someone was the likely source of another
member's first use, over the {len(shown)} expressions shown. Exposure, not authorship.</p>
<table class="cands">{exp_html}</table></div></div></main></body></html>"""
    return page, {"terms_qualifying": len(lives), "terms_shown": len(shown), **{f"status_{s}": n for s, n in status.items()},
                  "months": len(months)}
