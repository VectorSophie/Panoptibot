"""How much does the minimal layout's choice depend on the two reference examples? (bounded; prints numbers only)

The rule in production: a conversation with a usable observation is chosen when it beats at least half of the
reference examples in both orders (minimal.beats). The references are the admins' two W51 examples, temporary
anchors. Against the current drafts (W48 to W52), with the same comparison prompt and model:

  both        the production references (the baseline)
  first only  the admins' first example alone
  second only the admins' second example alone
  ordinary    the first example with the second replaced by an ordinary W51 conversation (usable, not chosen,
              lowest discovery strength): does a dull reference lower the bar?
  other weeks two conversations chosen in other weeks' drafts, never the target week's own (model-chosen, so a
              check of stability, not a human standard)

Also writes rank_compare/rejected.html (private): per week, every usable conversation not chosen with its wins,
observation and exchange, and every unusable one with its structured reason; and prints why the admins' second
example has no card (structured fields only). Results: rank_compare/refsens.json.

Env: ANALYSIS_ENV_FILE, OBSERVER_DIR, LLM_ENDPOINT, LLM_MODEL, RERANK_SWAP_URL (llama-swap, for the loaded check). Uses the model only if it is already loaded.
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis import rerank as RR             # noqa: E402
from panoptibot.analysis.llm import LLM                  # noqa: E402
from panoptibot.observer import cards as CD              # noqa: E402
from panoptibot.observer import facts as F               # noqa: E402
from panoptibot.observer import issue as OI              # noqa: E402
from panoptibot.observer import minimal as MN            # noqa: E402

WEEKS = ("2026-W48", "2026-W49", "2026-W50", "2026-W51", "2026-W52")
E = lambda s: html.escape(str(s))                      # noqa: E731


def _write(path: Path, data: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)


async def main() -> None:
    root = Path(os.environ["OBSERVER_DIR"])
    tz = ZoneInfo(os.environ.get("SERVER_TZ", "UTC"))
    model = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")
    if not RR.model_ready(os.environ["RERANK_SWAP_URL"], model):
        sys.exit("model not loaded; this experiment does not load it")
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        h = await F.load(conn, tz)
    lab = CD.labels(sorted(h.names.values()))
    refs = MN.references(root, h, lab)
    issues = {w: OI.load_issue(root, w) for w in WEEKS}
    usable = {w: [c for c in i["candidates"] if c["kind"] == "incident" and (c.get("discovery") or {}).get("usable")]
              for w, i in issues.items()}
    own = {r["key"] for r in refs}
    w51 = [c for c in usable["2026-W51"] if not c["selected"]]
    ordinary = min(w51, key=lambda c: c["discovery"].get("strength", 0)) if w51 else None
    chosen_elsewhere = {w: [c for c in usable[w] if c["selected"] and c["key"] not in own] for w in WEEKS}
    variants = {"both": refs, "first only": refs[:1], "second only": refs[1:2]}
    if ordinary:
        variants["ordinary"] = refs[:1] + [{"key": ordinary["key"], "text": MN.text_of(ordinary, lab)}]
    results = {}
    async with LLM(os.environ["LLM_ENDPOINT"], model, concurrency=8) as llm:
        for name, rs in variants.items():
            results[name] = {}
            for w in WEEKS:
                cands = [c for c in usable[w] if c["key"] not in {r["key"] for r in rs}]
                wins = await asyncio.gather(*(MN.beats(llm, MN.text_of(c, lab), rs) for c in cands))
                results[name][w] = sorted(c["key"] for c, k in zip(cands, wins) if rs and k * 2 >= len(rs))
        results["other weeks"] = {}
        for w in WEEKS:
            pool = [c for v in WEEKS if v != w for c in chosen_elsewhere[v]]
            pool = sorted(pool, key=lambda c: -c["discovery"].get("strength", 0))[:2]
            rs = [{"key": c["key"], "text": MN.text_of(c, lab)} for c in pool]
            wins = await asyncio.gather(*(MN.beats(llm, MN.text_of(c, lab), rs) for c in usable[w]))
            results["other weeks"][w] = sorted(c["key"] for c, k in zip(usable[w], wins) if rs and k * 2 >= len(rs))
    base = results["both"]
    summary = {}
    for name, per in results.items():
        jac = []
        for w in WEEKS:
            a, b = set(per[w]), set(base[w])
            jac.append(round(len(a & b) / len(a | b), 2) if a | b else 1.0)
        summary[name] = {"chosen": [len(per[w]) for w in WEEKS], "jaccard_with_both": jac}
    print(json.dumps({"usable": [len(usable[w]) for w in WEEKS], "references": len(refs), **summary}))

    # the admins' second example: why no card (structured fields only)
    second = next((c for c in issues["2026-W51"]["candidates"] if len(refs) > 1 and c["key"] == refs[1]["key"]), None)
    why = None
    if second:
        d = second.get("discovery") or {}
        why = {"publishable": (second.get("screen") or {}).get("publishable"), "screened_out_lines":
               len((second.get("screen") or {}).get("unsafe_ids") or []), "lines": len(second.get("lines") or []),
               "worth_including": d.get("worth_including"), "grounding_lines": len(d.get("grounding") or []),
               "checks": [p.split(":")[0][:40] for p in d.get("checks") or []], "grounded": d.get("grounded"),
               "usable": d.get("usable"), "strength": d.get("strength")}
        print(json.dumps({"second_example": why}))
    out = root / "rank_compare"
    out.mkdir(exist_ok=True)
    _write(out / "refsens.json", json.dumps({"results": results, "summary": summary, "second_example": why,
                                             "ordinary_reference": ordinary["key"] if ordinary else None}, indent=1))

    rows = []
    for w in WEEKS:
        cands = [c for c in issues[w]["candidates"] if c["kind"] == "incident"]
        not_chosen = [c for c in cands if not c["selected"]]
        rows.append(f"<h2>{w}</h2><p class='meta'>{len(cands)} conversations, {len(usable[w])} with a usable observation, "
                    f"{sum(c['selected'] for c in cands)} chosen. Chosen under each reference set: "
                    + "; ".join(f"{E(n)} {len(results[n][w])}" for n in results) + "</p>")
        for c in sorted(not_chosen, key=lambda c: (not (c.get("discovery") or {}).get("usable"), -c.get("reference_wins", -1))):
            d = c.get("discovery") or {}
            ex = MN.shown(c, d.get("exchange") or [], lab) if d.get("usable") else []
            lines = "".join(f"<div class='m'><b>{E(l['label'])}</b>: {E(l['text'])}</div>" for l in ex)
            rows.append(f"""<details><summary>{E(c['key'])} · {E(c['why_not'])} · wins {c.get('reference_wins', '-')}
 · strength {d.get('strength', '-')} · grounded {E(d.get('grounded', '-'))}</summary>
<p>{E(d.get('observation', ''))}</p>{lines}<p class='meta'>checks: {E('; '.join(d.get('checks') or []) or 'none')}
· in other reference sets: {E(', '.join(n for n in results if c['key'] in results[n][w]) or 'none')}</p></details>""")
    _write(out / "rejected.html", f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Rejected conversations (private)</title>
<style>body{{font:15px/1.45 system-ui,sans-serif;max-width:1000px;margin:24px auto;padding:0 16px}}.meta{{color:#666;font-size:13px}}
details{{margin:6px 0;padding:6px 10px;border:1px solid #ddd;border-radius:6px}}.m{{margin:3px 0;padding:3px 8px;background:#f6f6f2}}</style></head><body>
<h1>Conversations the minimal layout left out <span class='meta'>private</span></h1><p class='meta'>Usable ones first, by wins
against the references. Observations are the local model's, not human judgement. Reference-set comparison: see refsens.json.</p>
{''.join(rows)}</body></html>""")


if __name__ == "__main__":
    asyncio.run(main())
