"""The Weekly Observer's minimal layout, the default since 2026-12-30 (the admins chose approach A of the formats
comparison): independent cards with as little generated prose as possible.

  - a chart card for the week's volume;
  - a card per chosen conversation: one plain sentence saying what is worth seeing (the discovery's observation)
    and the members' exchange as they wrote it, under short names;
  - a card per chosen fact, its caption filled in from the fact's values (cards.caption), no generated text.

Discovery reads each publishable conversation's screened lines (never a screened-out line, never a generated title)
and says whether it holds one specific thing worth seeing again; a second call checks the sentence against the lines.

Selection has no quotas and no absolute model scores, which did not discriminate (experiments/observer_wrapped,
rank.py):
  - conversations: compared with the admins' reference examples (REFERENCES, private, message ids only), each in
    both orders; a conversation is chosen when it wins both orders against at least half of them. With no reference
    available it falls back to listwise choice with abstention (three shuffles, kept when picked twice), which is
    logged because it tends to pick a steady fraction of whatever it is shown;
  - facts: statistical interest at or above the floor, publishable, not featured in the last few issues, at most
    one per family of fact (FAMILY: an expression that came up, was new, came back or turned a year old is one
    family; a newcomer, a return and a surge another), since two cards of one family read as the same thing twice.
How many cards an issue has follows from that; nothing fills space.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
from pathlib import Path

from panoptibot.observer import cards as CD
from panoptibot.observer import editor as ED
from panoptibot.observer import writer as W

REFERENCES = "references.json"   # [{"key", "messages": [ids], "chosen_by", "note"}], in OBSERVER_DIR, private
LISTWISE_REPEATS = 3
SEED = 20261230

# The two examples are synthetic (not from the server), in the shape the admins described.
DISCOVER = """Below is a conversation from a private Discord server of friends, already checked as fine to
feature in their weekly recap. Lines are numbered. Names are the short names the members go by.

Decide whether it holds one specific thing the friends would enjoy seeing again, and say what it is. That's an
observation, not a summary: "turns out one of them has been saying another's name wrong for two years and nobody
said anything", or "someone asked for gym advice and got a list of snacks". Most conversations don't have one, and
being long or busy doesn't count.

Return JSON:
- worth_including: true or false
- observation: the thing in one plain sentence of at most 25 words, with names from the lines, no quotation marks,
  nothing the lines don't show. Empty if not worth including.
- grounding: the [numbers] of the lines that show it
- format: "exchange" if a few lines read well as they are, "observation" if the sentence is enough, "narrative" if
  it takes a few sentences to tell, "distinction" if the point is a funny difference between people or things
- exchange: up to 8 [numbers], in order, of nearby lines that work as a short exchange on their own; empty if none
- needs_setup: true if the exchange makes no sense without the observation
- strength: 0 nothing, 1 mildly nice, 2 good, 3 they'll bring it up again
- why_not: if not worth including, a few words saying why

Context: {context}
Lines:
{lines}"""
DISCOVER_SCHEMA = {"type": "object", "properties": {
    "worth_including": {"type": "boolean"}, "observation": {"type": "string", "maxLength": 240},
    "grounding": {"type": "array", "items": {"type": "integer"}},
    "format": {"type": "string", "enum": ["exchange", "observation", "narrative", "distinction"]},
    "exchange": {"type": "array", "items": {"type": "integer"}, "maxItems": 8},
    "needs_setup": {"type": "boolean"}, "strength": {"type": "integer", "minimum": 0, "maximum": 3},
    "why_not": {"type": "string", "maxLength": 120}},
    "required": ["worth_including", "observation", "grounding", "format", "exchange", "needs_setup", "strength",
                 "why_not"]}
GROUNDED = """Numbered lines from a group chat, and a sentence someone wrote about them. Does the sentence say only
what the lines show?
supported: everything in it is shown by the lines
partly: the gist is right, but a detail isn't shown or is off
unsupported: the lines don't show it, or it gets them wrong
Return JSON: verdict, and problem (a few words; empty if supported).

Sentence: {sentence}
Lines:
{lines}"""
GROUNDED_SCHEMA = {"type": "object", "properties": {
    "verdict": {"type": "string", "enum": ["supported", "partly", "unsupported"]},
    "problem": {"type": "string", "maxLength": 160}}, "required": ["verdict", "problem"]}
PAIR = """Two things that could go in this week's recap for a group of friends. Which would they rather see?

A:
{a}

B:
{b}"""
PAIR_SCHEMA = {"type": "object", "properties": {"pick": {"type": "string", "enum": ["A", "B"]}}, "required": ["pick"]}
LIST = """Below are numbered items from one week of a private Discord server of friends: short exchanges between
members, shown as they wrote them. A short weekly recap will show some of them as they are, with almost no
commentary.

Pick the items the members would genuinely enjoy seeing again: something funny, surprising, telling about the
group, or worth remembering. Leave out ordinary chat, logistics, and anything that only makes sense with a lot of
explanation. Most weeks only a few items qualify and some weeks none do; picking nothing is a correct answer when
nothing stands out. Do not pick an item to fill space.

Items:
{items}"""
LIST_SCHEMA = {"type": "object", "properties": {"picks": {"type": "array", "items": {"type": "integer"}}},
               "required": ["picks"]}
FAMILY = {"newcomer": "people", "return": "people", "surge": "people", "pair": "pairs", "first_reply": "pairs",
          "term": "expressions", "lore_age": "expressions", "lore_people": "expressions"}   # the rest: their own
PROMPT_SHA = hashlib.sha256((DISCOVER + GROUNDED + PAIR + LIST).encode()).hexdigest()[:12]


def clauses(sentence: str) -> list[str]:
    """A deterministic split into claims, at semicolons, colons and an 'and' joining two clauses; each part keeps at
    least three words (experiments/claim_check: whole-sentence checks missed every mixed true-and-false case)."""
    parts = [p.strip(" .") for p in re.split(r";|:|,? and (?=[A-Z]|\w+ \w+)", sentence)]
    return [p + "." for p in parts if len(p.split()) >= 3] or [sentence]


def numbered(lines: list[dict], lab: dict[str, str]) -> str:
    return "\n".join(f"[{l['n']}] {lab.get(l['author'], l['author'])}: {l['text']}" for l in lines)


def shown(c: dict, ns: list[int], lab: dict[str, str]) -> list[dict]:
    """Card lines for the given line numbers, from the screened lines only."""
    by_n = {l["n"]: l for l in ED.safe_lines(c)}
    return [{"id": by_n[n]["id"], "author": by_n[n]["author"], "label": lab.get(by_n[n]["author"], by_n[n]["author"]),
             "text": by_n[n]["text"]} for n in ns if n in by_n]


def text_of(c: dict, lab: dict[str, str]) -> str:
    """What a comparison sees of a conversation: its members' lines (the discovery's exchange, or its first five
    screened lines), with no generated sentence to sell it."""
    d = c.get("discovery") or {}
    lines = shown(c, d.get("exchange") or [], lab) or [
        {"label": lab.get(l["author"], l["author"]), "text": l["text"]} for l in ED.safe_lines(c)[:5]]
    return "\n".join(f"{l['label']}: {l['text']}" for l in lines)


def _check_item(c: dict, lab: dict[str, str]) -> dict:
    people = [p for p in c["values"].get("people_names", []) + [c["values"].get("person", "")] if p]
    lines = ED.safe_lines(c)
    return {"values": {"v": {k: v for k, v in c["values"].items() if k not in W.UNSCREENED_VALUES},
                       "line_text": [l["text"] for l in lines], "people_names": people + [lab.get(p, p) for p in people]},
            "lines": [f"x: {l['text']}" for l in lines]}


async def discover(model, c: dict, lab: dict[str, str], names: list[str]) -> dict:
    """The discovery of one publishable conversation (sets nothing; returns the record)."""
    v, lines = c["values"], ED.safe_lines(c)
    if len(lines) < 2:
        return {"worth_including": False, "usable": False, "why_not": "too few screened lines"}
    context = f"{v.get('messages')} messages, {v.get('people')} people, over {v.get('span_hours')} hours"
    info: dict = {}
    out = await model.json(DISCOVER.format(context=context, lines=numbered(lines, lab)), DISCOVER_SCHEMA, think=True,
                           max_tokens=6000, temperature=0.0, info=info)
    if not isinstance(out, dict):
        return {"failed": True, "worth_including": False, "usable": False, "finish": info.get("finish_reason")}
    ns = {l["n"] for l in lines}
    d = {**out, "grounding": [n for n in out["grounding"] if n in ns], "exchange": [n for n in out["exchange"] if n in ns],
         "finish": info.get("finish_reason")}       # "length": the reply was cut off (reasoning used the budget)
    d["checks"] = ([p for p in W.verify(d["observation"], _check_item(c, lab), names) if "words" not in p]
                   if d["worth_including"] else [])
    if d["worth_including"] and d["observation"]:
        parts = clauses(d["observation"])          # a false claim beside a true one passes a whole-sentence check
        gs = await asyncio.gather(*(model.json(GROUNDED.format(sentence=p, lines=numbered(lines, lab)), GROUNDED_SCHEMA,
                                               think=True, max_tokens=4000) for p in parts))
        verdicts = [g.get("verdict") if isinstance(g, dict) else "failed" for g in gs]
        d["grounded"] = next((v for v in ("failed", "unsupported", "partly") if v in verdicts), "supported")
        d["grounded_clauses"] = len(parts)
    d["usable"] = bool(d["worth_including"] and d["observation"] and not d["checks"] and d["grounding"]
                       and d.get("grounded") in ("supported", "partly"))
    return d


def references(root: Path, h, lab: dict[str, str]) -> list[dict]:
    """The admins' reference examples whose messages are all still visible, as {key, text}."""
    path = root / REFERENCES
    if not path.exists():
        return []
    out = []
    for r in json.loads(path.read_text()):
        msgs = [h.by_id.get(i) for i in r["messages"]]
        if msgs and all(msgs):
            out.append({"key": r["key"], "text": "\n".join(
                f"{lab.get(h.names.get(m.author, ''), 'someone')}: {m.text}" for m in msgs)})
    return out


async def beats(model, text: str, refs: list[dict]) -> int:
    """How many references this beats in both orders."""
    async def one(ref: dict) -> bool:
        a = await model.json(PAIR.format(a=text, b=ref["text"]), PAIR_SCHEMA, think=False, max_tokens=20)
        b = await model.json(PAIR.format(a=ref["text"], b=text), PAIR_SCHEMA, think=False, max_tokens=20)
        return isinstance(a, dict) and a.get("pick") == "A" and isinstance(b, dict) and b.get("pick") == "B"
    return sum(await asyncio.gather(*(one(r) for r in refs)))


async def listwise(model, items: list[tuple[str, str]], seed: str) -> set[str]:
    rng, votes = random.Random(seed), {}
    for _ in range(LISTWISE_REPEATS):
        order = items[:]
        rng.shuffle(order)
        text = "\n\n".join(f"[{n}] " + t.replace("\n", "\n    ") for n, (_, t) in enumerate(order, 1))
        out = await model.json(LIST.format(items=text), LIST_SCHEMA, think=True, max_tokens=8000, temperature=0.0)
        for n in (out.get("picks", []) if isinstance(out, dict) else []):
            if isinstance(n, int) and 1 <= n <= len(order):
                votes[order[n - 1][0]] = votes.get(order[n - 1][0], 0) + 1
    return {k for k, v in votes.items() if v >= 2}


def choose_facts(cands: list[dict], recent: set[str], lab: dict[str, str]) -> list[tuple[dict, dict]]:
    """(candidate, card) for the facts chosen: publishable, at or above the floor, not featured recently, the most
    interesting of each family. The volume chart is always first."""
    out, families = [], set()
    for c in sorted((c for c in cands if c["kind"] != "incident"), key=lambda c: -c.get("interest", 0)):
        ident = c["key"].split(":")[0]
        if ident == "clock" or (c.get("screen") and not c["screen"].get("publishable")):
            continue
        family = FAMILY.get(ident, ident)
        if ident != "volume" and (c.get("interest", 0) < ED.FLOOR or c["key"] in recent or family in families):
            continue
        line = [{"id": l["id"], "author": l["author"], "label": lab.get(l["author"], l["author"]), "text": l["text"]}
                for l in ED.safe_lines(c)]
        cap = CD.caption(c, line, lambda p: lab.get(p, p))
        if cap is None:
            continue
        families.add(family)
        out.append((c, card(cap["type"], c, cap["text"], lines=cap["lines"],
                            chart="days.png" if ident == "volume" else "")))
    return sorted(out, key=lambda x: x[0]["key"] != "volume")


def card(type_: str, c: dict, text: str = "", *, lines=(), chart: str = "", generated: bool = False) -> dict:
    return {"type": type_, "items": [c["key"]], "title": "", "text": text, "generated": generated,
            "lines": list(lines), "chart": chart, "ok": True, "problems": []}


def found_card(c: dict, lab: dict[str, str]) -> dict:
    d = c["discovery"]
    ex = shown(c, d["exchange"], lab)
    return card("exchange" if ex else "observation", c, d["observation"], lines=ex, generated=True)


async def layout(model, cands: list[dict], h, root: Path, label: str, recent: set[str], names: list[str]) -> dict:
    """Discovery, selection and cards for one week. Marks `selected`, `why_not` and `discovery` on the candidate
    dicts; returns {"cards", "notes"}."""
    lab = CD.labels(sorted(h.names.values()))
    names = sorted(set(names) | set(lab.values()))
    convs = [c for c in cands if c["kind"] == "incident" and (c.get("screen") or {}).get("publishable")]
    found = await asyncio.gather(*(discover(model, c, lab, names) for c in convs))
    for c, d in zip(convs, found):
        c["discovery"] = d
    refs = references(root, h, lab)
    own = {r["key"] for r in refs}                 # a reference in its own week is chosen, not compared with itself
    usable = [c for c in convs if c["discovery"].get("usable")]
    notes = {"conversations_screened_publishable": len(convs), "with_an_observation": len(usable),
             "references": len(refs)}
    if refs:
        others = [c for c in usable if c["key"] not in own]
        wins = await asyncio.gather(*(beats(model, text_of(c, lab), refs) for c in others))
        chosen = [c for c in usable if c["key"] in own] + [c for c, w in zip(others, wins) if w * 2 >= len(refs)]
        for c, w in zip(others, wins):
            c["reference_wins"] = w
        for c in usable:
            if c["key"] in own:
                c["reference_wins"] = len(refs)
        notes["rule"] = "beats at least half the reference examples in both orders"
    else:
        keep = await listwise(model, [(c["key"], text_of(c, lab)) for c in usable], f"{SEED}:{label}")
        chosen = [c for c in usable if c["key"] in keep]
        notes["rule"] = "listwise with abstention (no reference examples available)"
    chosen_keys = {c["key"] for c in chosen}
    facts = choose_facts(cands, recent, lab)
    fact_keys = {c["key"] for c, _ in facts}
    for c in cands:
        c["selected"] = c["key"] in chosen_keys | fact_keys
        if c["selected"]:
            c["why_not"] = ""
        elif c.get("screen") and not c["screen"].get("publishable"):
            c["why_not"] = ED.sensitive_reason(c["screen"])
        elif c in usable:
            c["why_not"] = "not above the reference examples" if refs else "not picked"
        elif c in convs:
            c["why_not"] = c["discovery"].get("why_not") or "no observation that passed the checks"
        elif not c.get("why_not"):
            c["why_not"] = "below the floor, recent, or another fact of its kind came first"
    ordered = sorted(chosen, key=lambda c: (-c.get("reference_wins", 0), -c["discovery"].get("strength", 0)))
    cards = [k for _, k in facts[:1]] + [found_card(c, lab) for c in ordered] + [k for _, k in facts[1:]]
    notes |= {"conversations_chosen": len(chosen), "facts_chosen": sum(c["key"] != "volume" for c, _ in facts),
              "cards": len(cards),
              "generated_words": CD.generated_words(cards)}
    return {"cards": cards, "notes": notes}
