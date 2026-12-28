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
from panoptibot.observer.render import CSS, REVIEW_JS, _radios, savebar

E = html.escape
MIN_PEOPLE, MIN_TOTAL, MIN_SPECIFICITY, SHOWN = 3, 10, 2.0, 80
KINDS = ["general_word", "internet_slang_or_meme", "name_of_media_product_person_or_place", "foreign_word",
         "unknown_to_me"]
KNOWN_SCHEMA = {"type": "object", "properties": {"kind": {"type": "string", "enum": KINDS}},
                "required": ["kind"]}
KNOWN_PROMPT = """Without any other context: is the expression below known to you from general use outside any one
group chat? Answer general_word (ordinary vocabulary in some language, including misspellings and elongations of
one), internet_slang_or_meme (slang, an abbreviation, a meme or a catchphrase known online), name_of_media_product_
person_or_place (a game, show, product, brand, public figure, place), foreign_word, or unknown_to_me (you do not
recognise it from anywhere).

Expression: {term}"""


async def classify(model, terms: list[str]) -> dict[str, str]:
    """The local model's reading of whether each expression is known outside the server. A model judgment from its
    training data, not an observation; only the expression itself is sent, never a message."""
    import asyncio

    async def one(t: str) -> tuple[str, str | None]:
        out = await model.json(KNOWN_PROMPT.format(term=t), KNOWN_SCHEMA, think=False, max_tokens=60)
        return t, out.get("kind") if isinstance(out, dict) and out.get("kind") in KINDS else None
    return {t: k for t, k in await asyncio.gather(*map(one, terms)) if k}


def qualifying(h: F.History) -> tuple[L.Counts, list[L.Life], frozenset[str]]:
    tz: ZoneInfo = h.tz
    week_start = lambda at: (at.astimezone(tz) - timedelta(days=at.astimezone(tz).weekday())).date()
    names = frozenset(p.lower() for n in h.names.values() for p in n.split() if len(p) >= 3)
    counts = L.count(((m.id, m.author, m.at, m.text) for m in h.msgs), week_start, names)
    lives = [l for t in counts.by_term if (l := L.life(counts, t)) and l.people >= MIN_PEOPLE
             and l.total >= MIN_TOTAL and l.specificity >= MIN_SPECIFICITY]
    lives.sort(key=lambda l: -L.score(l))
    return counts, lives, names


def spark(series: list[int], width: int = 360, height: int = 38, mark: set[int] = frozenset()) -> str:
    top = max(series) or 1
    w = width / len(series)
    bars = "".join(
        f'<rect x="{k * w:.1f}" y="{height - v / top * height:.1f}" width="{max(w - 1, 1):.1f}" '
        f'height="{v / top * height:.1f}" fill="{"#3a6ea5" if k in mark else "#9db3cc"}"/>'
        for k, v in enumerate(series) if v)
    return (f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img">'
            f'<rect width="{width}" height="{height}" fill="#f2f1ec"/>{bars}</svg>')


READINGS = ["the_servers_own", "common_vocabulary", "common_word_server_meaning"]


def review_first(lives: list, known: dict[str, str], origins: dict[str, dict], sizes=(10, 8, 6, 6)) -> list[tuple]:
    """About thirty expressions where the evidence disagrees or is most uncertain, highest weight first in each
    group: what one review is most likely to correct. Needs the local model's readings (lore --classify)."""
    def grew(l) -> bool:
        return origins[l.term]["label"].startswith("one or two")
    groups = [("known online, but it may mean something here",
               lambda l: known.get(l.term) in ("internet_slang_or_meme", "general_word") and grew(l)),
              ("unknown to the model, yet several people started at once",
               lambda l: known.get(l.term) == "unknown_to_me" and origins[l.term]["label"].startswith("arrived")),
              ("a name: a topic, or the server's own?",
               lambda l: known.get(l.term) == "name_of_media_product_person_or_place"),
              ("unknown to the model and grown here: the likeliest to be the server's own",
               lambda l: known.get(l.term) == "unknown_to_me" and grew(l))]
    picked: set[str] = set()
    out = []
    for (why, cond), k in zip(groups, sizes):
        for l in [l for l in lives if cond(l) and l.term not in picked][:k]:
            out.append((l, why))
            picked.add(l.term)
    return out


def build(h: F.History, known: dict[str, str] | None = None, prune=None) -> tuple[str, dict]:
    """`known`: the local model's cached reading per expression (classify), shown and counted when present.
    `prune(terms)`: called with every expression still in use, to drop review notes about the rest."""
    tz: ZoneInfo = h.tz
    known = known or {}
    counts, lives, names = qualifying(h)
    pruned = prune(set(counts.by_term)) if prune else 0
    shown = lives[:SHOWN]          # and the strongest the model does not recognise, the likeliest to be ours
    shown += [l for l in lives[SHOWN:] if known.get(l.term) == "unknown_to_me"][:SHOWN // 2]
    wanted = {l.term for l in lives}
    uses: dict[str, list] = defaultdict(list)
    for m in h.msgs:
        for t in set(L.terms(m.text, names)) & wanted:
            uses[t].append((m.id, m.author, m.channel, m.at))
    index = {p: k for k, p in enumerate(counts.periods)}
    period = lambda at: index[(at.astimezone(tz) - timedelta(days=at.astimezone(tz).weekday())).date()]
    active = L.activity(h.msgs, period)
    expo = {l.term: L.exposure(uses[l.term], active, period) for l in lives}
    origins = {l.term: L.origin(counts, l.term) for l in lives}
    pooled = [sum(e[i] for e in expo.values()) for i in range(4)]
    rate = lambda a, n: 100 * a / n if n else float("nan")
    ratio = rate(pooled[0], pooled[1]) / rate(pooled[2], pooled[3]) if pooled[2] else float("nan")
    exporters: Counter = Counter()
    expected: Counter = Counter()          # if the last earlier user were drawn by share of uses
    for l in shown:
        chain = L.borrowing(uses, l.term)
        share = Counter(a for _, a, _, _ in uses[l.term])
        sourced = sum(1 for _, s, _, _ in chain if s is not None)
        for a, n in share.items():
            expected[a] += sourced * n / len(uses[l.term])
        for _, src, _, _ in chain:
            if src is not None:
                exporters[src] += 1

    def row(l, n: int, why: str = "") -> str:
        chain = L.borrowing(uses, l.term)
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
            f"<td>{E(h.names.get(s, '?')) if s else 'none in the same channel within 14 days'}</td></tr>"
            for a, s, m, _ in chain[:12])
        ae, pe, au, pu = expo[l.term]
        o = origins[l.term]
        series = L.series(counts, l.term)
        marks = (f'<fieldset class="review" data-kind="lore" data-item="{E(l.term)}">'
                 f'{"<b>" + E(why) + "</b><br>" if why else ""}{_radios(f"l{n}", "reading", READINGS)}'
                 f'<textarea data-f="note" placeholder="what it means here, if anything"></textarea></fieldset>')
        return (f"""<div class="row" data-known="{E(known.get(l.term, 'not_asked'))}"><div><h2>{E(l.term)} <span class="badge">{l.status}</span></h2>
{spark(series, mark={l.peak_period})}
<div class="meta">first observed {counts.periods[l.first_period]:%d %b %Y} · peak week of
{counts.periods[l.peak_period]:%d %b %Y} ({l.peak_uses} uses) · {l.total} uses by {l.people} people in
{l.active_weeks} weeks · longest silence {l.longest_silence} weeks · revivals {l.revivals} · specificity
{l.specificity:.1f}</div>
<div class="meta">origin evidence: {E(o['label'])}{' (' + E(o['variant_of']) + ')' if o['variant_of'] else ''}
· local model's reading: {E(known.get(l.term, 'not asked').replace('_', ' '))}
· adoption while exposed {ae} of {pe} person-weeks ({rate(ae, pe):.1f} per 100), not exposed {au} of {pu}
({rate(au, pu):.1f} per 100)</div>
<details><summary>first observed use, in context</summary>{context}</details>{marks}</div>
<div class="ev"><table><tr><td>first used</td><td>by</td><td>last earlier user in that channel</td></tr>{adopters}</table>
{'<div class="meta">and ' + str(len(chain) - 12) + ' more</div>' if len(chain) > 12 else ''}</div></div>""")

    first_set = review_first(lives, known, origins)
    seen = {l.term for l, _ in first_set}
    first_rows = [row(l, k, why) for k, (l, why) in enumerate(first_set)]
    rows = [row(l, len(first_set) + k) for k, l in enumerate(x for x in shown if x.term not in seen)]
    births = Counter(counts.periods[l.first_period].strftime("%Y-%m") for l in lives)
    status = Counter(l.status for l in lives)
    months = sorted(births)
    births_html = "".join(f"<tr><td>{m}</td><td>{births[m]}</td><td>{'&#9608;' * births[m]}</td></tr>" for m in months)
    exp_html = "".join(f"<tr><td>{E(h.names.get(a, '?'))}</td><td>{n}</td><td>{expected[a]:.1f}</td></tr>"
                       for a, n in exporters.most_common(10))
    by_label = Counter(o["label"].split(" with ")[0] if o["label"].startswith("arrived") else o["label"]
                       for o in origins.values())
    by_known = Counter(known.get(l.term, "not asked") for l in lives)
    kinds_html = "".join(f"<tr><td>{E(k)}</td><td>{n}</td></tr>" for k, n in by_label.most_common()) + "".join(
        f"<tr><td>model: {E(k.replace('_', ' '))}</td><td>{n}</td></tr>" for k, n in by_known.most_common())
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Lore Evolution (private)</title>
<style>{CSS}</style></head><body data-page="lore">{savebar("lore")}<header><div class="kicker">Panoptibot · Lore Evolution · private report</div>
<h1>The server's own words, {counts.periods[0]:%b %Y} to {counts.periods[-1]:%b %Y}</h1>
<div class="meta">{len(lives)} expressions are used far more here than in general (specificity at least
{MIN_SPECIFICITY}), at least {MIN_TOTAL} times by at least {MIN_PEOPLE} people; shown are the {min(SHOWN, len(lives))}
with the most cultural weight (uses, people, lifespan, specificity) and then the strongest {len(shown) - min(SHOWN, len(lives))}
the local model does not recognise. Status now: {', '.join(f'{n} {s}' for s, n in status.most_common())}.
"First observed" is the earliest visible use, not necessarily the origin.</div>
<div class="meta">Ours or everyone's? Specificity compares the server's rate with wordfreq, whose data predates 2022,
so recent internet vocabulary, names of new games and shows, and elongated spellings can all look like the server's
own. Each expression therefore carries its origin evidence (a variant of a general word; several people within
{L.ARRIVAL_DAYS} days of its first use, which suggests it reached everyone from outside; or one or two first users
and later spread, which suggests it grew here) and, when asked, the local model's reading of whether it is known
outside the server. That reading is a model judgment, not an observation.</div>
<div class="meta">Order is not influence. The last earlier user in the same channel is shown for each first use,
but who used an expression first says little by itself. Across all {len(lives)} expressions, active members who had
seen one in a channel they posted in during the previous two weeks started using it at {rate(pooled[0], pooled[1]):.2f}
per 100 person-weeks; those who had not, at {rate(pooled[2], pooled[3]):.2f} ({ratio:.1f} times). That is consistent
with expressions spreading inside the server, but it is observational: members active where an expression
circulates are also more engaged there.</div>
</header><main><h2 style="margin-top:20px">Where the expressions come from</h2><table class="cands">{kinds_html}
</table><p class="meta">Show the {len(shown)} highest-weighted by the local model's reading:
<select onchange="for(const r of document.querySelectorAll('[data-known]'))r.style.display=!this.value||r.dataset.known===this.value?'':'none'">
<option value="">all</option>{''.join(f'<option value="{k}">{k.replace("_", " ")}</option>' for k in KINDS + ["not_asked"])}
</select></p>
<h2 style="margin-top:20px">Review these first ({len(first_rows)})</h2><p class="meta">Where the evidence disagrees or
is least certain. Mark only what you are sure of: the server's own, common vocabulary, or a common word with a
meaning of its own here. Unmarked means unknown, not agreed.</p>{''.join(first_rows) or '<p>Run lore --classify first.</p>'}
<h2 style="margin-top:28px">By cultural weight</h2>{''.join(rows)}
<div class="row"><div><h2>New expressions per month</h2><p class="meta">By the month each was first observed (only
expressions that later met the thresholds).</p><table class="cands">{births_html}</table></div>
<div class="ev"><h2>Whose uses came just before others' first uses</h2><p class="meta">How often someone was the
last earlier user in the same channel before another member's first use, over the {len(shown)} expressions shown,
against what their share of all uses of those expressions would give by chance. Activity explains much of the raw
count; neither column is authorship.</p>
<table class="cands"><tr><th>member</th><th>times</th><th>expected by share of uses</th></tr>{exp_html}</table></div>
</div></main><script>{REVIEW_JS}</script></body></html>"""
    return page, {"terms_qualifying": len(lives), "terms_shown": len(shown), **{f"status_{s}": n for s, n in status.items()},
                  "months": len(months), "review_first": len(first_rows), "notes_pruned": pruned, "exposure_pooled": pooled, "exposure_rate_ratio": round(ratio, 2),
                  **{f"origin_{k.replace(' ', '_')}": n for k, n in by_label.items()},
                  **{f"model_{k}": n for k, n in by_known.items()}}
