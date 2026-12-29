"""Observer publication experiment: discovery before narration, and issues made of cards (bounded, private output).

Every approach reads the same frozen input, the candidates of the first drafts (baselines/2026-12-27-first-drafts:
every conversation and fact of the week, its screen verdict and its excerpt), so differences come from the approach.

discover   For every publishable conversation: is there one specific, grounded observation that makes it worth
           including, and how should it be shown (an exchange, a sentence, a short narrative, a distinction)? Then a
           second call checks the observation against the lines (supported, partly, unsupported): a model's check,
           not a human one. Stored as the variant store wrapped-discovery, so the privacy refresh covers it.
build      The four approaches, each a variant store marked for the formats comparison:
  wrapped-a-minimal     the first drafts' selection; each conversation that holds an observation becomes that
                        sentence and, where there is one, the exchange as written; facts become cards with captions
                        filled in from their values. No other generated text.
  wrapped-b-discovery   selection from discovery across all of the week's conversations and facts, each card in the
                        format its material suits (exchange, sentence, chart, comparison, resurfaced message,
                        development, statistic, short narrative); only the narratives are written by the model.
  wrapped-c-editorial   two or three of the strongest stories, written casually from their observation (not
                        retold in order), with an optional exchange and one chart.
  wrapped-d-ranked      the minimal presentation, but selection and length come from pairwise comparisons across
                        the whole pool ("which would they rather see?"), so a thin week gets a short issue.
Prose is asked for as plain text with members' lines referenced by number ([[12]]) and filled in by code, so
quotations are verbatim by construction and no quotation mark can cut a JSON string short.

Env: ANALYSIS_ENV_FILE, OBSERVER_DIR, LLM_MODEL (default Qwen4-35B-A3B), LLM_ENDPOINT. Prints counts only.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import itertools
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis.llm import LLM              # noqa: E402
from panoptibot.analysis.store import code_version   # noqa: E402
from panoptibot.observer import cards as CD          # noqa: E402
from panoptibot.observer import compare as CP        # noqa: E402
from panoptibot.observer import editor as ED         # noqa: E402
from panoptibot.observer import issue as OI          # noqa: E402
from panoptibot.observer import writer as W          # noqa: E402

_spec = importlib.util.spec_from_file_location("observer_style", Path(__file__).parent.parent / "observer_style" / "run.py")
STY = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(STY)

BASELINE = "2026-12-27-first-drafts"
DISCOVERY = "wrapped-discovery"
TEMPERATURE = 0.7
POOL_D = 12                  # candidates compared pairwise per week (both orders): 132 short calls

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

PROSE = """{style}

{task} Each item comes with what makes it worth telling. Start from that, not from the start of the conversation,
and don't retell who said what in order. To quote a member, write [[n]] with the line's number: it's replaced by
their exact words in quotation marks, so don't type quotation marks yourself. At most two quotes per piece. Use the
short names from the lines.

Reply in plain text, exactly in this shape:
{headline}=== item key
the piece
=== item key
the piece

Items:
{items}"""

PAIR = """Two things that could go in this week's recap for a group of friends. Which would they rather see?

A:
{a}

B:
{b}"""
PAIR_SCHEMA = {"type": "object", "properties": {"pick": {"type": "string", "enum": ["A", "B"]}}, "required": ["pick"]}

CUT_OFF = re.compile(r"[.!?)\u201d\"']\s*$")


# --- material -------------------------------------------------------------------------------------------------

def usable(c: dict) -> list[dict]:
    unsafe = set((c.get("screen") or {}).get("unsafe_lines") or [])
    return [l for l in c.get("lines", []) if l["n"] not in unsafe]


def numbered(lines: list[dict], lab: dict[str, str]) -> str:
    return "\n".join(f"[{l['n']}] {lab.get(l['author'], l['author'])}: {l['text']}" for l in lines)


def shown(c: dict, ns: list[int], lab: dict[str, str]) -> list[dict]:
    by_n = {l["n"]: l for l in usable(c)}
    return [{"id": by_n[n]["id"], "author": by_n[n]["author"], "label": lab.get(by_n[n]["author"], by_n[n]["author"]),
             "text": by_n[n]["text"]} for n in ns if n in by_n]


def check_item(c: dict, lab: dict[str, str]) -> dict:
    """What a generated sentence about `c` may contain: its values' numbers and those in its usable lines, its
    people (full names and labels), its usable lines as quotations."""
    people = [p for p in c["values"].get("people_names", []) + [c["values"].get("person", "")] if p]
    lines = usable(c)
    return {"values": {"v": c["values"], "line_text": [l["text"] for l in lines],
                       "people_names": people + [lab.get(p, p) for p in people]},
            "lines": [f"x: {l['text']}" for l in lines]}


def problems(text: str, c: dict, lab: dict[str, str], names: list[str]) -> list[str]:
    out = [p for p in W.verify(text, check_item(c, lab), names) if "words" not in p]
    if text and not CUT_OFF.search(text):
        out.append("looks cut off (no closing punctuation)")
    return out


# --- discovery ------------------------------------------------------------------------------------------------

async def discover_one(llm, c: dict, lab: dict[str, str], names: list[str], ground: bool = True) -> dict:
    v = c["values"]
    lines = usable(c)
    context = f"{v.get('messages')} messages, {v.get('people')} people, over {v.get('span_hours')} hours"
    out = await llm.json(DISCOVER.format(context=context, lines=numbered(lines, lab)), DISCOVER_SCHEMA, think=True,
                         max_tokens=6000, temperature=0.0)
    if not isinstance(out, dict):
        return {"failed": True}
    ns = {l["n"] for l in lines}
    d = {**out, "grounding": [n for n in out["grounding"] if n in ns], "exchange": [n for n in out["exchange"] if n in ns]}
    d["checks"] = problems(d["observation"], c, lab, names) if d["worth_including"] else []
    if ground and d["worth_including"] and d["observation"]:
        g = await llm.json(GROUNDED.format(sentence=d["observation"], lines=numbered(lines, lab)), GROUNDED_SCHEMA,
                           think=True, max_tokens=4000)
        d["grounded"] = g.get("verdict") if isinstance(g, dict) else "failed"
    d["usable"] = bool(d["worth_including"] and d["observation"] and not d["checks"] and d["grounding"]
                       and d.get("grounded") in ("supported", "partly"))
    return d


async def discover(llm, conn, root: Path, names: list[str], lab: dict[str, str]) -> dict:
    base = root / "baselines" / BASELINE
    store = root / "variants" / DISCOVERY
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    OI._write(store / "variant.json", json.dumps(meta(DISCOVERY, "Discovery over every publishable conversation "
                                                     "(not shown as a version).", llm.model, compare=False), indent=1))
    tally: dict = {}
    for week in weeks(base):
        issue = OI.load_issue(base, week)
        todo = [c for c in issue["candidates"] if c["kind"] == "incident" and (c["screen"] or {}).get("publishable")
                and usable(c)]
        found = await asyncio.gather(*(discover_one(llm, c, lab, names) for c in todo))
        for c, d in zip(todo, found):
            c["discovery"] = d
        issue["cards"], issue["text"] = [], {"headline": "", "sections": [], "closing": "", "headings": False}
        issue["provenance"] = {**issue["provenance"], "experiment": "observer_wrapped", "variant": DISCOVERY,
                               "model": llm.model, "code": code_version()}
        issue.pop("review_notes", None)
        await save(conn, store, base, issue)
        t = tally.setdefault("all", {})
        for d in found:
            for k in ("failed", "worth_including", "usable"):
                t[k] = t.get(k, 0) + bool(d.get(k))
            t[f"grounded_{d.get('grounded', 'none')}"] = t.get(f"grounded_{d.get('grounded', 'none')}", 0) + 1
            t["checks_failed"] = t.get("checks_failed", 0) + bool(d.get("checks"))
            t[f"strength_{d.get('strength')}"] = t.get(f"strength_{d.get('strength')}", 0) + 1
        t["conversations"] = t.get("conversations", 0) + len(todo)
    return tally


# --- cards ----------------------------------------------------------------------------------------------------

def fact_card(c: dict, lab: dict[str, str]) -> dict | None:
    """A card filled in from a fact's values: no generated text."""
    v, k = c["values"], c["kind"]
    L = lambda p: lab.get(p, p)
    line = [{"id": l["id"], "author": l["author"], "label": L(l["author"]), "text": l["text"]} for l in usable(c)]
    if k == "volume":
        return card("chart", c, f"{v['messages']:,} messages from {v['people_active']} people. Lately a usual week is "
                                f"about {v['median_8_weeks']:,}.", chart="days.png")
    if k == "clock":
        return card("chart", c, f"Busiest hour: {v['busiest_hour']}. Longest quiet stretch: "
                                f"{v['longest_silence_hours']:g} hours.", chart="clock.png")
    if k == "lore_new":
        return card("development", c, f"New this week: \u201c{v['term']}\u201d, {v['uses_this_week']} uses by "
                                      f"{v['people_this_week']} people.", lines=line[:1])
    if k == "lore_revived":
        return card("development", c, f"\u201c{v['term']}\u201d is back after {v['weeks_silent_before']} quiet weeks: "
                                      f"{v['uses_this_week']} uses.", lines=line[:1])
    if k in ("lore", "topic"):
        return card("statistic", c, f"\u201c{v['term']}\u201d came up {v['uses_this_week']} times, against about "
                                    f"{round(v['expected_uses'])} in a usual week.")
    if k == "lore_history":
        return card("comparison", c, f"\u201c{v['term']}\u201d first turned up on {v['first_observed']} "
                                     f"({L(v['first_observed_by'])}). {v['uses_ever']:,} uses since; the busiest week "
                                     f"was {v['peak_week']} with {v['peak_week_uses']}.")
    if k == "year_ago":
        return card("resurfaced", c, f"A year ago this week: {v['messages_then']:,} messages from {v['people_then']} "
                                     "people.", lines=line[:2])
    if k == "reactions" and line:
        return card("resurfaced", c, f"{v['reactors']} people reacted to this one.", lines=line[:1])
    if k == "milestone" and line:
        return card("statistic", c, f"Message number {v['nth_message_of_theirs']:,} from {L(v['person'])}.",
                    lines=line[:1])
    if k == "award":
        return card("statistic", c, f"Most messages between 2 and 5 in the morning: {L(v['person'])}, "
                                    f"{v['messages_02_to_05']}.")
    if k == "pairs":
        a, b = (v["people"] + ["", ""])[:2]
        return card("statistic", c, f"{L(a)} and {L(b)} replied to each other {v['replies_between_them']} times.")
    if k == "people" and line:
        return card("statistic", c, f"First message ever from {L(v['person'])}.", lines=line[:1])
    return None


def card(type_: str, c: dict, text: str = "", *, lines=(), chart: str = "", generated: bool = False) -> dict:
    return {"type": type_, "items": [c["key"]], "title": "", "text": text, "generated": generated,
            "lines": list(lines), "chart": chart, "ok": True, "problems": []}


def found_card(c: dict, lab: dict[str, str], setup_always: bool = True) -> dict:
    """A conversation as its discovery: the sentence, and the exchange when there is one."""
    d = c["discovery"]
    ex = shown(c, d["exchange"], lab)
    text = d["observation"] if setup_always or d["needs_setup"] or not ex else ""
    return card("exchange" if ex else d["format"] if d["format"] != "narrative" else "observation", c, text,
                lines=ex, generated=bool(text))


def ranked_finds(issue: dict) -> list[dict]:
    return sorted((c for c in issue["candidates"] if (c.get("discovery") or {}).get("usable")),
                  key=lambda c: (-c["discovery"]["strength"], -ED.incident_score(ED.Candidate(**{
                      k: v for k, v in c.items() if k in ED.Candidate.__dataclass_fields__}))))


def facts_pool(issue: dict, lab: dict[str, str]) -> list[tuple[dict, dict]]:
    """Publishable facts above the selection floor, as (candidate, card), best first."""
    out = []
    for c in sorted(issue["candidates"], key=lambda c: -c.get("interest", 0)):
        if c["kind"] == "incident" or (c["screen"] and not c["screen"].get("publishable")):
            continue
        if c["kind"] not in OI.LEDGER_KEYS and c.get("interest", 0) < ED.FLOOR:
            continue
        try:
            k = fact_card(c, lab)
        except KeyError:            # a fact of this kind with other fields (older builds): no caption for it
            k = None
        if k is not None:
            out.append((c, k))
    return out


async def prose(llm, pieces: list[tuple[dict, str]], lab, names, words: int, headline: bool) -> tuple[str, dict]:
    """Plain-text pieces for (candidate, its observation); returns (headline, key -> {text, ok, problems, quoted})."""
    task = (f"Write a short piece for each item below, up to about {words} words each, often fewer."
            if not headline else f"Write this week's recap as {len(pieces)} short stories, one per item below, up "
                                 f"to about {words} words each, often fewer.")
    items = "\n\n".join(f"key: {c['key']}\nwhat makes it worth telling: {obs}\npeople: "
                        f"{', '.join(lab.get(p, p) for p in c['values'].get('people_names', []))}\nlines:\n"
                        f"{numbered(usable(c), lab)}" for c, obs in pieces)
    info: dict = {}
    raw = await llm.text(PROSE.format(style=STY.STYLE, task=task, items=items,
                                      headline="HEADLINE: at most 10 words\n" if headline else ""),
                         think=True, max_tokens=16000, temperature=TEMPERATURE, info=info)
    head = (re.search(r"^HEADLINE:\s*(.+)$", raw, re.M) or [None, ""])[1].strip()
    out = {}
    for m in re.finditer(r"^===\s*(\S+)\s*\n(.*?)(?=^===|\Z)", raw, re.M | re.S):
        key, body = m[1], m[2].strip()
        c = next((c for c, _ in pieces if c["key"] == key), None)
        if c is None:
            continue
        by_n = {l["n"]: l for l in usable(c)}
        refs = [int(n) for n in re.findall(r"\[\[(\d+)\]\]", body)]
        bad = [n for n in refs if n not in by_n]
        body = re.sub(r"\[\[(\d+)\]\]", lambda x: f"\u201c{by_n[int(x[1])]['text']}\u201d" if int(x[1]) in by_n
                      else "", body)
        ps = problems(body, c, lab, names) + [f"quotes a line it may not ({len(bad)})"] * bool(bad)
        out[key] = {"text": body, "ok": not ps, "problems": [ps] if ps else [], "quoted": len(refs)}
    if head and [p for p in problems(head + ".", {"values": {}, "lines": []}, lab, names)]:
        head = ""
    return head, {"pieces": out, "finish": info.get("finish")}


async def pairwise(llm, pool: list[tuple[dict, dict]]) -> list[float]:
    """Win rate of each (candidate, card) in round-robin comparisons, both orders (position bias cancels)."""
    md = [CD.card_md(k) for _, k in pool]
    wins = [0] * len(pool)
    pairs = [(i, j) for i, j in itertools.permutations(range(len(pool)), 2)]

    async def one(i: int, j: int) -> None:
        out = await llm.json(PAIR.format(a=md[i], b=md[j]), PAIR_SCHEMA, think=False, max_tokens=20)
        if isinstance(out, dict):
            wins[i if out.get("pick") == "A" else j] += 1
    await asyncio.gather(*(one(i, j) for i, j in pairs))
    return [w / max(1, 2 * (len(pool) - 1)) for w in wins]


async def approach(name: str, llm, issue: dict, lab, names) -> tuple[str, list[dict], dict]:
    """(headline, cards, notes) for one week."""
    notes: dict = {}
    if name == "wrapped-a-minimal":
        cards = []
        for c in sorted((c for c in issue["candidates"] if c["selected"]), key=lambda c: -c["score"]):
            if c["kind"] == "incident":
                if (c.get("discovery") or {}).get("usable"):
                    cards.append(found_card(c, lab))
                else:
                    notes["dropped_no_observation"] = notes.get("dropped_no_observation", 0) + 1
            elif c["kind"] != "clock" and (k := next((k for x, k in facts_pool(issue, lab) if x is c), None)):
                cards.append(k)
        return "", sorted(cards, key=lambda k: k["type"] != "chart"), notes
    finds, facts = ranked_finds(issue), facts_pool(issue, lab)
    if name == "wrapped-b-discovery":
        chosen = [c for c in finds if c["discovery"]["strength"] >= 2][:4]
        narr = [(c, c["discovery"]["observation"]) for c in chosen if c["discovery"]["format"] == "narrative"]
        written = (await prose(llm, narr, lab, names, 60, False))[1] if narr else {"pieces": {}}
        cards = []
        for c in chosen:
            w = written["pieces"].get(c["key"])
            if c["discovery"]["format"] == "narrative" and w and w["ok"]:
                cards.append(card("narrative", c, w["text"], generated=True))
            else:
                cards.append(found_card(c, lab, setup_always=False))
        wanted, have = ["chart", "comparison", "development", "resurfaced", "statistic"], set()
        for c, k in facts:
            if k["type"] in wanted and k["type"] not in have and c["kind"] != "clock":
                have.add(k["type"])
                cards.append(k)
        order = {"chart": 0, "exchange": 1, "observation": 1, "distinction": 1, "narrative": 1}
        return "", sorted(cards, key=lambda k: order.get(k["type"], 2)), {"narratives": len(narr)}
    if name == "wrapped-c-editorial":
        top = [c for c in finds if c["discovery"]["strength"] == 3][:3] or finds[:2]
        top = top if len(top) >= 2 else finds[:2]
        head, written = await prose(llm, [(c, c["discovery"]["observation"]) for c in top], lab, names, 120, True)
        cards = []
        for c in top:
            w = written["pieces"].get(c["key"])
            if not w:
                notes["missing"] = notes.get("missing", 0) + 1
                continue
            k = card("narrative", c, w["text"], generated=True)
            k.update(ok=w["ok"], problems=w["problems"])
            if w["quoted"] < 2 and c["discovery"]["exchange"]:
                k["lines"] = shown(c, c["discovery"]["exchange"], lab)
            cards.append(k)
        vol = next((k for c, k in facts if c["kind"] == "volume"), None)
        return head, cards + ([vol] if vol else []), {"finish": written["finish"]}
    if name == "wrapped-d-ranked":
        pool = [(c, found_card(c, lab)) for c in finds] + [(c, k) for c, k in facts if c["kind"] != "clock"]
        pool.sort(key=lambda x: -(x[0]["discovery"]["strength"] / 3 if x[0]["kind"] == "incident"
                                  else x[0].get("interest", 0)))
        pool = pool[:POOL_D]
        rates = await pairwise(llm, pool)
        keep = [(r, c, k) for r, (c, k) in zip(rates, pool) if r >= 0.5]
        keep.sort(key=lambda x: -x[0])
        notes["win_rates"] = sorted((round(r, 2) for r in rates), reverse=True)
        return "", [k for _, _, k in keep[:7]], notes
    raise ValueError(name)


APPROACHES = {
    "wrapped-a-minimal": "A. Minimal: the first drafts' selection, as observations, exchanges and captioned facts.",
    "wrapped-b-discovery": "B. Discovery-driven: selection from discovery, a format per card, short narratives.",
    "wrapped-c-editorial": "C. Casual editorial: two or three stories written from their observation.",
    "wrapped-d-ranked": "D. Ranked: pairwise comparisons pick what goes in and how long the issue is.",
}


async def build(llm, conn, root: Path, names: list[str], lab: dict[str, str], wanted: list[str]) -> list[dict]:
    src = root / "variants" / DISCOVERY
    base = root / "baselines" / BASELINE

    async def chain(name: str) -> dict:
        store = root / "variants" / name
        store.mkdir(mode=0o700, parents=True, exist_ok=True)
        OI._write(store / "variant.json", json.dumps(meta(name, APPROACHES[name], llm.model), indent=1))
        tally = {"variant": name, "cards": 0, "failed_cards": 0, "generated_words": 0, "words": 0}
        for week in weeks(src):
            issue = OI.load_issue(src, week)
            head, cards, notes = await approach(name, llm, issue, lab, names)
            issue["text"] = {"headline": head, "sections": [], "closing": "", "headings": False}
            issue["cards"], issue["layout_notes"] = cards, notes
            issue["provenance"] = {**issue["provenance"], "variant": name, "input": CP.fingerprint(issue)}
            await save(conn, store, base, issue)
            tally["cards"] += len(cards)
            tally["failed_cards"] += sum(not k["ok"] for k in cards)
            tally["generated_words"] += CD.generated_words(cards)
            tally["words"] += CD.words(cards)
        return tally
    return list(await asyncio.gather(*(chain(n) for n in wanted)))


# --- plumbing -------------------------------------------------------------------------------------------------

def weeks(store: Path) -> list[str]:
    return sorted(p.name for p in store.iterdir() if (p / "issue.json").exists())


def meta(name: str, description: str, model: str, compare: bool | str = "formats") -> dict:
    return {"name": name, "compare": compare, "description": description, "from_baseline": BASELINE,
            "model": model, "temperature": TEMPERATURE, "code": code_version(), "seed": None,
            "prompt_sha": hashlib.sha256((DISCOVER + GROUNDED + PROSE + PAIR + STY.STYLE).encode()).hexdigest()[:12],
            "created": datetime.now(UTC).isoformat(timespec="seconds")}


async def save(conn, store: Path, base: Path, issue: dict) -> None:
    d = store / issue["week"]
    d.mkdir(mode=0o700, exist_ok=True)
    for png in (base / issue["week"]).glob("*.png"):
        OI._write(d / png.name, png.read_bytes())
    await OI.refresh(conn, store, issue)


async def main(cmd: str, args: list[str]) -> None:
    root = Path(os.environ["OBSERVER_DIR"]).expanduser()
    model = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn, \
            LLM(os.environ["LLM_ENDPOINT"], model, concurrency=8) as llm:
        await OI.refresh_all(conn, root)            # privacy first
        names = sorted(n for (n,) in await (await conn.execute("SELECT display_name FROM v_members")).fetchall())
        lab = CD.labels(names)
        names = sorted(set(names) | set(lab.values()))   # a short label names someone as much as the full name
        if cmd == "discover":
            print(json.dumps(await discover(llm, conn, root, names, lab)))
        elif cmd == "build":
            for t in await build(llm, conn, root, names, lab, args or list(APPROACHES)):
                print(" ".join(f"{k}={v}" for k, v in t.items()))
        print("llm", llm.usage.as_dict())


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("discover", "build"):
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1], sys.argv[2:]))
