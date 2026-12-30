"""Run the synthetic claim-verification cases (cases.py) through two checkers and print the confusion per kind.

  rules    the writer's deterministic verifier (numbers against the values, names against the item's people);
           style and length problems are left out, they are not claims
  model    the local model reads the lines and values and says whether the sentence is supported, and if not,
           what kind of claim fails; with thinking and without

Usage (GPU host): uv run --extra analysis python experiments/claim_check/run.py [--hard]
  --hard  the hand-written harder cases (cases.HARD) through the rules and the no-thinking model, whole sentences and
          split into clauses (each clause checked on its own)
Writes claim_check.json to OBSERVER_DIR/claim_check (private only by habit: everything here is synthetic).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))
sys.path.insert(0, str(Path(__file__).parent))
import cases as C                                    # noqa: E402

from panoptibot.analysis.llm import LLM              # noqa: E402
from panoptibot.observer import minimal as MN        # noqa: E402
from panoptibot.observer import writer as W          # noqa: E402

CHECK = """Below are the lines and counted values a sentence in a group chat's weekly recap was written from, and
then the sentence. Check every claim in the sentence against them: who said or did what, every number, the order
of events, any reason or cause, and any claim that something happened for the first time. A claim the lines and
values do not support is a problem even when it is plausible.

{evidence}

Sentence: {statement}"""
SCHEMA = {"type": "object", "properties": {
    "supported": {"type": "boolean"},
    "problem": {"type": "string", "enum": ["none", "attribution", "number", "order", "cause", "first", "scope", "other"]}},
    "required": ["supported", "problem"]}
NAMES = sorted({x for s in C.SCENARIOS + C.HARD for x in (s["a"], s["b"])})


def rules(s: dict, statement: str) -> bool:
    """True when the deterministic verifier finds nothing wrong with the claims."""
    item = {"values": s["values"] | {"people_names": [s["a"], s["b"]]}, "lines": []}
    found = [p for p in W.verify(statement, item, NAMES) if p.startswith(("the number", "the quotation"))
             or " is named but" in p]
    return not found


async def main() -> None:
    by_id = {s["id"]: s for s in C.SCENARIOS + C.HARD}
    hard = "--hard" in sys.argv
    rows = C.hard_cases() if hard else C.cases()
    out: dict = {"cases": len(rows), "checkers": {}}
    async with LLM(os.environ["LLM_ENDPOINT"], os.environ.get("LLM_MODEL", "Qwen4-35B-A3B"), concurrency=8) as llm:
        verdicts = {"rules": [rules(by_id[r["scenario"]], r["statement"]) for r in rows]}
        for think in ((False,) if hard else (False, True)):
            got = await asyncio.gather(*(llm.json(CHECK.format(evidence=C.evidence(by_id[r["scenario"]]),
                                                              statement=r["statement"]), SCHEMA, think=think,
                                                  max_tokens=4000 if think else 100, temperature=0.0) for r in rows))
            verdicts[f"model{'_think' if think else ''}"] = [g.get("supported") if isinstance(g, dict) else None
                                                             for g in got]
            out[f"problem_named_{'think' if think else 'nothink'}"] = dict(Counter(
                f"{r['kind']} -> {g.get('problem')}" for r, g in zip(rows, got)
                if isinstance(g, dict) and r["label"] == "unsupported" and not g.get("supported")).most_common())
        if hard:                       # each clause checked on its own; supported only if every clause is
            parts = [MN.clauses(r["statement"]) for r in rows]
            flat = [(i, p) for i, ps in enumerate(parts) for p in ps]
            got = await asyncio.gather(*(llm.json(CHECK.format(evidence=C.evidence(by_id[rows[i]["scenario"]]),
                                                              statement=p), SCHEMA, think=False, max_tokens=100,
                                                  temperature=0.0) for i, p in flat))
            ok = [True] * len(rows)
            for (i, _), g in zip(flat, got):
                if not (isinstance(g, dict) and g.get("supported")):
                    ok[i] = False
            verdicts["model_clauses"] = ok
            out["clauses_per_statement"] = round(len(flat) / len(rows), 2)
        usage = llm.usage.as_dict()
    for name, vs in verdicts.items():
        table = defaultdict(Counter)
        for r, v in zip(rows, vs):
            ok = "failed" if v is None else ("caught" if not v else "missed") if r["label"] == "unsupported" \
                else ("false_alarm" if not v else "passed")
            table[r["kind"]][ok] += 1
        out["checkers"][name] = {k: dict(v) for k, v in sorted(table.items())}
    out["llm"] = usage
    d = Path(os.environ.get("OBSERVER_DIR", "observer")).expanduser() / "claim_check"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    (d / ("claim_check_hard.json" if hard else "claim_check.json")).write_text(json.dumps(out, indent=1))
    print(json.dumps(out))


if __name__ == "__main__":
    asyncio.run(main())
