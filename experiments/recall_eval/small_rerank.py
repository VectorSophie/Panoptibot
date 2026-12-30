"""Small open-weight rerankers against the current /recall orderings (bounded inference experiment; no training).

Question: can a small reranker that could stay loaded cheaply (or run on CPU) widen the candidate pool to 50 or 100
conversations and cut it to a good shortlist, so that /recall improves without the large generative model loaded?

Models (downloaded 2026-12-30, Apache-2.0, pinned revisions; see README):
  gte     Alibaba-NLP/gte-multilingual-reranker-base, 306M encoder cross-encoder (one relevance logit per pair)
  qwen3r  Qwen/Qwen3-Reranker-0.6B, 0.6B decoder that answers yes/no; score = P(yes)

Pipelines, per archive slice (depth.py's cutoffs, same queries and labels; growth uses only queries whose wanted
conversations lie inside the smallest slice):
  max, rrf, mix               the existing orders (production max; aggregate; interleaved)
  <m>@N                       mix's top N reranked by small model m, the rest in mix order (N = 30, 50, 100)
  <m>@N+mix                   reciprocal rank fusion of <m>@N with mix (keeps exact-quote strength)
  qwen4@30                    the deployed generative rerank of mix's top 30 (only when the model is loaded)
  <m>@100>qwen4               m's top 30 out of 100, then the generative rerank of those 30

A candidate is shown to every reranker the way production shows it to the generative one: its title (when not
stale) and the passages around its two best message hits, read through the views.

Phases (run in order; each writes a private file in RECALL_EVAL_DIR):
  prepare             candidates and passages per query and slice (CPU, embed service, Qdrant)
  score MODEL [cpu]   relevance per (query, candidate); with cpu: latency on a fixed subset only, 16 threads
  qwen4               generative marks (skipped unless already loaded; never loads it)
  report              tables, written to small_rerank.json; prints numbers only
GPU phases are meant to run inside a gpuq job.
"""
from __future__ import annotations

import asyncio
import json
import os
import resource
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis import recall as R            # noqa: E402
from panoptibot.analysis import rerank as RR           # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
from depth import CUTOFFS, first, interleave, orders, search   # noqa: E402
from rerank import query_sets                          # noqa: E402
from run import private, retried, save                 # noqa: E402

MODELS_DIR = Path(os.environ.get("RERANK_MODELS_DIR", "models"))      # where the two models were downloaded
MODELS = {"gte": ("gte-multilingual-reranker-base", "Alibaba-NLP/gte-multilingual-reranker-base",
                  "9ba3cad4568fc0c9299265c963d1eb11df23840d"),
          "qwen3r": ("Qwen3-Reranker-0.6B", "Qwen/Qwen3-Reranker-0.6B", "e61197ed45024b0ed8a2d74b80b4d909f1255473")}
POOL = 100
SHORT = (30, 50, 100)
MAX_TOKENS = 1024
BATCH = 16
CPU_THREADS = 16
CPU_QUERIES = 12
K = 60
INSTRUCT = ("Given what someone half-remembers from a friend group's chat history, judge whether this conversation "
            "is the one they are looking for")
QWEN_PREFIX = ("<|im_start|>system\nJudge whether the Document meets the requirements based on the Query and the "
               "Instruct provided. Note that the answer can only be \"yes\" or \"no\".<|im_end|>\n<|im_start|>user\n")
QWEN_SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"


def doc_text(rows, title, best) -> str:
    """The production rerank passage format (rerank.passages), from rows already in memory."""
    pos = {r[0]: k for k, r in enumerate(rows)}
    shown = sorted({j for mid in best[:2] if mid in pos
                    for j in range(pos[mid] - RR.AROUND, pos[mid] + RR.AROUND + 1) if 0 <= j < len(rows)})
    text = "\n".join(f"{rows[j][2]}: {(rows[j][3] or '[attachment]')[:RR.TEXT_MAX]}" for j in shown[:40])
    date = str(rows[0][1].date()) if rows else "?"
    return f"From {date}" + (f', titled "{title}"' if title else "") + ".\n" + text


async def prepare() -> None:
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        conv_of, sets = await query_sets(conn)
        rows: dict[int, list] = defaultdict(list)
        cur = await conn.execute(
            "SELECT a.conversation_id, m.id, m.created_at, u.display_name, m.content FROM v_messages m"
            " JOIN v_members u ON u.id = m.author_id JOIN analysis.assignments a ON a.message_id = m.id"
            " JOIN analysis.conversations c ON c.id = a.conversation_id AND c.status = 'active' ORDER BY m.id")
        async for cid, mid, at, who, text in cur:
            rows[cid].append((mid, at, who, text))
        titles = dict(await (await conn.execute(
            "SELECT id, CASE WHEN text_stale THEN NULL ELSE title END FROM analysis.conversations"
            " WHERE status = 'active'")).fetchall())
    visible = {r[0] for rs in rows.values() for r in rs}
    start = {c: rs[0][1] for c, rs in rows.items()}
    cutoffs = [datetime.fromisoformat(c).replace(tzinfo=UTC) for c in CUTOFFS]
    inner = cutoffs[0]
    out, docs = [], {}
    for k, (kind, q, wanted, _) in enumerate(sets):
        if not wanted:
            continue
        vec = await retried(R.embed_query, os.environ.get("EMBED_LOCAL_URL", "http://127.0.0.1:8460"),
                            os.environ.get("EMBED_TOKEN", ""), q)
        inside = all(start.get(c, inner) >= inner for c in wanted)
        per_slice = {}
        for name, since in zip(CUTOFFS, cutoffs):
            if not inside and name != CUTOFFS[-1]:
                continue
            hits = await retried(search, vec, since)
            o = orders(hits, conv_of, visible)
            mix = interleave(o["max"], o["rrf"])
            best = defaultdict(list)
            for mid, _s in hits:
                c = conv_of.get(mid)
                if c is not None and mid in visible and len(best[c]) < 2:
                    best[c].append(mid)
            cands = mix[:POOL]
            for c in cands:
                key = f"{k}:{c}:{best[c][0]}:{best[c][1] if len(best[c]) > 1 else ''}"
                if key not in docs:
                    docs[key] = doc_text(rows[c], titles.get(c), best[c])
            per_slice[name] = {"max": o["max"][:300], "rrf": o["rrf"][:300], "mix": mix[:300],
                               "docs": [f"{k}:{c}:{best[c][0]}:{best[c][1] if len(best[c]) > 1 else ''}" for c in cands],
                               "hits": {str(c): best[c] for c in mix[:30]}}
        out.append({"k": k, "kind": kind, "query": q, "wanted": sorted(wanted), "inside": inside, "slices": per_slice})
        if k % 25 == 0:
            print(f"{k}/{len(sets)}", file=sys.stderr)
    save("small_rerank_candidates.json", {"queries": out, "docs": docs, "cutoffs": list(CUTOFFS), "pool": POOL})
    print("queries", len(out), "distinct passages", len(docs))


class Scorer:
    def __init__(self, name: str, device: str) -> None:
        import torch
        from transformers import AutoModelForCausalLM, AutoModelForSequenceClassification, AutoTokenizer
        self.torch, self.name, self.device = torch, name, device
        path = MODELS_DIR / MODELS[name][0]
        dtype = torch.float16 if device == "cuda" else torch.float32
        if name == "gte":
            self.tok = AutoTokenizer.from_pretrained(path)
            self.model = AutoModelForSequenceClassification.from_pretrained(path, dtype=dtype).to(device).eval()
        else:
            self.tok = AutoTokenizer.from_pretrained(path, padding_side="left")
            self.model = AutoModelForCausalLM.from_pretrained(path, dtype=dtype).to(device).eval()
            self.yes, self.no = self.tok.convert_tokens_to_ids("yes"), self.tok.convert_tokens_to_ids("no")
            self.pre = self.tok(QWEN_PREFIX, add_special_tokens=False)["input_ids"]
            self.suf = self.tok(QWEN_SUFFIX, add_special_tokens=False)["input_ids"]

    def score(self, pairs: list[tuple[str, str]]) -> list[float]:
        torch, out = self.torch, []
        with torch.inference_mode():
            for i in range(0, len(pairs), BATCH):
                batch = pairs[i:i + BATCH]
                if self.name == "gte":
                    enc = self.tok([q for q, _ in batch], [d for _, d in batch], padding=True, truncation="only_second",
                                   max_length=MAX_TOKENS, return_tensors="pt").to(self.device)
                    out += self.model(**enc).logits.view(-1).float().tolist()
                else:
                    body = [f"<Instruct>: {INSTRUCT}\n<Query>: {q}\n<Document>: {d}" for q, d in batch]
                    ids = self.tok(body, add_special_tokens=False, truncation=True,
                                   max_length=MAX_TOKENS - len(self.pre) - len(self.suf))["input_ids"]
                    ids = [self.pre + x + self.suf for x in ids]
                    enc = self.tok.pad({"input_ids": ids}, padding=True, return_tensors="pt").to(self.device)
                    logits = self.model(**enc).logits[:, -1, :]
                    two = torch.stack([logits[:, self.no], logits[:, self.yes]], dim=1).float()
                    out += torch.log_softmax(two, dim=1)[:, 1].exp().tolist()
        return out


def score(name: str, device: str) -> None:
    data = json.loads(private("small_rerank_candidates.json").read_text())
    queries, docs = data["queries"], data["docs"]
    rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    t0 = time.monotonic()
    if device == "cpu":
        import torch
        torch.set_num_threads(CPU_THREADS)
    s = Scorer(name, device)
    load_s = time.monotonic() - t0
    res = {"model": MODELS[name][1], "revision": MODELS[name][2], "device": device, "load_seconds": round(load_s, 1),
           "max_tokens": MAX_TOKENS, "batch": BATCH}
    if device == "cuda":
        torch = s.torch
        res["gpu_resident_mb"] = round(torch.cuda.memory_allocated() / 2**20)
        torch.cuda.reset_peak_memory_stats()
    else:
        res["cpu_threads"] = CPU_THREADS
    res["rss_after_load_mb"] = round((resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss0) / 1024)
    if device == "cpu":                                  # latency only, on a fixed subset of the full slice
        lat = {n: [] for n in (30, 100)}
        for q in queries[:CPU_QUERIES]:
            keys = q["slices"][CUTOFFS[-1]]["docs"]
            for n in lat:
                t = time.monotonic()
                s.score([(q["query"], docs[d]) for d in keys[:n]])
                lat[n].append(time.monotonic() - t)
        res["cpu_seconds_per_query"] = {str(n): {"median": round(statistics.median(v), 2), "max": round(max(v), 2)}
                                        for n, v in lat.items()}
        save(f"small_rerank_cpu_{name}.json", res)
        print(json.dumps(res))
        return
    pairs = sorted({(q["k"], d) for q in queries for sl in q["slices"].values() for d in sl["docs"]})
    text = {q["k"]: q["query"] for q in queries}
    t = time.monotonic()
    vals = s.score([(text[k], docs[d]) for k, d in pairs])
    res["pairs"] = len(pairs)
    res["gpu_seconds"] = round(time.monotonic() - t, 1)
    res["gpu_peak_mb"] = round(s.torch.cuda.max_memory_allocated() / 2**20)
    per_query = defaultdict(list)                        # latency per query at the full slice, 100 candidates
    for q in queries[:CPU_QUERIES]:
        keys = q["slices"][CUTOFFS[-1]]["docs"]
        t = time.monotonic()
        s.score([(q["query"], docs[d]) for d in keys[:100]])
        s.torch.cuda.synchronize()
        per_query[100].append(time.monotonic() - t)
    res["gpu_seconds_per_query_100"] = round(statistics.median(per_query[100]), 2)
    res["scores"] = {d: v for (_k, d), v in zip(pairs, vals)}
    save(f"small_rerank_scores_{name}.json", res)
    print(json.dumps({k: v for k, v in res.items() if k != "scores"}))


async def qwen4() -> None:
    swap = os.environ["RERANK_SWAP_URL"]
    model = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")
    if not RR.model_ready(swap, model):
        print("qwen4: not loaded; skipped (this phase never loads it)")
        return
    data = json.loads(private("small_rerank_candidates.json").read_text())
    full = CUTOFFS[-1]
    small = {n: json.loads(private(f"small_rerank_scores_{n}.json").read_text())["scores"]
             for n in MODELS if private(f"small_rerank_scores_{n}.json").exists()}
    out, t0 = {}, time.monotonic()
    for q in data["queries"]:
        sl = q["slices"][full]
        conv = [int(d.split(":")[1]) for d in sl["docs"]]
        hits = {int(d.split(":")[1]): [int(x) for x in d.split(":")[2:] if x] for d in sl["docs"]}
        lists = {"mix": conv[:30]}
        for n, sc in small.items():
            lists[n] = [int(d.split(":")[1]) for d in sorted(sl["docs"], key=lambda d: -sc[d])][:30]
        need = sorted({c for lst in lists.values() for c in lst})
        marks = await RR.marks(os.environ["ANALYSIS_DATABASE_URL"], os.environ["LLM_ENDPOINT"], model, q["query"],
                               [{"conversation": c, "hits": hits[c]} for c in need])
        out[str(q["k"])] = dict(zip(map(str, need), marks))
    save("small_rerank_qwen4.json", {"model": model, "seconds": round(time.monotonic() - t0, 1), "marks": out})
    print("qwen4 marks for", len(out), "queries in", round(time.monotonic() - t0), "s")


def fuse(*lists):
    sc = Counter()
    for lst in lists:
        for r, c in enumerate(lst, 1):
            sc[c] += 1 / (K + r)
    return [c for c, _ in sc.most_common()]


def report() -> None:
    data = json.loads(private("small_rerank_candidates.json").read_text())
    small = {n: json.loads(private(f"small_rerank_scores_{n}.json").read_text())["scores"]
             for n in MODELS if private(f"small_rerank_scores_{n}.json").exists()}
    q4 = (json.loads(private("small_rerank_qwen4.json").read_text())["marks"]
          if private("small_rerank_qwen4.json").exists() else {})
    ranks = defaultdict(lambda: defaultdict(list))        # slice -> "kind|pipeline" -> ranks
    for q in data["queries"]:
        wanted = set(q["wanted"])
        for name, sl in q["slices"].items():
            conv = [int(d.split(":")[1]) for d in sl["docs"]]
            o = {"max": sl["max"], "rrf": sl["rrf"], "mix": sl["mix"]}
            for m, sc in small.items():
                by = dict(zip(conv, (sc[d] for d in sl["docs"])))
                for n in SHORT:
                    head = sorted(conv[:n], key=lambda c: -by[c])
                    o[f"{m}@{n}"] = head + [c for c in sl["mix"] if c not in set(head)]
                    o[f"{m}@{n}+mix"] = fuse(o[f"{m}@{n}"][:n], sl["mix"][:n]) + [c for c in sl["mix"] if c not in set(conv[:n])]
            if name == CUTOFFS[-1] and str(q["k"]) in q4:
                mk = {int(c): v for c, v in q4[str(q["k"])].items()}
                head = sl["mix"][:30]
                o["qwen4@30"] = sorted(head, key=lambda c: -mk.get(c, 0)) + sl["mix"][30:]
                for m in small:
                    sm = o[f"{m}@100"]
                    o[f"{m}@100>qwen4"] = sorted(sm[:30], key=lambda c: -mk.get(c, 0)) + sm[30:]
            for p, order in o.items():
                ranks[name][f"{q['kind']}|{p}"].append((q["inside"], first(order, wanted)))
    def tab(rs):
        n = len(rs)
        found = [r for r in rs if r]
        return {"n": n, **{f"r@{d}": round(sum(1 for r in found if r <= d) / n, 3) for d in (1, 4, 10, 30)},
                "mrr": round(sum(1 / r for r in found) / n, 3)} if n else {}
    full = CUTOFFS[-1]
    kinds = sorted({key.split("|")[0] for key in ranks[full]})
    pipes = sorted({key.split("|")[1] for key in ranks[full]})
    result = {"everything": {p: {k: tab([r for _, r in ranks[full][f"{k}|{p}"]]) for k in kinds} for p in pipes},
              "growth": {name: {p: {k: tab([r for i, r in ranks[name][f"{k}|{p}"] if i]) for k in kinds}
                                for p in pipes if any(ranks[name][f"{k}|{p}"] for k in kinds)} for name in CUTOFFS},
              "real_ranks": {name: {p: [r for _, r in ranks[name][f"real|{p}"]] for p in pipes} for name in CUTOFFS},
              "resources": {}}
    for f in sorted(private("").glob("small_rerank_cpu_*.json")) + sorted(private("").glob("small_rerank_scores_*.json")):
        r = json.loads(f.read_text())
        result["resources"][f.stem] = {k: v for k, v in r.items() if k != "scores"}
    save("small_rerank.json", result)
    for p in pipes:
        print(p.ljust(16), " ".join(f"{k}:{result['everything'][p][k].get('r@4', '-')}/{result['everything'][p][k].get('mrr', '-')}"
                                    for k in kinds))


if __name__ == "__main__":
    phase = sys.argv[1]
    if phase == "prepare":
        asyncio.run(prepare())
    elif phase == "score":
        score(sys.argv[2], "cpu" if len(sys.argv) > 3 and sys.argv[3] == "cpu" else "cuda")
    elif phase == "qwen4":
        asyncio.run(qwen4())
    elif phase == "report":
        report()
