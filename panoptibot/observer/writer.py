"""The Weekly Observer's narrator, and the verifier that keeps it honest.

The narrator may exaggerate for an obvious joke but may not invent incidents, quotations, participants or numbers.
That is enforced, not requested: every number in a section must be one of its item's values, every quotation must
be a line the screen allowed, and every member named must be one of the item's people. A section that fails is
rewritten once with its violations listed, then dropped. Nothing here prints text.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata

from panoptibot.observer import editor as ED

_VOICE = """You write The Weekly Observer, the weekly report on a private Discord server of friends, in the voice of
its resident observer: a dry, seemingly omniscient narrator who has watched everything and is mildly, theatrically
unimpressed.{server_note}

Voice:
- Dry and specific. Treat trivial things with disproportionate seriousness; let the material supply the humour.
- Mildly judgmental about behaviour, never cruel about a person. Teasing, not mocking.
- Confident and brief. Short sentences are fine. One good joke beats three adequate ones.
- Vary openings across issues; do not start every section the same way.

Never:
- Generic assistant or corporate newsletter prose, hype, exclamation marks, rhetorical questions to the reader.
- Em dashes. Emoji. Hashtags. "Delve", "tapestry", "testament", "in conclusion", "buckle up", "let's dive in".
- Constructions like "It's not X, it's Y" or "X happened. You didn't.".
- Explaining a joke, ending on a moral, calling ordinary things extraordinary, mentioning being an AI.
- Inventing anything. Every number you write must appear in the item's values, written with digits. Quote only
  lines given for that item, verbatim, inside double quotes. Name only the item's people.

Synthetic example of the register (invented, not this server): "The channel devoted to bread produced 212 messages
this week, a 3.4-fold increase that no one has explained and no one has asked about."
"""

ISSUE_PROMPT = """{voice}
Write this week's issue from the items below. Items are already selected and checked; write about each one, in the
order given, as its own section. The ledger item opens the issue with the week's numbers in two or three sentences.
For incidents, say what happened and why it was funny or notable, using the hook and quoting at most two of the
listed lines. Earlier issues' headlines and openings are given so you repeat neither their wording nor their shape;
the ledger need not open with a number.

Return JSON: headline (at most 12 words, about one thing: the week's single most striking item or pattern, never a
list of several items), sections (one per item: item key, heading of at most 6 words, body of 40 to 120 words),
closing (one sentence, optional, may be empty).

Week: {week}
Earlier headlines: {headlines}
Earlier openings: {earlier}
Items:
{items}"""

SECTION_PROMPT = """{voice}
Rewrite this one section of the issue. The previous version broke these rules: {problems}
Return JSON: heading (at most 6 words), body (40 to 120 words).

Item:
{item}"""

ISSUE_SCHEMA = {"type": "object", "properties": {
    "headline": {"type": "string", "maxLength": 120},
    "sections": {"type": "array", "items": {"type": "object", "properties": {
        "item": {"type": "string"}, "heading": {"type": "string", "maxLength": 80},
        "body": {"type": "string", "maxLength": 1200}}, "required": ["item", "heading", "body"]}},
    "closing": {"type": "string", "maxLength": 300}},
    "required": ["headline", "sections", "closing"]}
SECTION_SCHEMA = {"type": "object", "properties": {
    "heading": {"type": "string", "maxLength": 80}, "body": {"type": "string", "maxLength": 1200}},
    "required": ["heading", "body"]}


def voice() -> str:
    """The narrator's voice. OBSERVER_SERVER_NOTE (private env) adds what the narrator knows about the server."""
    note = os.environ.get("OBSERVER_SERVER_NOTE", "").strip()
    return _VOICE.replace("{server_note}", " " + note if note else "")


def prompt_sha() -> str:
    return hashlib.sha256((voice() + ISSUE_PROMPT + SECTION_PROMPT).encode()).hexdigest()[:12]

NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
QUOTE = re.compile(r"[\"\u201c]([^\"\u201d]{3,})[\"\u201d]")
BANNED = [re.compile(p, re.I) for p in (
    "\u2014", r"\bdelve", r"\btapestry", r"\btestament\b", r"in conclusion", r"buckle up", r"let'?s dive",
    r"\bas an ai\b", r"it'?s not (?:just )?\w+(?: \w+)?, it'?s", r"#\w")]
CUT_OFF = re.compile(r"[.!?)\u201d\"'\u2019]\s*$")
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
# Numbers in words are claims too. "one" is left out ("one good joke"), as are vague quantities ("several").
WORD_NUMBERS = {w: k for k, w in enumerate("zero _ two three four five six seven eight nine ten eleven twelve thirteen "
                                           "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()) if w != "_"}
WORD_NUMBERS |= {"thirty": 30, "forty": 40, "fifty": 50, "hundred": 100, "thousand": 1000, "dozen": 12, "twice": 2,
                 "thrice": 3, "double": 2, "triple": 3}
WORD_NUMBER = re.compile(r"\b(" + "|".join(WORD_NUMBERS) + r")\b", re.I)


UNSCREENED_VALUES = ("title", "description")   # written from the whole conversation, which the screen never saw


def item_for_prompt(c: dict) -> dict:
    """What the writer sees of a candidate: key, kind, values, the editor's hook and the quotable lines. Never a
    line the screen kept out, and never a generated title or description (see UNSCREENED_VALUES)."""
    best = set((c.get("read") or {}).get("best_lines") or [])
    lines = ED.safe_lines(c)
    if c["kind"] == "incident":
        lines = [l for l in lines if l["n"] in best] or lines[:6]
    values = {k: v for k, v in c["values"].items() if k not in UNSCREENED_VALUES}
    out = {"key": c["key"], "kind": c["kind"], "values": values,
           "lines": [f"{l['author']}: {l['text']}" for l in lines]}
    if c.get("read"):
        out["hook"] = c["read"].get("hook", "")
    return out


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).lower().replace("\u2019", "'")
    return re.sub(r"\s+", " ", s).strip()


def _allowed_numbers(values) -> set[str]:
    out: set[str] = set()
    for v in (values.values() if isinstance(values, dict) else values):
        if isinstance(v, (dict, list)):
            out |= _allowed_numbers(v)
        elif isinstance(v, bool):
            continue
        elif isinstance(v, (int, float)):
            out |= {str(v), f"{v:,}", str(round(v)), f"{round(v):,}"} if not isinstance(v, int) else {str(v), f"{v:,}"}
        elif isinstance(v, str):
            out |= {n.rstrip(".,") for n in NUMBER.findall(v)}
    return out


def verify(body: str, item: dict, member_names: list[str]) -> list[str]:
    """Rule violations in one section body (an empty list means it passes)."""
    problems = []
    quotes = QUOTE.findall(body)
    allowed_lines = [_norm(l.split(": ", 1)[-1]) for l in item.get("lines", [])]
    for q in quotes:
        if not any(_norm(q) in l for l in allowed_lines):
            problems.append(f"the quotation \"{q[:60]}\" is not one of the item's lines")
    unquoted = QUOTE.sub(" ", body)
    allowed = _allowed_numbers(item["values"])
    for n in NUMBER.findall(unquoted):
        n = n.rstrip(".,")
        if n not in allowed and n.replace(",", "") not in {a.replace(",", "") for a in allowed}:
            problems.append(f"the number {n} is not among the item's values")
    for w in WORD_NUMBER.findall(unquoted):
        if str(WORD_NUMBERS[w.lower()]) not in {a.replace(",", "") for a in allowed}:
            problems.append(f"the number {w} ({WORD_NUMBERS[w.lower()]}) is not among the item's values")
    people = {_norm(p) for p in _names_in(item["values"])}
    for name in member_names:
        if len(name) >= 3 and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", unquoted, re.I) and _norm(name) not in people:
            problems.append(f"{name} is named but is not one of the item's people")
    for rx in BANNED:                # the writer's style, not the members' lines it quotes
        if rx.search(unquoted):
            problems.append(f"banned style ({rx.pattern})")
    if unquoted.count("!") > 1:
        problems.append("more than one exclamation mark")
    if len(EMOJI.findall(unquoted)) > 1:
        problems.append("emoji")
    if body.strip() and not CUT_OFF.search(body):     # a quotation mark the model left unescaped ends a JSON string
        problems.append("looks cut off (no closing punctuation)")
    words = len(body.split())
    if not 20 <= words <= 160:
        problems.append(f"{words} words (40 to 120 wanted)")
    return problems


def _names_in(values: dict) -> list[str]:
    out = []
    for k, v in values.items():
        if k in ("person", "first_observed_by") and isinstance(v, str):
            out.append(v)
        elif k in ("people", "people_names") and isinstance(v, list):
            out += [x for x in v if isinstance(x, str)]
    return out


LISTY = re.compile(r",[^,]+,\s*and\b|,[^,]+\band\b[^,]*$", re.I)    # "X, Y, and Z": every first-draft headline


async def write(model, week: str, items: list[dict], earlier: list[str], member_names: list[str],
                headlines: list[str] = ()) -> dict:
    """The issue: headline, verified sections (with their history of problems), closing. Items are prompt items
    (item_for_prompt); the first is the ledger."""
    prompt = ISSUE_PROMPT.format(voice=voice(), week=week, earlier=json.dumps(earlier[:4]),
                                 headlines=json.dumps(list(headlines)[:4], ensure_ascii=False),
                                 items=json.dumps(items, ensure_ascii=False, indent=1))
    calls: list[dict] = []           # finish reasons and counts only, for diagnosing short or failed replies
    out = None
    # thinking used 8,300 to 12,000 tokens on the 2026-12-28 probe, so 12,000 cut 2 of 8 replies short
    for think, max_tokens in ((True, 24000), (False, 6000)):  # if thinking still runs out: once more without it
        info: dict = {"think": think}
        out = await model.json(prompt, ISSUE_SCHEMA, think=think, max_tokens=max_tokens, temperature=0.7, info=info)
        info["valid"] = isinstance(out, dict)
        calls.append(info)
        if info["valid"]:
            break
    if not isinstance(out, dict):    # then section by section
        out = {"headline": "", "sections": [], "closing": "", "fallback": True}
    by_key = {i["key"]: i for i in items}
    returned = [s.get("item") for s in out.get("sections", []) if isinstance(s, dict)]
    calls[-1].update(items=len(items), sections_returned=len(returned),
                     sections_matched=len({k for k in returned if k in by_key}))
    sections = []
    for s in out.get("sections", []):
        item = by_key.get(s.get("item")) if isinstance(s, dict) else None
        if item is None or any(x["item"] == item["key"] for x in sections):
            continue
        sections.append(await _checked(model, item, s.get("heading", ""), s.get("body", ""), member_names))
    for item in items:               # an item the writer skipped gets its own call
        if not any(x["item"] == item["key"] for x in sections):
            sections.append(await _checked(model, item, "", "", member_names, ["the section was missing"]))
            sections[-1]["written_alone"] = True
    order = {i["key"]: k for k, i in enumerate(items)}
    sections.sort(key=lambda s: order[s["item"]])
    closing = out.get("closing", "")
    if closing and [p for p in verify(closing, {"values": {}, "lines": []}, member_names) if "words" not in p]:
        closing = ""                 # the closing has no item: no numbers, quotes or names allowed
    headline = out.get("headline", "")[:120]
    return {"headline": headline, "headline_lists": bool(LISTY.search(headline)), "sections": sections,
            "closing": closing,
            "whole_issue_failed": bool(out.get("fallback")), "calls": calls}


async def _checked(model, item, heading, body, member_names, problems=None) -> dict:
    problems = problems if problems is not None else verify(body, item, member_names)
    history = [problems] if problems else []
    if problems:
        out = await model.json(SECTION_PROMPT.format(voice=voice(), problems="; ".join(problems),
                                                     item=json.dumps(item, ensure_ascii=False, indent=1)),
                               SECTION_SCHEMA, think=True, max_tokens=4000, temperature=0.7)
        heading, body = (out.get("heading", ""), out.get("body", "")) if isinstance(out, dict) else ("", "")
        problems = verify(body, item, member_names) if body else ["no text"]
        history.append(problems)
    return {"item": item["key"], "heading": heading[:80], "body": body, "ok": not problems, "problems": history}
