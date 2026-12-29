"""Bounded model comparison for the Observer: the same frozen cases through each locally available model.

Cases (frozen once, private cases.json, keys only): per week, the conversation discovery rated strongest and one it
rejected that the first drafts' editor had rated entertaining, so both finding and declining are tested; plus, for
two weeks, the casual-editorial stories written from Qwen4's observations (the same input for every model, so only
the writing differs).

  freeze           pick and store the cases
  run MODEL        discovery and writing with one model (endpoint from LLM_ENDPOINT, or MODEL_ENDPOINT for a
                   model started outside llama-swap through gpuq); results are the variant store models-<model>
                   (privacy refresh covers it) and a cost record: calls, tokens, seconds, failures
  check            Qwen4 checks every model's observations against their lines, the same checker for all
                   (a model's check; Qwen4 checking its own output may be lenient)

Env: ANALYSIS_ENV_FILE, OBSERVER_DIR. Prints counts only.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).parent))
import run as WR                                     # noqa: E402

from panoptibot.analysis.llm import LLM              # noqa: E402
from panoptibot.observer import cards as CD          # noqa: E402
from panoptibot.observer import issue as OI          # noqa: E402

WRITING_WEEKS = ("2026-W50", "2026-W51")


def root() -> Path:
    return Path(os.environ["OBSERVER_DIR"]).expanduser()


def cases_path() -> Path:
    d = root() / "model_compare"
    d.mkdir(mode=0o700, exist_ok=True)
    return d / "cases.json"


def freeze() -> dict:
    src = root() / "variants" / WR.DISCOVERY
    cases = []
    for week in WR.weeks(src):
        issue = OI.load_issue(src, week)
        found = WR.ranked_finds(issue)
        rejected = sorted((c for c in issue["candidates"] if c.get("discovery") and not c["discovery"].get("failed")
                           and not c["discovery"]["worth_including"]),
                          key=lambda c: -(c.get("read") or {}).get("entertainment", 0))
        cases += [(week, c["key"]) for c in found[:1] + rejected[:1]]
    writing = {w: [c["key"] for c in WR.ranked_finds(OI.load_issue(src, w))[:2]] for w in WRITING_WEEKS}
    OI._write(cases_path(), json.dumps({"cases": cases, "writing": writing}, indent=1))
    return {"cases": len(cases), "writing_stories": sum(map(len, writing.values()))}


async def run(model: str) -> dict:
    frozen = json.loads(cases_path().read_text())
    src = root() / "variants" / WR.DISCOVERY
    base = root() / "baselines" / WR.BASELINE
    store = root() / "variants" / f"models-{model}"
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    endpoint = os.environ.get("MODEL_ENDPOINT") or os.environ["LLM_ENDPOINT"]
    out: dict = {"model": model, "discoveries": 0, "discovery_failed": 0, "worth": 0, "checks_failed": 0,
                 "stories": 0, "stories_failed": 0, "story_problems": 0}
    t0 = time.monotonic()
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn, \
            LLM(endpoint, model, concurrency=4) as llm:
        names = sorted(n for (n,) in await (await conn.execute("SELECT display_name FROM v_members")).fetchall())
        lab = CD.labels(names)
        names = sorted(set(names) | set(lab.values()))
        weeks = sorted({w for w, _ in frozen["cases"]} | set(frozen["writing"]))
        for week in weeks:
            issue = OI.load_issue(src, week)
            keys = {k for w, k in frozen["cases"] if w == week}
            todo = [c for c in issue["candidates"] if c["key"] in keys]
            qwen = {c["key"]: c.get("discovery") for c in issue["candidates"]}
            found = await asyncio.gather(*(WR.discover_one(llm, c, lab, names, ground=False) for c in todo))
            for c in issue["candidates"]:
                c.pop("discovery", None)
            for c, d in zip(todo, found):
                c["discovery"] = d
                out["discoveries"] += 1
                out["discovery_failed"] += bool(d.get("failed"))
                out["worth"] += bool(d.get("worth_including"))
                out["checks_failed"] += bool(d.get("checks"))
            cards = []
            if week in frozen["writing"]:
                pieces = [(c, qwen[c["key"]]["observation"]) for c in issue["candidates"]
                          if c["key"] in frozen["writing"][week] and (qwen.get(c["key"]) or {}).get("observation")]
                head, written = await WR.prose(llm, pieces, lab, names, 120, True)
                issue["text"] = {"headline": head, "sections": [], "closing": "", "headings": False}
                for c, _ in pieces:
                    w = written["pieces"].get(c["key"])
                    out["stories"] += 1
                    if not w:
                        out["stories_failed"] += 1
                        continue
                    k = WR.card("narrative", c, w["text"], generated=True)
                    k.update(ok=w["ok"], problems=w["problems"])
                    out["story_problems"] += not w["ok"]
                    cards.append(k)
            else:
                issue["text"] = {"headline": "", "sections": [], "closing": "", "headings": False}
            issue["cards"] = cards
            issue["provenance"] = {**issue["provenance"], "variant": f"models-{model}", "model": model}
            await WR.save(conn, store, base, issue)
    out |= {"wall_seconds": round(time.monotonic() - t0), **llm.usage.as_dict()}
    meta = WR.meta(f"models-{model}", f"Model comparison: {model}", model, compare="models")
    OI._write(store / "variant.json", json.dumps(meta | {"cost": out}, indent=1))
    return out


async def check() -> dict:
    """Qwen4's grounding verdict on every model's observations (same checker for all)."""
    tally: dict = {}
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn, \
            LLM(os.environ["LLM_ENDPOINT"], "Qwen4-35B-A3B", concurrency=8) as llm:
        names = sorted(n for (n,) in await (await conn.execute("SELECT display_name FROM v_members")).fetchall())
        lab = CD.labels(names)
        base = root() / "baselines" / WR.BASELINE
        for store in sorted((root() / "variants").glob("models-*")):
            t = tally.setdefault(store.name, {})
            for week in WR.weeks(store):
                issue = OI.load_issue(store, week)
                todo = [c for c in issue["candidates"] if (c.get("discovery") or {}).get("observation")]

                async def one(c):
                    g = await llm.json(WR.GROUNDED.format(sentence=c["discovery"]["observation"],
                                                          lines=WR.numbered(WR.usable(c), lab)),
                                       WR.GROUNDED_SCHEMA, think=True, max_tokens=4000)
                    c["discovery"]["grounded_by_qwen"] = g.get("verdict") if isinstance(g, dict) else "failed"
                await asyncio.gather(*map(one, todo))
                for c in todo:
                    v = c["discovery"]["grounded_by_qwen"]
                    t[v] = t.get(v, 0) + 1
                await WR.save(conn, store, base, issue)
    return tally


def measure() -> dict:
    """Per model: story words and the style experiment's regex habit counts per 100 words (counts only)."""
    sys.path.insert(0, str(Path(__file__).parent.parent / "observer_style"))
    import habits as H
    rows = {}
    for store in sorted((root() / "variants").glob("models-*")):
        texts = [k["text"] for w in WR.weeks(store) for k in OI.load_issue(store, w).get("cards", [])
                 if k.get("ok") and k.get("text")]
        prof = H.per_100(H.profile(texts, ""))
        rows[store.name[7:]] = {"stories": len(texts), "words": sum(len(t.split()) for t in texts),
                                **{k: prof[k] for k in ("numbers_in_prose", "quotes", "em_dash", "semicolon",
                                                        "punchline_closers", "fragments", "personified")}}
    OI._write(root() / "model_compare" / "measure.json", json.dumps(rows, indent=1))
    return rows


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "freeze":
        print(json.dumps(freeze()))
    elif cmd == "run" and len(sys.argv) > 2:
        print(json.dumps(asyncio.run(run(sys.argv[2]))))
    elif cmd == "check":
        print(json.dumps(asyncio.run(check())))
    elif cmd == "measure":
        print(json.dumps(measure()))
    else:
        sys.exit(__doc__)
