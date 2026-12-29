"""A blind comparison page of Weekly Observer versions written from the same material: the frozen original drafts
and every variant store marked for comparison (variant.json with "compare": true). Per week the versions appear in
a shuffled order under letters, with the charts once and the shared material below; which letter is which is
folded away at the end of each week. Marks go to OBSERVER_DIR/review_notes/style.json through `notes`.

Built from the stored issues after the privacy refresh, so a withdrawn paragraph is gone here too. It contains
message text: a private page. Nothing here prints text.
"""
from __future__ import annotations

import base64
import hashlib
import json
import random
from html import escape as E
from pathlib import Path

from panoptibot.observer import cards as CD
from panoptibot.observer import render as RD

ORIGINAL = "2026-12-27-first-drafts"


def stores(root: Path, group: bool | str = True) -> list[tuple[str, Path, str]]:
    """(name, store, description): the original drafts, then the variants marked for this comparison (variant.json
    "compare": true for the style page, "formats" for the formats page)."""
    out = []
    base = root / "baselines" / ORIGINAL
    if base.is_dir():
        out.append(("original", base, "The first drafts as built (frozen baseline)."))
    for v in sorted((root / "variants").iterdir()) if (root / "variants").is_dir() else []:
        meta = v / "variant.json"
        if meta.exists() and json.loads(meta.read_text()).get("compare") == group:
            out.append((v.name, v, json.loads(meta.read_text()).get("description", "")))
    return out


def compared(root: Path) -> set[str]:
    """Names of the variant stores shown on the comparison pages, or only used by them (the bundle leaves out their
    separate pages)."""
    return {v.name for v in (root / "variants").iterdir() if (v / "variant.json").exists()
            and "compare" in json.loads((v / "variant.json").read_text())} if (root / "variants").is_dir() else set()


def fingerprint(issue: dict) -> str:
    """The input a version was written from: candidate keys with their evidence and line ids. Versions claimed to
    share an input must share this (the privacy refresh prunes every store alike, so it stays equal)."""
    return hashlib.sha256(json.dumps(sorted((c["key"], c.get("messages", []), [l["id"] for l in c.get("lines", [])])
                                            for c in issue["candidates"])).encode()).hexdigest()[:16]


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
        key = "".join(f"<tr><td>{letters[k]}</td><td>{E(n)}</td><td>{E(d)}</td><td>"
                      f"{'same input' if fingerprint(i) == fingerprint(original) else 'DIFFERENT INPUT (rebuilt)'}"
                      f"</td></tr>" for k, (n, _, d, i) in enumerate(have))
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


def _layout(letter: str, issue: dict, png: dict[str, bytes], key: str) -> str:
    cards = issue.get("cards")
    if cards is None:                                # the original drafts: sections as cards of text
        cards = [{"type": "section", "title": s.get("heading", ""), "text": s["body"], "generated": True, "lines": [],
                  "chart": "", "ok": s.get("ok"), "items": [s["item"]]} for s in issue["text"]["sections"]
                 if s.get("body") and not s.get("dropped")]
    shown = CD.visible(cards)
    hidden = len(cards) - len(shown)
    body = "".join(CD.card_html(c, png) for c in shown)
    head = issue["text"].get("headline", "")
    marks = (f'<fieldset class="review" data-kind="formats" data-item="{E(key)}">'
             f'{RD._radios(key + "-p", "preference", ["best", "fine", "weak"])}· would read it '
             f'<select data-f="would_read">{RD._opts(["yes", "maybe", "no"])}</select> · length '
             f'<select data-f="length">{RD._opts(["too long", "right", "too short"])}</select><br>'
             f'{RD._check("retells", "retells the conversation")}{RD._check("narrator_too_present", "narrator too present")}'
             f'{RD._check("weak_items", "weak items included")}{RD._check("missed_best_bit", "missed the best bit")}'
             f'{RD._check("misread", "gets something wrong")}{RD._check("format_suits", "formats suit the items")}'
             f'<textarea data-f="note" placeholder="note"></textarea></fieldset>')
    return (f"<div class='row' style='display:block'><div class='kicker'>version {letter} · {len(shown)} cards · "
            f"{CD.generated_words(cards)} generated words · {CD.words(cards)} words in all"
            f"{f' · {hidden} not shown (failed checks or withdrawn)' if hidden else ''}</div>"
            f"{f'<h3>{E(head)}</h3>' if head else ''}{body}"
            f"<details><summary>as Discord messages</summary>{CD.discord_preview_html(head, cards)}</details>{marks}</div>")


def formats_html(root: Path) -> str:
    """The formats comparison: the original drafts and the card-based approaches, blind per week."""
    vs = stores(root, "formats")
    if len(vs) < 2:
        return ""
    weeks = sorted(p.name for p in vs[0][1].iterdir() if (p / "issue.json").exists())
    blocks = []
    for week in weeks:
        have = [(n, s, d, json.loads((s / week / "issue.json").read_text())) for n, s, d in vs
                if (s / week / "issue.json").exists()]
        random.Random("formats" + week).shuffle(have)
        letters = "ABCDEFGHIJKLMNOP"
        base = vs[0][1] / week
        png = {p.name: p.read_bytes() for p in base.glob("*.png")}
        original = json.loads((base / "issue.json").read_text())
        key = "".join(f"<tr><td>{letters[k]}</td><td>{E(n)}</td><td>{E(d)}</td><td>"
                      f"{'same input' if fingerprint(i) == fingerprint(original) else 'DIFFERENT INPUT'}</td></tr>"
                      for k, (n, _, d, i) in enumerate(have))
        blocks.append(f"""<h2 style="margin-top:36px">{week} <span class="meta">{E(original['range'])}</span></h2>
{''.join(_layout(letters[k], i, png, f"{week}:{n}") for k, (n, _, _, i) in enumerate(have))}
<details><summary>which version is which</summary><table>{key}</table></details>""")
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Observer formats comparison (private)</title>
<style>{RD.CSS}{CD.CSS}</style></head><body data-page="formats">{RD.savebar("formats")}<header>
<div class="kicker">Panoptibot · Weekly Observer · formats comparison · private</div><h1>Same weeks, different publications</h1>
<p class="meta">Each version is a different way of making the issue from the same frozen input (the first drafts'
candidates): what goes in, how each piece is shown, and how much is written. The small grey label over each card
(its type, and whether its text was generated) is for review only. Letters are shuffled per week; which is which is
folded away under each week. Marks are optional. Weeks in order: {', '.join(weeks)}.</p>
</header><main>{''.join(blocks)}</main><script>{RD.REVIEW_JS}</script></body></html>"""


def models_html(root: Path) -> str:
    """The model comparison: per frozen case, each model's discovery (blind, letters shuffled per case), then each
    model's stories for the writing weeks. Model judgements throughout, for an admin to mark."""
    vs = [(n, s, d) for n, s, d in stores(root, "models")[1:]]
    if not vs:
        return ""
    cases = json.loads((root / "model_compare" / "cases.json").read_text())
    letters = "ABCDEFGHIJ"
    blocks = []
    for week, key in cases["cases"]:
        have = [(n, json.loads((s / week / "issue.json").read_text())) for n, s, _ in vs if (s / week / "issue.json").exists()]
        have = [(n, i, next((c for c in i["candidates"] if c["key"] == key), None)) for n, i in have]
        have = [(n, i, c) for n, i, c in have if c is not None]
        if not have:
            continue
        random.Random(f"models{week}{key}").shuffle(have)
        rows = []
        for k, (n, i, c) in enumerate(have):
            d = c.get("discovery") or {}
            lines = "".join(f"<div class='exl'>{E(l['text'])}</div>" for l in c.get("lines", [])
                            if l["n"] in set(d.get("exchange") or []))
            verdict = (f"{'worth including' if d.get('worth_including') else 'not worth including'}"
                       f" · strength {d.get('strength')} · {E(str(d.get('format', '')))}"
                       f" · checker: {E(str(d.get('grounded_by_qwen', 'not checked')))}"
                       f"{' · fact checks failed' if d.get('checks') else ''}{' · call failed' if d.get('failed') else ''}")
            item = f"{week}:{key}:{n}"
            rows.append(f"<div class='card'><div class='kicker'>{letters[k]} · {verdict}</div>"
                        f"<p class='body'>{E(d.get('observation') or d.get('why_not') or '')}</p>"
                        f"{f'<div class=ex>{lines}</div>' if lines else ''}"
                        f"<fieldset class='review' data-kind='models' data-item='{E(item)}'>"
                        f"{RD._radios(item + '-p', 'preference', ['best', 'fine', 'weak'])}· right call "
                        f"<select data-f='right_call'>{RD._opts(['yes', 'no', 'unsure'])}</select>"
                        f"{RD._check('misread', 'gets something wrong')}"
                        f"<textarea data-f='note' placeholder='note'></textarea></fieldset></div>")
        key_tbl = "".join(f"<tr><td>{letters[k]}</td><td>{E(n)}</td></tr>" for k, (n, _, _) in enumerate(have))
        blocks.append(f"<h3 style='margin-top:28px'>{week} · {E(key)}</h3>"
                      f"<details><summary>the conversation every model read</summary>{RD._evidence(have[0][2], have[0][1])}</details>"
                      f"{''.join(rows)}<details><summary>which is which</summary><table>{key_tbl}</table></details>")
    for week in cases.get("writing", {}):
        have = [(n, json.loads((s / week / "issue.json").read_text())) for n, s, _ in vs if (s / week / "issue.json").exists()]
        random.Random(f"models-writing{week}").shuffle(have)
        png = {}
        parts = "".join(_layout(letters[k], i, png, f"{week}:writing:{n}") for k, (n, i) in enumerate(have))
        key_tbl = "".join(f"<tr><td>{letters[k]}</td><td>{E(n)}</td></tr>" for k, (n, _) in enumerate(have))
        blocks.append(f"<h3 style='margin-top:28px'>{week} · stories from the same observations</h3>{parts}"
                      f"<details><summary>which is which</summary><table>{key_tbl}</table></details>")
    costs = "".join(
        f"<tr><td>{E(n)}</td>" + "".join(f"<td>{E(str(c.get(k, '')))}</td>" for k in
                                       ("discoveries", "worth", "discovery_failed", "checks_failed", "stories",
                                        "story_problems", "calls", "completion_tokens", "llm_seconds", "wall_seconds"))
        + "</tr>" for n, s, _ in vs for c in [json.loads((s / "variant.json").read_text()).get("cost", {})])
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Observer model comparison (private)</title>
<style>{RD.CSS}{CD.CSS}</style></head><body data-page="models">{RD.savebar("models")}<header>
<div class="kicker">Panoptibot · Weekly Observer · model comparison · private</div><h1>Same cases, different models</h1>
<p class="meta">Every model read the same frozen conversations and wrote stories from the same observations.
Letters are shuffled per case. The checker verdict is Qwen4's, for every model. Marks are optional.</p>
<details><summary>cost and failures per model</summary><table><tr><td>model</td><td>discoveries</td><td>worth</td>
<td>failed calls</td><td>fact checks failed</td><td>stories</td><td>story problems</td><td>calls</td><td>completion tokens</td>
<td>model seconds</td><td>wall seconds</td></tr>{costs}</table></details>
</header><main>{''.join(blocks)}</main><script>{RD.REVIEW_JS}</script></body></html>"""
