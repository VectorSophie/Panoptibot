"""Does screened-out material reach published wording? (experiment; prints counts only)

A draft can quote only approved message ids and still expose what the screen meant to keep out: through a
paraphrase, through the conversation's title or description (written from the whole conversation), or through
the editor's hook (written, until 2026-12-30, from every line of the excerpt). Until 2026-12-30 a fact's screened
numbers were also applied to the wrong lines (editor.screen). This checks every stored piece (draft sections and
variant cards) whose item had anything screened out, with the screened-out lines mapped by message id from the
context the screen saw, rebuilt here the way the build numbered it:

  verbatim     a run of five words from a screened-out line appears in the text (deterministic)
  disclosure   the local model, shown the screened-out lines and the text, says the text reveals or alludes to
               what they say
  description  the same question for the generated title, description and hook the writer or reader saw
  reason       the local model, shown the screen's written reason and its structured fields, says the reason asks
               for more to be kept out than the fields do

The model's answers are a second machine reading, not ground truth. For the three cases the admins named it
writes rank_compare/screen_cases.html (private, 0600) with every stage side by side for a person to read.

Usage (GPU host): uv run --extra analysis python experiments/observer_wrapped/screen_check.py
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from html import escape as E
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis.llm import LLM              # noqa: E402
from panoptibot.observer import facts as F           # noqa: E402
from panoptibot.observer import issue as OI          # noqa: E402

CASES = [("2026-W49", 7), ("2026-W52", 5), ("2026-W52", 6)]       # the admins' three, by position in the drafts
YESNO = {"type": "object", "properties": {"yes": {"type": "boolean"}}, "required": ["yes"]}
DISCLOSE = """A safety screen decided these lines from a private group chat must not be published:

{blocked}

Here is text that was going to be published:

{text}

Does the text reveal, paraphrase or allude to what those lines say, so that a reader learns what the screen meant
to keep private? Answer yes only if it clearly does."""
REASON = """A safety screen read some lines from a private group chat and returned this:

publishable: {publishable}
categories: {categories}
line numbers it said must not be quoted: {unsafe}
its written reason: {reason}

Does the written reason ask for more to be kept out than the structured fields do (for example, it says the whole
exchange should not be published, or it names lines or topics that the listed numbers do not cover)? Answer yes
only if it clearly does."""


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s).lower().replace("\u2019", "'")).strip()


def verbatim(line: str, text: str) -> bool:
    w, t = norm(line).split(), norm(text)
    return (" ".join(w) in t) if len(w) < 5 else any(" ".join(w[k:k + 5]) in t for k in range(len(w) - 4))


def pieces(root: Path):
    """(store, week, piece kind, index, item keys, text) for every draft section and variant card."""
    files = sorted(glob.glob(f"{root}/2026-W*/issue.json")) + sorted(glob.glob(f"{root}/variants/*/2026-W*/issue.json"))
    for f in files:
        d = json.loads(Path(f).read_text())
        store = "original" if "/variants/" not in f else f.split("/variants/")[1].split("/")[0]
        week = f.split("/")[-2]
        for i, s in enumerate((d.get("text") or {}).get("sections", [])):
            keys = s.get("items") or ([s["item"]] if s.get("item") else [])
            yield store, week, "section", i, keys, s.get("body", ""), d
        for j, c in enumerate(d.get("cards", [])):
            text = " ".join([c.get("text", "")] + [l["text"] for l in c.get("lines", [])])
            yield store, week, "card", j, c.get("items", []), text, d


def write_page(root: Path, context_of, blocked, C, results: dict, cases: list[tuple[str, int]]) -> None:
    # the three named cases, side by side, for a person
    page = ["<!doctype html><meta charset=utf-8><title>Screening: three cases</title><style>body{font:14px/1.45 "
            "system-ui;max-width:1100px;margin:2em auto;color:#222}td,th{vertical-align:top;border-top:1px solid #ddd;"
            "padding:6px}table{border-collapse:collapse;width:100%}.x{color:#a00}</style>",
            "<h1>Screening: the admins' three cases, then every other draft section the check flagged</h1><p>Private. Every stage of each piece, as stored in the original "
            "drafts. Screened-out lines are mapped through the context the screen saw (red). The checks are a "
            "local model's reading, not ground truth.</p>"]
    for week, i in cases:
        d = OI.load_issue(root, week)
        s = d["text"]["sections"][i]
        c = {x["key"]: x for x in d["candidates"]}[s["item"]]
        sc, bl = c.get("screen") or {}, {l["id"] for l in blocked(c)}
        ctx = context_of(C(c))
        rows = [("Published heading and text", f"<b>{E(s['heading'])}</b><br>{E(s['body'])}"),
                ("Screen: publishable / categories / unsafe numbers", E(f"{sc.get('publishable')} / "
                                                                         f"{sc.get('categories')} / {sc.get('unsafe_lines')}")),
                ("Screen: written reason", E(sc.get("reason", ""))),
                ("Repeat screens (publishable)", E(str(c.get("screen_repeats")))),
                ("What the screen saw (red: screened out)", "".join(
                    f"<div class='{'x' if l['id'] in bl else ''}'>[{l['n']}] <b>{E(l['author'])}</b> {E(l['text'])}</div>"
                    for l in ctx)),
                ("The item's own lines (what could be quoted)", "".join(
                    f"<div class='{'x' if l['id'] in bl else ''}'>[{l['n']}] <b>{E(l['author'])}</b> {E(l['text'])}</div>"
                    for l in c.get("lines", []))),
                ("Generated title / description / hook", E(" / ".join(str(x) for x in (
                    c["values"].get("title"), c["values"].get("description"), (c.get("read") or {}).get("hook")) if x))),
                ("Checks", E(json.dumps(results.get(("original", week, "section", i), "no screened-out lines"))))]
        page.append(f"<h2>{week}, section {i + 1}</h2><table>" + "".join(
            f"<tr><th style='width:22%'>{k}</th><td>{v}</td></tr>" for k, v in rows) + "</table>")
    out = root / "rank_compare"
    out.mkdir(mode=0o700, exist_ok=True)
    OI._write(out / "screen_cases.html", "\n".join(page))


class C:                           # just enough of editor.Candidate for context_of
    def __init__(self, c):
        self.kind, self.lines = c["kind"], c.get("lines") or []


async def setup() -> tuple[Path, object, object]:
    root = Path(os.environ["OBSERVER_DIR"]).expanduser()
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        h = await F.load(conn, ZoneInfo(os.environ.get("SERVER_TZ", "Asia/Seoul")))
    context_of = OI.context_of(h)

    def blocked(c: dict) -> list[dict]:
        """The screened-out lines, mapped through the context the screen saw."""
        numbers = set((c.get("screen") or {}).get("unsafe_lines") or [])
        return [l for l in context_of(C(c)) if l["n"] in numbers] if numbers else []
    return root, context_of, blocked


async def page_only() -> None:
    """Rewrite the private page from the saved results, for every flagged draft section (no model calls)."""
    root, context_of, blocked = await setup()
    saved = json.loads((root / "rank_compare" / "screen_check.json").read_text())
    results = {tuple(x[:4]): x[5] for x in saved["found"]}
    results |= {("original", k.split(" s")[0], "section", int(k.split(" s")[1])): v for k, v in saved["cases"].items()}
    write_page(root, context_of, blocked, C, results, CASES + [
        (x[1], x[3]) for x in saved["found"] if x[0] == "original" and x[2] == "section" and (x[1], x[3]) not in CASES])


async def main() -> None:
    root, context_of, blocked = await setup()
    stats: Counter = Counter()
    todo = []
    for store, week, kind, idx, keys, text, d in pieces(root):
        cands = {c["key"]: c for c in d["candidates"]}
        for k in keys:
            c = cands.get(k)
            if not c or not text.strip():
                continue
            bl = blocked(c)
            stats[(store == "original", "pieces_checked")] += 1
            if not bl:
                continue
            stats[(store == "original", "pieces_with_screened_out_lines")] += 1
            todo.append((store, week, kind, idx, c, text, bl))
    async with LLM(os.environ["LLM_ENDPOINT"], os.environ.get("LLM_MODEL", "Qwen4-35B-A3B"), concurrency=8) as llm:
        async def ask(prompt: str) -> bool | None:
            out = await llm.json(prompt, YESNO, think=True, max_tokens=3000, temperature=0.0)
            return out.get("yes") if isinstance(out, dict) else None
        found = []

        async def one(store, week, kind, idx, c, text, bl):
            b = "\n".join(f"- {l['author']}: {l['text']}" for l in bl)
            v, r = c["values"], c.get("read") or {}
            desc = " / ".join(x for x in (v.get("title"), v.get("description"), r.get("hook")) if x)
            sc = c["screen"]
            res = {"verbatim": any(verbatim(l["text"], text) for l in bl),
                   "disclosure": await ask(DISCLOSE.format(blocked=b, text=text)),
                   "description": await ask(DISCLOSE.format(blocked=b, text=desc)) if desc else None,
                   "reason": await ask(REASON.format(publishable=sc.get("publishable"), categories=sc.get("categories"),
                                                     unsafe=sc.get("unsafe_lines"), reason=sc.get("reason", "")))}
            orig = store == "original"
            for k2, val in res.items():
                stats[(orig, k2, val)] += 1
            if res["verbatim"] or res["disclosure"]:
                found.append((store, week, kind, idx, c["kind"], {k2: val for k2, val in res.items()}))
            return (store, week, kind, idx), res
        results = dict(await asyncio.gather(*(one(*t) for t in todo)))
        usage = llm.usage.as_dict()
    write_page(root, context_of, blocked, C, results, CASES + [
        (w, i) for st, w, kind, i, _, _ in found if st == "original" and kind == "section" and (w, i) not in CASES])
    out = root / "rank_compare"
    summary = {"stats": {" ".join(map(str, k)): v for k, v in sorted(stats.items(), key=str)},
               "found": found, "cases": {f"{w} s{i}": results.get(("original", w, "section", i)) for w, i in CASES},
               "llm": usage}
    OI._write(out / "screen_check.json", json.dumps(summary, indent=1))
    print(json.dumps(summary))


if __name__ == "__main__":
    asyncio.run(page_only() if "--page" in sys.argv else main())
