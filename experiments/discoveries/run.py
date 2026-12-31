"""Run every discovery family (panoptibot/observer/findings.py) over the whole archive; write the findings and a
private browser page. Prints counts and timings only.

  ANALYSIS_ENV_FILE=.env.analysis OBSERVER_DIR=<private dir> python experiments/discoveries/run.py

Writes OBSERVER_DIR/discoveries.json (every finding, with its evidence ids and values) and
OBSERVER_DIR/discoveries.html (per family: what it measures, its yield over time, and the strongest and some
random findings with their original messages, a timeline and the statistics), both mode 0600. The bundle picks the
page up under Reports.
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import random
import sys
import time
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.observer import facts as F              # noqa: E402
from panoptibot.observer import findings as FD          # noqa: E402
from panoptibot.observer import lore as L               # noqa: E402
from panoptibot.observer import review as RV            # noqa: E402

SEED = 20261230
TOP, RANDOM = 8, 4
E = lambda s: html.escape(str(s))                      # noqa: E731
ABOUT = {
    "callback": "A reply to, or a link to, a message at least a month (links: a week) older.",
    "resurfaced": "A rare phrase back after three months or more without a use, its rarest word near-absent too; "
                  "whether someone present at the first use brought it back.",
    "habit": "An expression a member uses in reply to one kind of situation far more than in their other replies "
             "and more than anyone else replying to the same situation.",
    "ritual": "An expression tied to a weekday, or to the same fortnight in two years, used by several people.",
    "record": "A new all-time record when it happened: echo chain, jinx, two-person rally.",
    "attempt": "Repeated calls to do something together, with how many others posted in the next twenty minutes.",
    "repost": "The same link posted again a month or more later.",
    "reaction": "An emoji one member gives one person far more than their reaction habits would predict.",
    "drift": "An expression whose surrounding words changed between the early and late halves of its uses.",
    "prediction": "A claim of having called it, linked to the same person's earlier forecast.",
    "spread": "An expression adopted by people who had seen it at a higher rate than by people who had not.",
    "shift": "A member's month against their own earlier months: typical hour, home channel, people replied to. "
             "Never a drop in activity. Private: not offered to the Observer.",
}


def _write(path: Path, data: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)


def msg_html(h: F.History, mid: int) -> str:
    m = h.by_id.get(mid)
    if m is None:
        return "<div class='m gone'>(no longer visible)</div>"
    return (f"<div class='m'><span class='meta'>{m.at.astimezone(h.tz):%Y-%m-%d %H:%M} · {E(h.channel_name(m.channel))}"
            f"</span> <b>{E(h.names.get(m.author, 'someone'))}</b>: {E(m.text[:400] or '[attachment]')}</div>")


def weekly_uses(h: F.History, terms: set[str]) -> dict[str, Counter]:
    out: dict[str, Counter] = defaultdict(Counter)
    for m in h.msgs:
        for t in set(L.terms(m.text)) & terms:
            out[t][(m.at.astimezone(h.tz) - timedelta(days=m.at.astimezone(h.tz).weekday())).date()] += 1
    return out


def timeline(k: Counter | None, weeks: list) -> str:
    if not k:
        return ""
    vals = [k.get(w, 0) for w in weeks]
    top = max(vals) or 1
    bars = "".join(f"<rect x='{i * 3}' y='{30 - 30 * v / top:.1f}' width='2' height='{30 * v / top:.1f}'/>"
                   for i, v in enumerate(vals))
    return (f"<svg class='tl' viewBox='0 0 {3 * len(vals)} 30' preserveAspectRatio='none'>{bars}</svg>"
            f"<div class='meta'>uses per week, {weeks[0]} to {weeks[-1]} (max {top})</div>")


def page(h: F.History, found: list[FD.Finding], timings: dict, weeks: list) -> str:
    rng = random.Random(SEED)
    by = defaultdict(list)
    for f in found:
        by[f.family].append(f)
    secs, picks = [], {}
    for fam in FD.FAMILIES:
        fs = sorted(by.get(fam, []), key=lambda f: -f.strength)
        rest = fs[TOP:]
        picks[fam] = (fs, fs[:TOP] + (rng.sample(rest, min(RANDOM, len(rest))) if rest else []))
    term_of = lambda f: f.values.get("expression") or f.values.get("phrase")  # noqa: E731
    uses = weekly_uses(h, {term_of(f) for _, sh in picks.values() for f in sh if term_of(f)})
    for fam in FD.FAMILIES:
        fs, shown = picks[fam]
        months = Counter(f.at.astimezone(h.tz).strftime("%Y-%m") for f in fs)
        items = []
        for k, f in enumerate(shown):
            term = f.values.get("expression") or f.values.get("phrase")
            vals = "".join(f"<tr><td>{E(a)}</td><td>{E(b)}</td></tr>" for a, b in f.values.items())
            comp = "".join(f"<tr><td>{E(a)}</td><td>{E(b)}</td></tr>" for a, b in f.comparison.items())
            items.append(f"""<details{' open' if k < 2 else ''}><summary>{'random pick · ' if k >= TOP else ''}{E(f.key.split(':', 1)[0])}
 · strength {f.strength:.2f} · {f.at.astimezone(h.tz):%Y-%m-%d} · {E(', '.join(h.names.get(p, '?') for p in f.people[:4]))}</summary>
<table>{vals}</table><table class='meta'>{comp}</table>{timeline(uses.get(term) if term else None, weeks)}
{''.join(msg_html(h, i) for i in f.messages[:8])}
<div class='meta'>{E(f.method)}{' Caveats: ' + E('; '.join(f.caveats)) if f.caveats else ''}</div>
<fieldset class='review' data-kind='discovery' data-item='{E(f.key)}'><label><input type='radio' name='d{fam}{k}' value='interesting'> interesting</label>
<label><input type='radio' name='d{fam}{k}' value='obvious'> obvious</label><label><input type='radio' name='d{fam}{k}' value='wrong'> wrong</label>
<label><input type='radio' name='d{fam}{k}' value='not to publish'> not to publish</label><textarea placeholder='note'></textarea></fieldset></details>""")
        spark = " ".join(f"{m}: {n}" for m, n in sorted(months.items()))
        secs.append(f"""<section id='f-{fam}'><h2>{E(fam)} <span class='meta'>{len(fs)} findings · {timings.get(fam, '?')} s</span></h2>
<p>{E(ABOUT[fam])}</p><p class='meta'>By month: {E(spark) or 'none'}</p>{''.join(items) or '<p>No findings.</p>'}</section>""")
    nav = " · ".join(f"<a href='#f-{f}'>{f} ({len(by.get(f, []))})</a>" for f in FD.FAMILIES)
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Discoveries (private)</title>
<style>body{{font:15px/1.45 system-ui,sans-serif;max-width:1000px;margin:24px auto;padding:0 16px;color:#222}}
.meta{{color:#666;font-size:13px}} table{{border-collapse:collapse;margin:6px 0}} td{{border-bottom:1px solid #eee;padding:2px 8px;vertical-align:top}}
.m{{margin:4px 0;padding:4px 8px;background:#f6f6f2;border-left:3px solid #bbb}} details{{margin:8px 0;padding:6px 10px;border:1px solid #ddd;border-radius:6px}}
summary{{cursor:pointer}} .tl{{width:100%;height:34px;fill:#557}} fieldset{{border:0;padding:4px 0}} textarea{{width:100%;height:2.2em}}</style></head><body>
<h1>Discoveries <span class='meta'>private, every family over the whole archive</span></h1>
<p class='meta'>Computed from the filtered views; every message shown here is from the archive and is private. Per family:
the strongest findings, then {RANDOM} random ones for a sense of the typical. Marks here are for the review notes; they
are not labels until imported. Model judgements are not involved in any family.</p><p>{nav}</p>{''.join(secs)}</body></html>"""


async def main() -> None:
    tz = ZoneInfo(os.environ.get("SERVER_TZ", "UTC"))
    root = Path(os.environ["OBSERVER_DIR"])
    t0 = time.monotonic()
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        h = await F.load(conn, tz)
    week_start = lambda at: (at.astimezone(tz) - timedelta(days=at.astimezone(tz).weekday())).date()  # noqa: E731
    names = frozenset(p.lower() for n in h.names.values() for p in n.split() if len(p) >= 3)
    counts = L.count(((m.id, m.author, m.at, m.text) for m in h.msgs), week_start, names)
    periods = {p: k for k, p in enumerate(counts.periods)}
    load_s = round(time.monotonic() - t0, 1)
    only = tuple(sys.argv[1].split(",")) if len(sys.argv) > 1 else FD.FAMILIES
    timings: dict = {}
    found = FD.discover(h, names, counts, lambda at: periods[week_start(at)], only, timings)
    root.mkdir(parents=True, exist_ok=True)
    _write(root / "discoveries.json", json.dumps({"timings": timings, "load_seconds": load_s, "messages": len(h.msgs),
                                                   "findings": [f.as_dict() for f in found]}, ensure_ascii=False))
    _write(root / "discoveries.html", page(h, found, timings, counts.periods))
    pruned = RV.prune(root, "discoveries", {f.key for f in found})   # marks on findings that no longer exist
    fam = Counter(f.family for f in found)
    people = {k: len({p for f in found if f.family == k for p in f.people}) for k in fam}
    print(json.dumps({"messages": len(h.msgs), "load_seconds": load_s, "seconds": timings, "marks_pruned": pruned,
                      "findings": dict(fam), "distinct_people": people}))


if __name__ == "__main__":
    asyncio.run(main())
