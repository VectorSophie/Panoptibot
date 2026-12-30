"""Is the reference comparison stable from run to run, and does averaging the model's probabilities help?
(bounded; prints numbers only)

Production (minimal.beats) counts a reference as beaten only when the model picks the candidate in both orders, one
discrete answer per order. A rerun of that rule on the same drafts agreed with the drafts' choice at Jaccard 0.0 to
0.8 per week (refsens.py). Here, for every usable conversation in W48 to W52 against the reference examples:

  discrete  the production rule, run twice in this session
  prob      P(candidate) per order from the answer token's log-probabilities (same prompt, "Answer with A or B"),
            averaged over the two orders; a reference is beaten when the average is at least 0.5; run twice

Reported per week: chosen counts per run, Jaccard between the two runs of each rule, and the agreement of the two
rules. Writes rank_compare/pairprob.json. Uses the model only if it is already loaded.
Env: ANALYSIS_ENV_FILE, OBSERVER_DIR, LLM_ENDPOINT, LLM_MODEL, RERANK_SWAP_URL.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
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
CONCURRENCY = 6


async def p_first(session, sem, url, model, a: str, b: str) -> float | None:
    """P(answer A) from the top log-probabilities of the single answer token."""
    body = {"model": model, "temperature": 0, "max_tokens": 1, "logprobs": True, "top_logprobs": 10,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "user", "content": MN.PAIR.format(a=a, b=b) + "\n\nAnswer with A or B only."}]}
    async with sem:
        for wait in (0, 10, 30):
            await asyncio.sleep(wait)
            try:
                async with session.post(f"{url}/chat/completions", json=body) as r:
                    if r.status != 200:
                        continue
                    data = await r.json()
                top = data["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
                pa = sum(math.exp(t["logprob"]) for t in top if t["token"].strip() == "A")
                pb = sum(math.exp(t["logprob"]) for t in top if t["token"].strip() == "B")
                return pa / (pa + pb) if pa + pb > 0 else None
            except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, IndexError, TypeError):
                continue
    return None


def jaccard(a: set, b: set) -> float:
    return round(len(a & b) / len(a | b), 2) if a | b else 1.0


async def main() -> None:
    root = Path(os.environ["OBSERVER_DIR"])
    model = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")
    if not RR.model_ready(os.environ["RERANK_SWAP_URL"], model):
        sys.exit("model not loaded; this experiment does not load it")
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        h = await F.load(conn, ZoneInfo(os.environ.get("SERVER_TZ", "UTC")))
    lab = CD.labels(sorted(h.names.values()))
    refs = MN.references(root, h, lab)
    own = {r["key"] for r in refs}
    usable = {w: [c for c in OI.load_issue(root, w)["candidates"] if c["kind"] == "incident"
                  and (c.get("discovery") or {}).get("usable") and c["key"] not in own] for w in WEEKS}
    url = os.environ["LLM_ENDPOINT"]
    out = {"weeks": {}, "references": len(refs)}
    sem = asyncio.Semaphore(CONCURRENCY)
    async with LLM(url, model, concurrency=CONCURRENCY) as llm, aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=900)) as session:
        for w in WEEKS:
            texts = [MN.text_of(c, lab) for c in usable[w]]
            runs = {"discrete": [], "prob": []}
            margins = []
            for _ in range(2):
                wins = await asyncio.gather(*(MN.beats(llm, t, refs) for t in texts))
                runs["discrete"].append({c["key"] for c, k in zip(usable[w], wins) if k * 2 >= len(refs)})
                beaten = []
                for t in texts:
                    ps = await asyncio.gather(*(p_first(session, sem, url, model, t, r["text"]) for r in refs),
                                              *(p_first(session, sem, url, model, r["text"], t) for r in refs))
                    first, second = ps[:len(refs)], ps[len(refs):]
                    avg = [(a + (1 - b)) / 2 for a, b in zip(first, second) if a is not None and b is not None]
                    margins += avg
                    beaten.append(sum(1 for x in avg if x >= 0.5))
                runs["prob"].append({c["key"] for c, k in zip(usable[w], beaten) if k * 2 >= len(refs)})
            out["weeks"][w] = {"usable": len(texts),
                               "discrete_chosen": [len(s) for s in runs["discrete"]],
                               "prob_chosen": [len(s) for s in runs["prob"]],
                               "discrete_run_jaccard": jaccard(*runs["discrete"]),
                               "prob_run_jaccard": jaccard(*runs["prob"]),
                               "rules_jaccard_first_runs": jaccard(runs["discrete"][0], runs["prob"][0]),
                               "near_half": sum(1 for x in margins if 0.4 <= x <= 0.6), "margins": len(margins)}
            print(w, json.dumps(out["weeks"][w]), file=sys.stderr)
    d = root / "rank_compare"
    fd = os.open(d / "pairprob.json", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(out, f, indent=1)
    print(json.dumps(out))


if __name__ == "__main__":
    asyncio.run(main())
