"""A blind comparison page of Weekly Observer versions written from the same material: the frozen original drafts
and every variant store marked for comparison (variant.json with "compare": true). Per week the versions appear in
a shuffled order under letters, with the charts once and the shared material below; which letter is which is
folded away at the end of each week. Marks go to OBSERVER_DIR/review_notes/style.json through `notes`.

Built from the stored issues after the privacy refresh, so a withdrawn paragraph is gone here too. It contains
message text: a private page. Nothing here prints text.
"""
from __future__ import annotations

import base64
import json
import random
from html import escape as E
from pathlib import Path

from panoptibot.observer import render as RD

ORIGINAL = "2026-12-27-first-drafts"


def stores(root: Path) -> list[tuple[str, Path, str]]:
    """(name, store, description): the original drafts, then the variants marked for comparison."""
    out = []
    base = root / "baselines" / ORIGINAL
    if base.is_dir():
        out.append(("original", base, "The first drafts as built (frozen baseline)."))
    for v in sorted((root / "variants").iterdir()) if (root / "variants").is_dir() else []:
        meta = v / "variant.json"
        if meta.exists() and json.loads(meta.read_text()).get("compare"):
            out.append((v.name, v, json.loads(meta.read_text()).get("description", "")))
    return out


def compared(root: Path) -> set[str]:
    """Names of the variant stores shown on this page (the bundle leaves out their separate pages)."""
    return {name for name, _, _ in stores(root)[1:]}


def _version(letter: str, issue: dict, key: str) -> str:
    t = issue["text"]
    parts = []
    for s in t["sections"]:
        if s.get("dropped") or not s.get("body"):
            continue
        bad = "" if s.get("ok") else ' <span class="badge bad">failed checks</span>'
        head = f"<h4>{E(s['heading'])}</h4>" if s.get("heading") else ""
        parts.append(f"{head}<p class='body'>{RD._md(s['body'])}{bad}</p>")
    if t.get("closing"):
        parts.append(f"<p class='body'><em>{E(t['closing'])}</em></p>")
    words = sum(len(s["body"].split()) for s in t["sections"] if s.get("body") and not s.get("dropped"))
    marks = (f'<fieldset class="review" data-kind="style" data-item="{E(key)}">'
             f'{RD._radios(key + "-p", "preference", ["best", "fine", "weak"])}· sounds like a person '
             f'<select data-f="person">{RD._opts(["yes", "partly", "no"])}</select> · length '
             f'<select data-f="length">{RD._opts(["too long", "right", "too short"])}</select><br>'
             f'{RD._check("explains_jokes", "explains jokes")}{RD._check("forced_punchlines", "forced punchlines")}'
             f'{RD._check("narrator_too_present", "narrator too present")}{RD._check("flat", "flat or dull")}'
             f'{RD._check("missed_best_bit", "missed the best bit")}{RD._check("misread", "gets something wrong")}'
             f'<textarea data-f="note" placeholder="note"></textarea></fieldset>')
    return (f"<div class='row' style='display:block'><div class='kicker'>version {letter} · {words} words</div>"
            f"<h3>{E(t.get('headline') or '(no headline)')}</h3>{''.join(parts)}{marks}</div>")


def html(root: Path) -> str:
    vs = stores(root)
    if not vs:
        return ""
    weeks = sorted(p.name for p in vs[0][1].iterdir() if (p / "issue.json").exists())
    blocks = []
    for week in weeks:
        have = [(n, s, d, json.loads((s / week / "issue.json").read_text())) for n, s, d in vs
                if (s / week / "issue.json").exists()]
        random.Random(week).shuffle(have)          # same order every build, not the order of the list
        letters = "ABCDEFGHIJKLMNOP"
        base = vs[0][1] / week
        charts = "".join(f'<img class="chart" alt="{n}" src="data:image/png;base64,'
                         f'{base64.b64encode((base / n).read_bytes()).decode()}">'
                         for n in ("days.png", "clock.png", "terms.png") if (base / n).exists())
        original = json.loads((base / "issue.json").read_text())
        material = "".join(f"<div class='row' style='display:block'>{RD._evidence(c, original)}</div>"
                           for c in original["candidates"] if c["selected"])
        key = "".join(f"<tr><td>{letters[k]}</td><td>{E(n)}</td><td>{E(d)}</td></tr>"
                      for k, (n, _, d, _) in enumerate(have))
        blocks.append(f"""<h2 style="margin-top:36px">{week} <span class="meta">{E(original['range'])}</span></h2>
<details><summary>charts every version is shown beside</summary>{charts}</details>
{''.join(_version(letters[k], i, f"{week}:{n}") for k, (n, _, _, i) in enumerate(have))}
<details><summary>the material every version was given ({sum(1 for c in original['candidates'] if c['selected'])} items)</summary>{material}</details>
<details><summary>which version is which</summary><table>{key}</table></details>""")
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Observer style comparison (private)</title>
<style>{RD.CSS}</style></head><body data-page="style">{RD.savebar("style")}<header>
<div class="kicker">Panoptibot · Weekly Observer · style comparison · private</div><h1>Same material, different writing</h1>
<p class="meta">Every version of a week was written from the same selected items. Letters are shuffled per week;
which is which is folded away under each week. Marks are optional and nothing unmarked counts. Weeks in order: {', '.join(weeks)}.</p>
</header><main>{''.join(blocks)}</main><script>{RD.REVIEW_JS}</script></body></html>"""
