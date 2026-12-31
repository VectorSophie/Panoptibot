"""Observer style experiment: genuinely different editorial approaches on the same selected material (bounded).

Every version is written from the frozen first drafts' selected items (baselines/2026-12-27-first-drafts), so the
selection is held fixed and only the writing changes. Versions:

  style-plain           understated, almost no narrator: what happened, who, their own lines
  style-recap           one cohesive recap in a friend's voice, 200 to 400 words, no section per item
  style-quotes          built around members' own lines, short setups
  style-sections        the new style guide in the production structure (one headed section per item): isolates
                        the per-item structure from the style guide
  style-oldvoice-recap  the production voice prompt with the cohesive recap structure: isolates the voice prompt
  style-recap-nothink   style-recap without reasoning mode: isolates thinking

Paragraphs name the items they draw on and are checked like production sections (numbers, quotations, names), one
rewrite on failure. Results are variant stores (OBSERVER_DIR/variants/<name>, marked for the blind comparison page),
so privacy refresh applies to them as to every draft.

generate   write the versions (GPU host; loads the local model through llama-swap)
measure    habit counts per version (experiments/observer_style/habits.py); prints counts only
judge      the local model marks which of the editor's listed habits each paragraph shows (a model's judgement,
           not a human label, and it shares the writer's blind spots); prints rates only

Env: ANALYSIS_ENV_FILE, OBSERVER_DIR. Prints counts only.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis.llm import LLM              # noqa: E402
from panoptibot.analysis.store import code_version   # noqa: E402
from panoptibot.observer import editor as ED         # noqa: E402
from panoptibot.observer import issue as OI          # noqa: E402
from panoptibot.observer import writer as W          # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
import habits as H                                   # noqa: E402

BASELINE = "2026-12-27-first-drafts"
TEMPERATURE = 0.7
LINES_PER_ITEM = 12

STYLE = """You're writing this week's recap for a private Discord server of friends, the way someone who hangs out
there would write it up for the others: casual, plain, now and then sarcastic. Most readers were there. They know
the people and the running jokes, so don't explain them.

- Say what happened. Plenty of sentences should just carry information.
- Let the members' own lines be the funny part. Quote them exactly, in double quotes, from the lines given. They
  are usually funnier than anything you'd add.
- Contractions, ordinary words, paragraphs of different lengths and the odd fragment are fine, and so is slang
  where it fits. Don't force any of it. Lowercase or swearing won't make it sound casual.
- Skip items with nothing worth telling. A short recap is fine.
- Readers see charts of the week's numbers (messages per day against a usual week, the hour-of-day clock, the
  terms in use). Don't restate them. Use a number only when the number is the point.

Habits to leave out:
- Contrast setups and reversals ("It's not X. It's Y.", "X didn't happen. Y did.").
- A list of three as the default sentence shape, headline included.
- Dramatic declarations, artificial suspense, a punchline at the end of every paragraph, explaining a joke.
- Weekdays, numbers, charts or objects acting as if they had intentions.
- Official wording (records, documented, filed, officially, the committee) and talk about yourself or the recap.
- General observations about life or friendship, morals, wrap-up lines, stock openers like "This week".
- Transitions between unrelated things. A new paragraph is enough.
- Em dashes, semicolons, ellipses, exclamation marks, emoji.
Delete any sentence that is only there to sound clever.

Facts: name only an item's people, use only numbers from its values (as digits), quote only its lines, invent
nothing."""

SHAPES = {
    "recap": "Write one piece of running prose: about 200 to 400 words for an ordinary week, less if there isn't "
             "much. No section headings. Order and group things however reads best.",
    "plain": "Write the most understated version possible. Almost no narrator: short plain sentences saying what "
             "happened and who was involved, with their own lines quoted. No jokes or commentary of your own. About "
             "100 to 250 words, shorter is fine. The headline can be plain.",
    "quotes": "Build it around the members' own lines, quoted word for word in double quotes: most of the words "
              "should be theirs. For each thing worth including, a sentence of setup if it needs one, then the line "
              "or lines. Keep your own words few. At most about 350 words.",
    "sections": "Write one short section for each item, in the order given, each with a heading of at most 6 words. "
                "Most sections need 20 to 70 words.",
}
MODES = {   # name: (voice, shape, think, description)
    "style-plain": ("new", "plain", True, "Understated, minimal narrator."),
    "style-recap": ("new", "recap", True, "One cohesive recap in a friend's voice."),
    "style-quotes": ("new", "quotes", True, "Built around members' own lines."),
    "style-sections": ("new", "sections", True, "New style guide, production structure (a headed section per item)."),
    "style-oldvoice-recap": ("old", "recap", True, "Production voice prompt, cohesive recap structure."),
    "style-recap-nothink": ("new", "recap", False, "Cohesive recap without reasoning mode."),
}

COHESIVE = """{voice}

{shape}

Return JSON: headline (at most 12 words), paragraphs (each with items, the keys of the items it draws on, and text).
A paragraph's numbers, quotations and names must come from the items it lists; one that lists none has none.

Week: {week}
Earlier headlines (don't reuse their wording or shape): {headlines}
Items, already selected and screened (use the ones worth telling):
{items}"""
SECTIONED = """{voice}

{shape}

Return JSON: headline (at most 12 words), sections (item key, heading, body), closing (leave it empty).

Week: {week}
Earlier headlines (don't reuse their wording or shape): {headlines}
Items, already selected and screened:
{items}"""
REWRITE = """{voice}

Rewrite this paragraph of the recap. It broke these rules: {problems}
Return JSON: text.

Paragraph: {text}
Its items:
{items}"""
COHESIVE_SCHEMA = {"type": "object", "properties": {
    "headline": {"type": "string", "maxLength": 120},
    "paragraphs": {"type": "array", "items": {"type": "object", "properties": {
        "items": {"type": "array", "items": {"type": "string"}}, "text": {"type": "string", "maxLength": 1500}},
        "required": ["items", "text"]}}},
    "required": ["headline", "paragraphs"]}
TEXT_SCHEMA = {"type": "object", "properties": {"text": {"type": "string", "maxLength": 1500}}, "required": ["text"]}


def prompt_sha(name: str) -> str:
    voice, shape, _, _ = MODES[name]
    return hashlib.sha256(((STYLE if voice == "new" else W.voice()) + SHAPES[shape] + COHESIVE + SECTIONED + REWRITE)
                          .encode()).hexdigest()[:12]


def item(c: dict) -> dict:
    """What a version sees of a selected candidate: more of the members' lines than production (screened-unsafe ones
    left out, the editor's picks starred), and the editor's hook as a private note."""
    best = set((c.get("read") or {}).get("best_lines") or [])
    lines = ED.safe_lines(c)[:LINES_PER_ITEM]     # by message id; numbers were wrong for facts until 2026-12-30
    out = {"key": c["key"], "kind": c["kind"], "values": c["values"],
           "lines": [f"{'*' if l['n'] in best else ''}{l['author']}: {l['text']}" for l in lines]}
    if c.get("read"):
        out["why_picked"] = c["read"].get("hook", "") + " (a note for you; don't restate it)"
    return out


def items_of(issue: dict) -> list[dict]:
    """The baseline's selected items in its order: the week's numbers first (shown as charts), then by score."""
    out = [{"key": "numbers", "kind": "charts", "values": issue["ledger"], "lines": [],
            "note": "readers see these as charts"}]
    sel = sorted((c for c in issue["candidates"] if c["selected"] and c["key"] not in OI.LEDGER_KEYS),
                 key=lambda c: -c["score"])
    return out + [item(c) for c in sel]


def merged(its: list[dict]) -> dict:
    """One item standing for several, for checking a paragraph that draws on all of them."""
    return {"values": {"people": [p for i in its for p in W._names_in(i["values"])], "all": [i["values"] for i in its]},
            "lines": [l for i in its for l in i["lines"]]}


def check(text: str, its: list[dict], names: list[str]) -> list[str]:
    return [p for p in W.verify(text, merged(its), names) if "words" not in p]


async def one_week(llm, name: str, issue: dict, headlines: list[str], names: list[str]) -> dict:
    voice_kind, shape, think, _ = MODES[name]
    voice = STYLE if voice_kind == "new" else W.voice()
    its = items_of(issue)
    by_key = {i["key"]: i for i in its}
    prompt = (COHESIVE if shape != "sections" else SECTIONED).format(
        voice=voice, shape=SHAPES[shape], week=issue["week"], headlines=json.dumps(headlines[:4], ensure_ascii=False),
        items=json.dumps(its, ensure_ascii=False, indent=1))
    calls, out = [], None
    for th, max_tokens in (((True, 24000), (False, 6000)) if think else ((False, 6000),)):
        info: dict = {"think": th}
        out = await llm.json(prompt, COHESIVE_SCHEMA if shape != "sections" else W.ISSUE_SCHEMA, think=th,
                             max_tokens=max_tokens, temperature=TEMPERATURE, info=info)
        info["valid"] = isinstance(out, dict)
        calls.append(info)
        if info["valid"]:
            break
    out = out if isinstance(out, dict) else {}
    if shape == "sections":
        parts = [([s.get("item")], s.get("heading", ""), s.get("body", "")) for s in out.get("sections", [])
                 if isinstance(s, dict) and s.get("item") in by_key]
    else:
        parts = [([k for k in p.get("items", []) if k in by_key], "", p.get("text", ""))
                 for p in out.get("paragraphs", []) if isinstance(p, dict) and p.get("text")]
    sections = []
    for keys, heading, text in parts:
        pits = [by_key[k] for k in keys]
        problems = check(text, pits, names)
        history = [problems] if problems else []
        if problems:
            r = await llm.json(REWRITE.format(voice=voice, problems="; ".join(problems), text=text,
                                              items=json.dumps(pits, ensure_ascii=False, indent=1)),
                               TEXT_SCHEMA, think=think, max_tokens=4000, temperature=TEMPERATURE)
            text = r.get("text", "") if isinstance(r, dict) else ""
            problems = check(text, pits, names) if text else ["no text"]
            history.append(problems)
        real = [("ledger" if k == "numbers" else k) for k in keys]
        sections.append({"item": real[0] if real else "ledger", "items": real, "heading": heading[:80], "body": text,
                         "ok": not problems, "problems": history})
    return {"headline": out.get("headline", "")[:120], "sections": sections, "closing": "",
            "headings": shape == "sections", "mode": name, "calls": calls}


async def generate(names_wanted: list[str]) -> None:
    root = Path(os.environ["OBSERVER_DIR"]).expanduser()
    base = root / "baselines" / BASELINE
    weeks = sorted(p.name for p in base.iterdir() if (p / "issue.json").exists())
    model = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn, \
            LLM(os.environ["LLM_ENDPOINT"], model, concurrency=8) as llm:
        await OI.refresh_all(conn, root)            # privacy first, so nothing withdrawn is written from
        members = sorted(n for (n,) in await (await conn.execute("SELECT display_name FROM v_members")).fetchall())

        async def chain(name: str) -> dict:
            store = root / "variants" / name
            store.mkdir(mode=0o700, parents=True, exist_ok=True)
            OI._write(store / "variant.json", json.dumps({
                "name": name, "compare": True, "description": MODES[name][3], "from_baseline": BASELINE,
                "model": model, "think": MODES[name][2], "temperature": TEMPERATURE, "prompt_sha": prompt_sha(name),
                "code": code_version(), "created": datetime.now(UTC).isoformat(timespec="seconds"), "seed": None},
                indent=1))
            heads, n_ok, n = [], 0, 0
            for week in weeks:
                issue = OI.load_issue(base, week)
                text = await one_week(llm, name, issue, heads, members)
                heads.insert(0, text["headline"])
                issue["text"] = text
                issue["provenance"] = {**issue["provenance"], "model": model, "prompt_sha": prompt_sha(name),
                                       "code": code_version(), "experiment": "observer_style", "variant": name}
                issue["log"] = issue.get("log", []) + [f"{OI._now()} written by experiments/observer_style ({name})"]
                issue.pop("review_notes", None)
                d = store / week
                d.mkdir(mode=0o700, exist_ok=True)
                for png in (base / week).glob("*.png"):
                    OI._write(d / png.name, png.read_bytes())
                await OI.refresh(conn, store, issue)
                n += len(text["sections"])
                n_ok += sum(s["ok"] for s in text["sections"])
            return {"variant": name, "weeks": len(weeks), "paragraphs": n, "passing": n_ok}

        results = await asyncio.gather(*(chain(n) for n in names_wanted))
    for r in results:
        print(" ".join(f"{k}={v}" for k, v in r.items()))
    print("llm", llm.usage.as_dict())


def versions(root: Path) -> dict[str, Path]:
    out = {"original": root / "baselines" / BASELINE}
    for v in sorted((root / "variants").iterdir()):
        out[v.name] = v
    return out


def measure() -> None:
    root = Path(os.environ["OBSERVER_DIR"]).expanduser()
    rows = {}
    for name, store in versions(root).items():
        total: dict = {}
        heads = 0
        for p in sorted(store.iterdir()):
            if not (p / "issue.json").exists():
                continue
            t = OI.load_issue(store, p.name)["text"]
            body = [s["body"] for s in t["sections"] if s.get("ok") and not s.get("dropped") and s.get("body")]
            prof = H.profile(body + ([t["closing"]] if t.get("closing") else []), t.get("headline", ""))
            heads += 1
            for k, v in prof.items():
                total[k] = total.get(k, 0) + v
        if heads:
            rates = H.per_100(total)
            rates["words_per_issue"] = round(total["words"] / heads)
            rates["quoted_words_share"] = round(total["quoted_words_share"] / heads, 3)
            rows[name] = rates
    OI._write(root / "style_measure.json", json.dumps(rows, indent=1))
    keys = [k for k in next(iter(rows.values())) if k not in ("words", "headline_words")]
    print("version".ljust(22) + " ".join(k[:9].rjust(9) for k in keys))
    for name, r in rows.items():
        print(name[:22].ljust(22) + " ".join(str(r[k])[:9].rjust(9) for k in keys))


HABITS = {
    "contrast": "a contrast or reversal setup, such as \"It's not X. It's Y.\" or \"X didn't happen. Y did.\"",
    "list_of_three": "a list of three used as the sentence's shape",
    "dramatic": "an artificially dramatic declaration or artificial suspense",
    "personified": "a weekday, number, statistic, word or ordinary object given intentions for comic effect",
    "bureaucratic": "official or bureaucratic wording used for comic effect",
    "punchline": "a forced punchline closing the paragraph",
    "explained_joke": "a joke explained after it is made",
    "philosophical": "a generic observation about life, people or friendship",
    "self_reference": "the narrator commenting on itself or the publication",
    "fragments": "short fragments repeated for dramatic emphasis",
    "formula": "a formulaic opening or closing sentence",
    "transition": "an unnecessary transition linking unrelated things",
}
JUDGE = """Below is one paragraph from a humorous weekly recap of a group chat. For each habit, answer true if the
paragraph clearly shows it, false otherwise. Quoted chat lines (in double quotes) are the members' own words: judge
only the writer's text around them.

Habits:
{habits}

Paragraph:
{text}"""
JUDGE_SCHEMA = {"type": "object", "properties": {k: {"type": "boolean"} for k in HABITS}, "required": list(HABITS)}


async def judge() -> None:
    root = Path(os.environ["OBSERVER_DIR"]).expanduser()
    habits = "\n".join(f"- {k}: {v}" for k, v in HABITS.items())
    async with LLM(os.environ["LLM_ENDPOINT"], os.environ.get("LLM_MODEL", "Qwen4-35B-A3B"), concurrency=8) as llm:
        async def one(text: str) -> dict | None:
            out = await llm.json(JUDGE.format(habits=habits, text=text), JUDGE_SCHEMA, think=True, max_tokens=4000)
            return out if isinstance(out, dict) else None

        rows = {}
        for name, store in versions(root).items():
            texts = [s["body"] for p in sorted(store.iterdir()) if (p / "issue.json").exists()
                     for s in OI.load_issue(store, p.name)["text"]["sections"]
                     if s.get("ok") and not s.get("dropped") and s.get("body")]
            outs = [o for o in await asyncio.gather(*map(one, texts)) if o]
            words = sum(len(t.split()) for t in texts)
            rows[name] = {"paragraphs": len(outs), "failed": len(texts) - len(outs),
                          **{k: round(100 * sum(bool(o.get(k)) for o in outs) / max(words, 1), 2) for k in HABITS},
                          "any_share": round(sum(any(o.get(k) for k in HABITS) for o in outs) / max(len(outs), 1), 2)}
    OI._write(root / "style_judge.json", json.dumps({"note": "local model judgement, per 100 words", "rows": rows},
                                                    indent=1))
    keys = list(next(iter(rows.values())))
    print("version (per 100 words)".ljust(24) + " ".join(k[:9].rjust(9) for k in keys))
    for name, r in rows.items():
        print(name[:24].ljust(24) + " ".join(str(r[k]).rjust(9) for k in keys))
    print("llm", llm.usage.as_dict())


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "generate":
        asyncio.run(generate(sys.argv[2:] or list(MODES)))
    elif cmd == "measure":
        measure()
    elif cmd == "judge":
        asyncio.run(judge())
    else:
        sys.exit(__doc__)
