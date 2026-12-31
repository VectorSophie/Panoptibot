"""Building, storing and reviewing Weekly Observer issues (private drafts).

Issues live as files in a private directory on the GPU host (OBSERVER_DIR, created 0700, files 0600): issue.json
with every candidate, verdict, score and section; the charts; review.html; discord.md. Nothing is posted anywhere:
`approve` only records an editor's approval, and publishing needs its own authorisation.

Privacy follows the source. Before every render, review action and approval, the evidence messages of each section
are checked against v_messages; a section whose evidence was deleted, withheld or left scope is withdrawn (its text
cleared), and candidates are pruned the same way. `refresh_all` does this for every stored issue.
"""
from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg

from panoptibot.analysis.store import code_version
from panoptibot.observer import cards as CD
from panoptibot.observer import editor as ED
from panoptibot.observer import facts as F
from panoptibot.observer import findings as FD
from panoptibot.observer import lore as L
from panoptibot.observer import render as RD
from panoptibot.observer import writer as W

LEDGER_KEYS = ("volume", "clock")


def _dir(root: Path, label: str) -> Path:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    d = root / label
    d.mkdir(mode=0o700, exist_ok=True)
    return d


def _write(path: Path, data: bytes | str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data.encode() if isinstance(data, str) else data)


def load_issue(root: Path, label: str) -> dict:
    return json.loads((root / label / "issue.json").read_text())


def history(root: Path, before: str) -> list[dict]:
    """Earlier issues, most recent first (by label, so retrospective builds see only earlier weeks)."""
    if not root.exists():
        return []
    labels = sorted((p.name for p in root.iterdir() if (p / "issue.json").exists() and p.name < before), reverse=True)
    return [load_issue(root, l) for l in labels]


def context_of(h: F.History):
    """Lines the screen sees: an incident's excerpt, or each quoted message with its four neighbours either side."""
    def f(c: ED.Candidate) -> list[dict]:
        if c.kind == "incident":
            return c.lines
        shown = []
        for line in c.lines:
            m = h.by_id.get(line["id"])
            if m is None:
                continue
            k = h.pos[m.id]
            near = [x for x in h.msgs[max(0, k - 12):k + 13] if x.channel == m.channel]
            j = next(i for i, x in enumerate(near) if x.id == m.id)
            shown += near[max(0, j - 4):j + 5]
        return ED._lines(h, list({x.id: x for x in shown}.values())) or c.lines
    return f


async def build(conn: psycopg.AsyncConnection, model, label: str, tz: ZoneInfo, root: Path,
                layout: str = "minimal", findings: tuple[str, ...] = FD.PUBLISHABLE) -> dict:
    """One week's private draft. `layout` "minimal" (the default since 2026-12-30: cards, minimal.py) or
    "sections" (the first drafts' prose, kept for comparison). `findings`: the discovery families (findings.py)
    offered as candidates in the minimal layout; () for none."""
    t0 = time.monotonic()
    timings = {}
    wk = F.week(label, tz)
    if wk.end > datetime.now(UTC):      # the original W52 was built six hours early and missed 631 messages
        raise ValueError(f"{label} has not ended yet ({wk.end:%Y-%m-%d %H:%M %Z})")
    h = await F.load(conn, tz)
    week_start = lambda at: (at.astimezone(tz) - timedelta(days=at.astimezone(tz).weekday())).date()
    names = frozenset(p.lower() for n in h.names.values() for p in n.split() if len(p) >= 3)
    counts = L.count(((m.id, m.author, m.at, m.text) for m in h.msgs), week_start, names)
    periods = {p: k for k, p in enumerate(counts.periods)}
    focal_of = lambda w: periods.get(w.start.date())
    focal = focal_of(wk)
    if focal is None:
        raise ValueError(f"no messages in {label}")
    timings["load_and_count"] = round(time.monotonic() - t0, 1)

    facts = F.weekly(h, wk, counts, focal, focal_of)
    if layout == "minimal" and findings:
        facts += FD.for_week(h, wk, names, counts, lambda at: periods[week_start(at)], findings)
        timings["findings"] = round(time.monotonic() - t0, 1)
    incidents = await F.incidents(conn, h, wk)
    cands = [ED.from_fact(h, f) for f in facts] + [ED.from_incident(h, i) for i in incidents]
    timings["candidates"] = round(time.monotonic() - t0, 1)
    await ED.screen(model, cands, context_of(h))
    timings["screen"] = round(time.monotonic() - t0, 1)
    if layout == "minimal":
        return await _build_minimal(conn, model, label, tz, root, h, wk, counts, focal, cands, timings, t0)
    await ED.read(model, cands)
    timings["read"] = round(time.monotonic() - t0, 1)
    past = history(root, label)
    summary = ED.select(cands, past)

    ledger = {k: v for c in cands if c.key in LEDGER_KEYS for k, v in c.values.items()}
    items = [{"key": "ledger", "kind": "ledger", "values": ledger, "lines": []}]
    items += [W.item_for_prompt(c.as_dict()) for c in sorted(
        (c for c in cands if c.selected and c.key not in LEDGER_KEYS), key=lambda c: -c.score)]
    earlier = [i["text"]["sections"][0]["body"][:200] for i in past if i["text"].get("sections")]
    text = await W.write(model, label, items, earlier, sorted(h.names.values()),
                         [i["text"].get("headline", "") for i in past if i["text"].get("headline")])
    timings["write"] = round(time.monotonic() - t0, 1)

    lore_keys = [c.key for c in cands if c.selected and c.kind.startswith("lore")]
    png = RD.charts(h, wk, counts, focal, [k.split(":", 1)[1] for k in lore_keys][:4])
    covered = await (await conn.execute(
        "SELECT count(*) FILTER (WHERE a.message_id IS NOT NULL), count(*) FROM v_messages m"
        " LEFT JOIN analysis.assignments a ON a.message_id = m.id WHERE m.created_at >= %s AND m.created_at < %s",
        (wk.start, wk.end))).fetchone()
    issue = {
        "week": label, "range": f"{wk.start:%a %d %b %Y} to {wk.end:%a %d %b %Y} ({tz.key})", "status": "draft",
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "summary": summary, "ledger": ledger, "text": text, "first_term_key": lore_keys[0] if lore_keys else None,
        "candidates": [c.as_dict() for c in cands],
        "selected": [{"key": c.key, "kind": c.kind, "values": c.values} for c in cands if c.selected],
        "coverage": (f"{covered[0]} of {covered[1]} messages of the week are in the conversation graph. History on "
                     f"record starts {counts.periods[0]:%d %b %Y}; 'first observed' means the earliest visible use. "
                     "Deleted, withheld and opted-out messages are never counted."),
        "provenance": {"model": model.model, "prompt_sha": W.prompt_sha(), "code": code_version(),
                       "seconds": timings, "usage": model.usage.as_dict(),
                       "parameters": {"floor": ED.FLOOR, "budgets": [ED.INCIDENT_BUDGET, ED.FACT_BUDGET],
                                      "repeat_window": ED.REPEAT_WINDOW, "prior_tokens": L.PRIOR_TOKENS}},
        "log": [],
    }
    d = _dir(root, label)
    for name, data in png.items():
        _write(d / name, data)
    await refresh(conn, root, issue)
    return issue


async def _coverage(conn, wk: F.Week, counts: L.Counts) -> str:
    covered = await (await conn.execute(
        "SELECT count(*) FILTER (WHERE a.message_id IS NOT NULL), count(*) FROM v_messages m"
        " LEFT JOIN analysis.assignments a ON a.message_id = m.id WHERE m.created_at >= %s AND m.created_at < %s",
        (wk.start, wk.end))).fetchone()
    return (f"{covered[0]} of {covered[1]} messages of the week are in the conversation graph. History on "
            f"record starts {counts.periods[0]:%d %b %Y}; 'first observed' means the earliest visible use. "
            "Deleted, withheld and opted-out messages are never counted.")


async def _build_minimal(conn, model, label, tz, root, h, wk, counts, focal, cands, timings, t0) -> dict:
    from panoptibot.observer import minimal as MN
    past = [i for i in history(root, label) if not i.get("contaminated")]
    recent = {c["key"] for issue in past[:ED.REPEAT_WINDOW] for c in issue.get("selected", [])}
    cdicts = [c.as_dict() for c in cands]
    out = await MN.layout(model, cdicts, h, root, label, recent, sorted(h.names.values()))
    timings["layout"] = round(time.monotonic() - t0, 1)
    chosen = [c for c in cdicts if c["selected"]]
    lore_keys = [c["key"] for c in chosen if c["kind"].startswith("lore")]
    png = RD.charts(h, wk, counts, focal, [k.split(":", 1)[1] for k in lore_keys][:4])
    issue = {
        "week": label, "range": f"{wk.start:%a %d %b %Y} to {wk.end:%a %d %b %Y} ({tz.key})", "status": "draft",
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"), "layout": "minimal",
        "summary": {"selected": len(chosen) - sum(c["key"] == "volume" for c in chosen), "candidates": len(cdicts),
                    "quiet": out["notes"]["conversations_chosen"] == 0,
                    "screened_out": sum(1 for c in cdicts if c["screen"] and not c["screen"].get("publishable"))},
        "ledger": {k: v for c in cdicts if c["key"] in LEDGER_KEYS for k, v in c["values"].items()},
        "text": {"headline": "", "sections": [], "closing": "", "headings": False},
        "cards": out["cards"], "layout_notes": out["notes"], "first_term_key": lore_keys[0] if lore_keys else None,
        "candidates": cdicts,
        "selected": [{"key": c["key"], "kind": c["kind"], "values": c["values"]} for c in chosen],
        "coverage": await _coverage(conn, wk, counts),
        "provenance": {"model": model.model, "prompt_sha": MN.PROMPT_SHA, "code": code_version(),
                       "seconds": timings, "usage": model.usage.as_dict(),
                       "parameters": {"floor": ED.FLOOR, "repeat_window": ED.REPEAT_WINDOW,
                                      "rule": out["notes"]["rule"], "prior_tokens": L.PRIOR_TOKENS}},
        "log": [],
    }
    for c in issue["candidates"]:            # the review page's tables read these
        c.setdefault("score", c.get("interest", 0.0))
    d = _dir(root, label)
    for name, data in png.items():
        _write(d / name, data)
    await refresh(conn, root, issue)
    return issue


async def visible(conn: psycopg.AsyncConnection, ids: list[int]) -> set[int]:
    return {r[0] for r in await (await conn.execute("SELECT id FROM v_messages WHERE id = ANY(%s)", (ids,))).fetchall()}


async def refresh(conn: psycopg.AsyncConnection, root: Path, issue: dict) -> dict:
    """Privacy check, then save and render. A section or candidate whose evidence left the views is withdrawn."""
    ids = sorted({i for c in issue["candidates"] for i in c["messages"] + [l["id"] for l in c["lines"]]}
                 | {l["id"] for card in issue.get("cards", []) for l in card.get("lines", [])})
    seen = await visible(conn, ids)
    gone = set(ids) - seen
    for card in issue.get("cards", []):          # card layouts (experiments): a line whose message left goes too
        card["lines"] = [l for l in card.get("lines", []) if l["id"] in seen]
    if gone:
        withdrawn = {c["key"] for c in issue["candidates"] if gone & set(c["messages"] + [l["id"] for l in c["lines"]])}
        for c in issue["candidates"]:
            c["lines"] = [l for l in c["lines"] if l["id"] in seen]
            c["messages"] = [m for m in c["messages"] if m in seen]
            if c["key"] in withdrawn:
                c["selected"], c["why_not"] = False, "evidence withdrawn (deleted, opted out or out of scope)"
                c["values"] = {k: v for k, v in c["values"].items() if k not in ("title", "description")}
                c["read"] = None
                c.pop("discovery", None)             # experiments' generated observation about it
                if c["screen"]:
                    c["screen"]["reason"] = ""
        for s in issue["text"]["sections"]:     # a paragraph may draw on several items (style variants)
            if withdrawn & set(s.get("items") or [s["item"]]):
                s.update(heading="", body="", ok=False, withdrawn=True)
        for card in issue.get("cards", []):
            if withdrawn & set(card.get("items", [])):
                card.update(title="", text="", lines=[], ok=False, withdrawn=True)
        issue["selected"] = [x for x in issue["selected"] if x["key"] not in withdrawn]
        for n in issue.get("review_notes", []):        # a note may describe the withdrawn material
            for part in ("sections", "screen", "left_out"):
                n[part] = {k: v for k, v in n.get(part, {}).items() if k not in withdrawn}
        issue["log"].append(f"{_now()} withdrew {len(withdrawn)} items whose evidence left the views")
        if issue["status"] == "approved":
            issue["status"] = "draft"
    # a rebuild (for example a seam of the historical expansion) may retire a conversation an item names: record its
    # successors from lineage, keeping the key, so review notes stay attached
    convs = sorted({c["conversations"][0] for c in issue["candidates"] if c["kind"] == "incident" and c["conversations"]})
    if convs:
        moved = dict(await (await conn.execute(
            "SELECT l.predecessor_id, array_agg(DISTINCT l.conversation_id) FROM analysis.lineage l"
            " JOIN analysis.conversations c ON c.id = l.predecessor_id AND c.status = 'retired'"
            " WHERE l.predecessor_id = ANY(%s) GROUP BY 1", (convs,))).fetchall())
        for c in issue["candidates"]:
            if c["kind"] == "incident" and c["conversations"] and c["conversations"][0] in moved:
                c["conversation_now"] = sorted(moved[c["conversations"][0]])
    d = _dir(root, issue["week"])
    _write(d / "issue.json", json.dumps(issue, ensure_ascii=False, indent=1, default=str))
    png = {p.name: p.read_bytes() for p in d.glob("*.png")}
    frozen = f"{root.parent.name[:-1]} {root.name}" if root.parent.name in ("baselines", "variants") else ""
    _write(d / "review.html", RD.review_html(issue, png, frozen))
    msgs = (CD.discord_messages(issue["text"].get("headline", ""), issue["cards"]) if "cards" in issue
            else RD.discord_messages(issue))
    _write(d / "discord.md", "\n\n---\n\n".join(msgs))
    write_index(root)
    return issue


def write_index(root: Path) -> None:
    """One private page linking every draft issue and report under `root` (and the audit probe beside it)."""
    issues = [load_issue(root, p.name) for p in sorted(root.iterdir()) if (p / "issue.json").exists()]
    reports = {n: (root / n).exists() for n in ("lore.html", "chronicle.html", "atlas.html")}
    reports["../audit_probe/cases.html"] = (root.parent / "audit_probe" / "cases.html").exists()
    if root.parent.name in ("baselines", "variants"):
        return                       # the index lives with the drafts only
    from panoptibot.observer import review as RV
    frozen = [(f"{s.parent.name}/{s.name}", [p.name for p in sorted(s.iterdir()) if (p / "issue.json").exists()])
              for s in stores(root)[1:]]
    _write(root / "index.html", RD.index_html(issues, reports, frozen,
                                              {p: len(RV.load(root, p)) for p in ("lore", "chronicle", "atlas")}))


def stores(root: Path) -> list[Path]:
    """The draft store and every frozen baseline and variant beside it (root/baselines/*, root/variants/*)."""
    return [root] + sorted(p for sub in ("baselines", "variants") if (root / sub).is_dir()
                           for p in (root / sub).iterdir() if p.is_dir())


async def refresh_all(conn: psycopg.AsyncConnection, root: Path) -> int:
    """Privacy check of every stored issue, baselines and variants included: a copy is no exception."""
    n = 0
    for store in stores(root):
        for issue in history(store, "\uffff"):
            await refresh(conn, store, issue)
            n += 1
    return n


async def mark_contaminated(conn: psycopg.AsyncConnection, store: Path, reason: str) -> int:
    """Marks a frozen baseline or variant as a contaminated historical baseline: kept for comparison, never
    published, never used as selection history, references or training material. Returns the issues marked."""
    if store.parent.name not in ("baselines", "variants"):
        raise ValueError("only frozen baselines and variants can be marked contaminated")
    _write(store / "contaminated.json", json.dumps({"reason": reason, "marked": _now()}, indent=1))
    n = 0
    for issue in history(store, "\uffff"):
        issue["contaminated"] = reason
        await refresh(conn, store, issue)
        n += 1
    return n


def snapshot(root: Path, name: str) -> Path:
    """Freeze the current drafts as a reproducible baseline (root/baselines/NAME): their files as they are, plus
    the code version. Later variants are compared with it; privacy withdrawals still apply to it."""
    dest = root / "baselines" / name
    if dest.exists():
        raise ValueError(f"baseline {name} already exists")
    dest.mkdir(mode=0o700, parents=True)
    os.chmod(root / "baselines", 0o700)
    weeks = [p for p in sorted(root.iterdir()) if (p / "issue.json").exists()]
    for p in weeks:
        d = _dir(dest, p.name)
        for f in p.iterdir():
            if f.is_file():
                _write(d / f.name, f.read_bytes())
    _write(dest / "baseline.json", json.dumps({"name": name, "created": _now(), "code": code_version(),
                                                "weeks": [p.name for p in weeks]}, indent=1))
    return dest


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")


async def drop(conn, root: Path, label: str, key: str, note: str) -> dict:
    """Remove a section (an editor's decision, logged with the note as feedback for later)."""
    issue = load_issue(root, label)
    for s in issue["text"]["sections"]:
        if s["item"] == key:
            s["dropped"] = True
    for c in issue["candidates"]:
        if c["key"] == key:
            c["selected"], c["why_not"] = False, f"dropped by editor: {note}"
    issue["log"].append(f"{_now()} dropped {key}: {note}")
    issue["status"] = "draft"
    return await refresh(conn, root, issue)


async def regenerate(conn, model, root: Path, label: str, key: str, note: str, member_names: list[str]) -> dict:
    """Rewrite one section from its item, with the editor's note as a further instruction."""
    issue = load_issue(root, label)
    cand = next((c for c in issue["candidates"] if c["key"] == key), None)
    item = ({"key": "ledger", "kind": "ledger", "values": issue["ledger"], "lines": []} if key == "ledger"
            else W.item_for_prompt(cand))
    out = await W._checked(model, item, "", "", member_names, [f"the editor asked for a rewrite: {note}"])
    issue["text"]["sections"] = [out if s["item"] == key else s for s in issue["text"]["sections"]]
    issue["log"].append(f"{_now()} regenerated {key}: {note} ({'passes' if out['ok'] else 'fails'} the checks)")
    issue["status"] = "draft"
    return await refresh(conn, root, issue)


async def edit(conn, root: Path, label: str, key: str, heading: str | None, body: str, member_names: list[str]) -> dict:
    """An editor's own text for a section; still checked, and the problems are shown, but the editor decides."""
    issue = load_issue(root, label)
    cand = next((c for c in issue["candidates"] if c["key"] == key), None)
    item = ({"key": "ledger", "kind": "ledger", "values": issue["ledger"], "lines": []} if key == "ledger"
            else W.item_for_prompt(cand))
    problems = W.verify(body, item, member_names)
    for s in issue["text"]["sections"]:
        if s["item"] == key:
            s.update(body=body, ok=True, edited=True, problems=s.get("problems", []) + [problems])
            if heading:
                s["heading"] = heading
    issue["log"].append(f"{_now()} edited {key} by hand ({len(problems)} check warnings)")
    issue["status"] = "draft"
    return await refresh(conn, root, issue)


async def notes(conn, root: Path, label: str, data: dict, who: str) -> dict:
    """Store a reviewer's marks from the review page as labels with the issue: per section (verdict, funny,
    accurate, uninteresting, repetitive, misinterpreted, missed by the screen, note), per screened-out candidate
    (right or wrong), per near miss (should have been in), and for the issue as a whole (captures the week,
    narrator, humour, screen too aggressive, missing incidents). Keys the issue does not have are ignored; nothing
    unmarked is recorded."""
    issue = load_issue(root, label)
    if data.get("week") != label:
        raise ValueError(f"these notes are for {data.get('week')!r}, not {label}")
    sections = {s["item"] for s in issue["text"]["sections"]} | {k["items"][0] for k in issue.get("cards", [])}
    valid = {"sections": sections,
             "screen": {c["key"] for c in issue["candidates"] if c["why_not"].startswith("sensitive")},
             "left_out": {c["key"] for c in issue["candidates"] if not c["selected"]},
             "issue": {"issue"}}
    entry = {"by": who, "at": _now(), **{part: {k: v for k, v in (data.get(part) or {}).items() if k in keys}
                                         for part, keys in valid.items()}}
    issue.setdefault("review_notes", []).append(entry)
    issue["log"].append(f"{_now()} review notes from {who}: " + ", ".join(f"{len(entry[p])} {p}" for p in valid))
    return await refresh(conn, root, issue)


async def second_opinion(conn, model, root: Path, label: str, h: F.History, repeats: int = 2) -> dict:
    """Screen again, sampled (temperature 0.7, with thinking), the candidates whose screening a reviewer most needs
    to check: every one kept out, and every selected one with quotable lines. The answers are stored as
    `screen_repeats` (publishable or not, failures left out) to order the review: where the screen disagrees with
    itself is where it is uncertain. A model's second opinion, never a label, and it changes no selection."""
    import asyncio
    from dataclasses import fields
    issue = load_issue(root, label)
    names = {f.name for f in fields(ED.Candidate)}
    ctx = context_of(h)
    todo = [c for c in issue["candidates"] if c["lines"] and (c["why_not"].startswith("sensitive") or c["selected"])]

    async def one(c: dict) -> None:
        lines = ED.numbered(ctx(ED.Candidate(**{k: v for k, v in c.items() if k in names})))
        outs = await asyncio.gather(*(model.json(ED.SCREEN_PROMPT.format(lines=lines), ED.SCREEN_SCHEMA, think=True,
                                                 max_tokens=3000, temperature=0.7) for _ in range(repeats)))
        c["screen_repeats"] = [o["publishable"] for o in outs if isinstance(o, dict)
                               and isinstance(o.get("publishable"), bool)]
    await asyncio.gather(*map(one, todo))
    issue["log"].append(f"{_now()} second screening opinion on {len(todo)} candidates ({repeats} samples each)")
    await refresh(conn, root, issue)
    reps = [c for c in todo if c.get("screen_repeats")]
    return {"week": label, "screened_again": len(todo),
            "kept_out_but_publishable_in_a_repeat": sum(1 for c in reps if not c["selected"] and any(c["screen_repeats"])),
            "selected_but_not_publishable_in_a_repeat": sum(1 for c in reps if c["selected"] and not all(c["screen_repeats"]))}


async def approve(conn, root: Path, label: str, who: str) -> dict:
    """Records approval after a final privacy check. Does not post anything."""
    issue = await refresh(conn, root, load_issue(root, label))
    if issue.get("contaminated") or root.parent.name in ("baselines", "variants"):
        raise ValueError("a frozen or contaminated copy cannot be approved")
    if any(s.get("withdrawn") for s in issue["text"]["sections"]):
        raise ValueError("a section was withdrawn for privacy since review: review again before approving")
    issue["status"] = "approved"
    issue["log"].append(f"{_now()} approved by {who} (not posted: publishing is not enabled)")
    return await refresh(conn, root, issue)
