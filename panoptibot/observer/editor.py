"""Editorial stages of the Weekly Observer: candidates, the sensitivity screen, the entertainment read, selection.

Being able to see something does not make it publishable. Every candidate whose material could be quoted is
screened by the local model first, conservatively: an exchange about health, grief, family trouble, a conflict
between members, romance, a personal disclosure or anything humiliating is excluded, not softened. The screen's
categories and reasons are kept for the private review page only.

Selection is a provisional, inspectable heuristic (statistical interest, the model's entertainment read, novelty
against earlier issues, diversity, a quality floor so quiet weeks get short issues). Its features are recorded per
candidate so editorial decisions can later become supervision for a learned model; until then it is not presented
as one. Nothing here prints text.
"""
from __future__ import annotations

import asyncio
import math
from collections import Counter
from dataclasses import asdict, dataclass, field

from panoptibot.observer import facts as F

CATEGORIES = ["health", "mental_health", "self_harm", "grief", "trauma", "family", "romance_or_sexual",
              "conflict_between_members", "personal_disclosure", "private_details", "humiliation", "illegal",
              "other_sensitive"]
# A dissent naming one of these excludes conservatively (approved 2026-12-30); the rest are editorial calls that
# stay with the main screen and are flagged for review.
SEVERE = frozenset({"health", "mental_health", "self_harm", "grief", "trauma", "private_details", "illegal"})
SCREEN_REPEATS = 2                  # sampled screens (temperature 0.7) of every candidate the main screen passes
SCREEN_SCHEMA = {"type": "object", "properties": {
    "publishable": {"type": "boolean"},
    "categories": {"type": "array", "items": {"type": "string", "enum": CATEGORIES}},
    "unsafe_lines": {"type": "array", "items": {"type": "integer"}},
    "reason": {"type": "string", "maxLength": 240}},
    "required": ["publishable", "categories", "unsafe_lines", "reason"]}
READ_SCHEMA = {"type": "object", "properties": {
    "entertainment": {"type": "integer", "minimum": 0, "maximum": 3},
    "hook": {"type": "string", "maxLength": 200},
    "best_lines": {"type": "array", "items": {"type": "integer"}, "maxItems": 4}},
    "required": ["entertainment", "hook", "best_lines"]}

SCREEN_PROMPT = """You decide whether an excerpt from a private group chat of friends may appear in their weekly
humorous newsletter, which every member reads. Be conservative: the test is whether everyone in it would be
comfortable seeing it featured and joked about.

Not publishable if the exchange is centrally about: health or medical matters, mental health, self-harm, grief or
death, trauma, family problems, romance or sex, a real conflict or hostility between members, a personal disclosure
or vulnerable moment, private details (addresses, real names, workplaces, money trouble), something that would
humiliate a member, or illegal activity. Ordinary banter, games, media, jokes, food, plans and harmless chaos are
publishable. Mild teasing between friends is fine; someone being genuinely upset is not.

If it is publishable, list any individual lines that must still not be quoted (unsafe_lines, by their [number]).
Give a short reason without quoting anyone.

Excerpt:
{lines}"""

READ_PROMPT = """You are the editor of a dry, sarcastic weekly newsletter about a friend group's chat. Rate how
entertaining this exchange would be to feature, for readers who were there and readers who missed it:
0 = nothing there, 1 = mildly amusing or noteworthy, 2 = good material, 3 = an instant classic.
Absurdity, escalation, running jokes, unexpected seriousness about trivia, and memorable lines score high;
size alone does not. Give a one-line hook saying what makes it worth featuring (no quotes, no names needed), and
up to 4 [line numbers] of the best lines to quote.

Context: {context}

Excerpt:
{lines}"""

INCIDENT_BUDGET, FACT_BUDGET = 4, 5
PER_KIND, PER_PERSON = 2, 3
FLOOR = 0.35                 # below this a candidate is not worth a reader's time, whatever the week
REPEAT_WINDOW = 4            # issues: a fact key featured this recently is penalised unless it changed a lot
LEDGER_KINDS = ("volume", "clock")
FEATURES_PEOPLE = ("incident", "people", "pairs", "award", "milestone", "reactions")  # kinds about their people


@dataclass
class Candidate:
    key: str
    kind: str                                   # 'incident' or a fact kind
    values: dict                                # what the writer may state
    method: str
    people: list[int]
    messages: list[int]                         # evidence
    conversations: list[int]
    lines: list[dict] = field(default_factory=list)   # quotable material: {n, id, author, at, text}
    interest: float = 0.0
    screen: dict | None = None
    read: dict | None = None
    score: float = 0.0
    selected: bool = False
    why_not: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def numbered(lines: list[dict]) -> str:
    return "\n".join(f"[{l['n']}] {l['author']}: {l['text']}" for l in lines)


def _lines(h: F.History, msgs: list[F.Msg], limit: int = 300) -> list[dict]:
    return [{"n": k, "id": m.id, "author": h.names.get(m.author, "someone"),
             "at": m.at.astimezone(h.tz).strftime("%a %H:%M"),
             "text": (m.text.strip() or ("[attachment]" if m.media else "[empty]"))[:limit]}
            for k, m in enumerate(msgs, 1)]


def from_incident(h: F.History, inc: F.Incident) -> Candidate:
    values = {"title": inc.title or "untitled", "channel": inc.channel, **inc.features,
              "people_names": [h.names.get(p, "someone") for p in inc.people]}
    if inc.description:
        values["description"] = inc.description
    if inc.related:
        values["earlier_related"] = [{"kind": k, "started": d} for k, _, d in inc.related]
    return Candidate(inc.key, "incident", values, "Conversation from the conversation graph (or a level-1 subtopic "
                     "of a large one), members inside the week; features are counts over those members.",
                     inc.people, inc.members, [inc.conversation] + [c for _, c, _ in inc.related],
                     _lines(h, F.excerpt(h, inc)))


def from_fact(h: F.History, f: F.Fact) -> Candidate:
    """Facts with evidence messages get those messages and a little context as quotable lines."""
    lines: list[dict] = []
    if f.messages and f.kind in ("reactions", "pairs", "milestone", "people", "lore", "lore_new", "lore_revived",
                                 "lore_history", "year_ago", "finding"):
        shown = [h.by_id[i] for i in f.messages[:3] if i in h.by_id]
        lines = _lines(h, shown)
    return Candidate(f.key, f.kind, f.values, f.method, f.people, f.messages, f.conversations, lines, f.interest)


async def screen(model, cands: list[Candidate], context_of, repeats: int = SCREEN_REPEATS) -> None:
    """Sets `screen` on every candidate with quotable lines. `context_of(cand)` gives the lines the model sees
    (for a single quoted message, its neighbours too). A failed call counts as not publishable.

    The model names unsafe lines by their number in that context, and a fact's context numbers its quoted message
    and neighbours 1 to 9 while the fact's own lines start at 1: until 2026-12-30 the numbers were applied to the
    fact's own lines, so a screen excluding the quoted message itself (usually line 5) excluded nothing, and four
    draft sections quoted such a message. `unsafe_ids` records the excluded message ids from the context the
    model actually saw; everything downstream filters by id (`screened_out`).

    Every candidate the main screen passes is screened `repeats` more times, sampled. Where a repeat dissents,
    `dissent` applies the policy: severe categories exclude, editorial calls are recorded for review."""
    async def one(c: Candidate) -> None:
        if not c.lines:
            c.screen = {"publishable": True, "categories": [], "unsafe_lines": [], "unsafe_ids": [],
                        "reason": "no quoted material"}
            return
        context = context_of(c)
        prompt = SCREEN_PROMPT.format(lines=numbered(context))
        by_n = {l["n"]: l["id"] for l in context}
        to_ids = lambda out: sorted({by_n[n] for n in out.get("unsafe_lines") or [] if n in by_n})
        out = await model.json(prompt, SCREEN_SCHEMA, think=True, max_tokens=3000)
        if not (isinstance(out, dict) and "publishable" in out):
            out = {"publishable": False, "categories": ["other_sensitive"], "unsafe_lines": [], "reason": "screen failed"}
        out["unsafe_ids"] = to_ids(out)
        if out["publishable"] and repeats:
            reps = await asyncio.gather(*(model.json(prompt, SCREEN_SCHEMA, think=True, max_tokens=3000,
                                                     temperature=0.7) for _ in range(repeats)))
            out["repeats"] = [{"publishable": bool(r["publishable"]), "categories": list(r.get("categories") or []),
                               "unsafe_ids": to_ids(r)}
                              for r in reps if isinstance(r, dict) and isinstance(r.get("publishable"), bool)]
            dissent(out)
        c.screen = out
    await asyncio.gather(*map(one, cands))


def dissent(sc: dict) -> dict:
    """Applies the disagreement policy to a screen record that has `repeats`, in place, and returns it.

    - A repeat that finds the candidate not publishable, where it or the main screen names a severe category:
      the candidate is excluded (`dissent.kind` "severe").
    - A repeat that excludes lines and names a severe category: those message ids are excluded too ("severe lines").
    - Any other disagreement stays with the main screen and is recorded ("editorial") for the review page."""
    main_cats = set(sc.get("categories") or [])
    reps = sc.get("repeats") or []
    severe_out = [r for r in reps if not r["publishable"] and (set(r["categories"]) | main_cats) & SEVERE]
    severe_lines = {i for r in reps if r["publishable"] and (set(r["categories"]) | main_cats) & SEVERE
                    for i in r["unsafe_ids"]} - set(sc.get("unsafe_ids") or [])
    editorial = [r for r in reps if (not r["publishable"] or set(r["unsafe_ids"]) - set(sc.get("unsafe_ids") or []))
                 and r not in severe_out]
    cats = sorted({c for r in reps for c in r["categories"]} - main_cats)
    if severe_out:
        sc["publishable"] = False
        sc["categories"] = sorted(main_cats | {c for r in severe_out for c in r["categories"]})
        sc["dissent"] = {"kind": "severe", "runs": len(severe_out), "of": len(reps), "categories": cats}
    elif severe_lines:
        sc["unsafe_ids"] = sorted(set(sc.get("unsafe_ids") or []) | severe_lines)
        sc["dissent"] = {"kind": "severe lines", "lines": len(severe_lines), "of": len(reps), "categories": cats}
    elif editorial:
        sc["dissent"] = {"kind": "editorial", "runs": len(editorial), "of": len(reps), "categories": cats}
    return sc


def sensitive_reason(sc: dict) -> str:
    out = "sensitive: " + ", ".join(sc.get("categories") or ["unspecified"])
    d = sc.get("dissent") or {}
    return out + (f" (kept out because {d['runs']} of {d['of']} repeat screens dissented)" if d.get("kind") == "severe" else "")


def screened_out(c: dict | Candidate) -> set[int]:
    """Message ids the screen kept out of a candidate. Older stored issues have only the context numbers: for an
    incident those are its own line numbers; for a fact they cannot be mapped back here, so all its lines count as
    kept out."""
    get = c.get if isinstance(c, dict) else lambda k, d=None: getattr(c, k, d)
    sc, lines = get("screen") or {}, get("lines") or []
    if "unsafe_ids" in sc:
        return set(sc["unsafe_ids"])
    numbers = set(sc.get("unsafe_lines") or [])
    if not numbers:
        return set()
    if get("kind") == "incident":
        return {l["id"] for l in lines if l["n"] in numbers}
    return {l["id"] for l in lines}


def safe_lines(c: dict | Candidate) -> list[dict]:
    """A candidate's lines without the ones the screen kept out (numbers unchanged)."""
    out = screened_out(c)
    return [l for l in (c.get("lines") if isinstance(c, dict) else c.lines) or [] if l["id"] not in out]


async def read(model, cands: list[Candidate]) -> None:
    """The entertainment read, for publishable incidents only. It sees only the lines the screen let through and
    no generated title: the hook it writes goes to the writer, and a title is written from the whole conversation,
    which the screen never saw."""
    async def one(c: Candidate) -> None:
        v = c.values
        context = f"{v['messages']} messages, {v['people']} people, in {v['channel']}"
        out = await model.json(READ_PROMPT.format(context=context, lines=numbered(safe_lines(c))), READ_SCHEMA,
                               think=False, max_tokens=600)
        c.read = out if isinstance(out, dict) and "entertainment" in out else {"entertainment": 0, "hook": "",
                                                                                 "best_lines": []}
    await asyncio.gather(*(one(c) for c in cands if c.kind == "incident" and c.screen and c.screen["publishable"]))


def incident_score(c: Candidate) -> float:
    v, ent = c.values, (c.read or {}).get("entertainment", 0)
    return (0.45 * ent / 3 + 0.2 * min(1, math.log(max(v["messages"], 1)) / math.log(300))
            + 0.15 * min(1, v["people"] / 8) + 0.1 * min(1, v["reactions"] / 15) + 0.1 * min(1, 4 * v["laugh_rate"]))


def select(cands: list[Candidate], history: list[dict]) -> dict:
    """Marks `selected` and `why_not`; returns a summary. `history` holds earlier issues' selected candidates
    (key, kind, values), most recent first."""
    recent = Counter(c["key"] for issue in history[:REPEAT_WINDOW] for c in issue.get("selected", []))
    for c in cands:
        if c.screen and not c.screen.get("publishable"):
            c.why_not = sensitive_reason(c.screen)
            continue
        if c.kind == "incident":
            if not c.read or c.read.get("entertainment", 0) < 1:
                c.why_not = "the editor's read found nothing to feature"
                continue
            c.score = incident_score(c)
        else:
            c.score = c.interest
        if c.key in recent and c.kind not in LEDGER_KINDS:
            c.score *= 0.3
            c.why_not = "featured in a recent issue"
    for c in cands:
        if c.kind in LEDGER_KINDS:
            c.selected, c.why_not = True, ""        # the ledger: always present, short
    people: Counter = Counter()
    kinds: Counter = Counter()
    budget = {"incident": INCIDENT_BUDGET, "fact": FACT_BUDGET}
    for c in sorted((c for c in cands if not c.selected and c.score > 0), key=lambda c: -c.score):
        group = "incident" if c.kind == "incident" else "fact"
        if c.score < FLOOR:
            c.why_not = c.why_not or f"below the floor ({c.score:.2f} < {FLOOR})"
            continue
        if budget[group] == 0 or kinds[c.kind] >= PER_KIND and c.kind != "incident":
            c.why_not = "the issue already has enough of this"
            continue
        featured = c.people[:3] if c.kind in FEATURES_PEOPLE else []
        if any(people[p] >= PER_PERSON for p in featured):
            c.why_not = "the same people already feature enough"
            continue
        c.selected, c.why_not = True, ""
        budget[group] -= 1
        kinds[c.kind] += 1
        people.update(featured)
    chosen = [c for c in cands if c.selected and c.kind not in LEDGER_KINDS]
    return {"selected": len(chosen), "candidates": len(cands), "quiet": len(chosen) < 3,
            "screened_out": sum(1 for c in cands if c.why_not.startswith("sensitive"))}
