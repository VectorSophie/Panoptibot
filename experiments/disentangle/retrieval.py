"""Historical retrieval for conversation assignment: candidates older than the LLM's recent window.

For each evaluated message, earlier messages outside the last HIST_GAP messages (and within MAX_AGE) are proposed
by Qwen3-Embedding cosine (top N_EMB) plus the latest message of each author the target addresses. The existing
Qwen3-Reranker conversation instruction scores every pair (encode.py rerank conv). `collect` keeps the TOP best
pairs with P(yes) >= MIN_P per target. llm_dla.py --retrieve maps them to their current dialogues.

Parameters are fixed a priori, not tuned on Discord. Discord outputs are private.

  python retrieval.py pairs DATASET...     -> cache/pairs/retr-<ds>.npz (+ meta)    then: encode.py rerank conv ...
  python retrieval.py collect DATASET...   -> cache/retrieval/<ds>.json (IRC) or private/retrieval.<ds>.json
"""
from __future__ import annotations

import json
import sys

import numpy as np

from data import PRIVATE_DIR, load_dataset
from encode import CACHE, fmt
from linkmodel import is_system, load_emb

HIST_GAP = 40          # = llm_dla --prev: anything nearer is already a candidate dialogue
MAX_AGE = 7 * 86400
N_EMB = 10
TOP = 3
MIN_P = 0.5
EMB = "Qwen__Qwen3-Embedding-4B"


def candidates(f, i, emb):
    msgs = f["messages"]
    pool = [j for j in range(0, i - HIST_GAP) if msgs[i]["t"] - msgs[j]["t"] <= MAX_AGE and not is_system(msgs[j])]
    if not pool:
        return []
    cos = emb[pool].astype(np.float32) @ emb[i].astype(np.float32)
    out = {pool[k] for k in np.argsort(-cos)[:N_EMB]}
    latest = {msgs[j]["author"]: j for j in pool}
    out |= {latest[a] for a in msgs[i]["mentions"] if a in latest}
    return sorted(out)


def base(ds):
    """discord-masked shares text, hence reranker scores, with discord: one pair file serves both."""
    return "discord" if ds.startswith("discord") else ds


def private(ds):
    return ds.startswith("discord")


def pairs(datasets):
    by_base = {}
    for ds in datasets:
        embs = load_emb(EMB, base(ds))
        for f in load_dataset(ds):
            fname = f["name"].removesuffix(".masked")
            for i in f["eval_ids"]:
                for j in candidates(f, i, embs[fname]):
                    by_base.setdefault(base(ds), {})[(fname, i, j)] = (fmt(f["messages"][i]), fmt(f["messages"][j]))
    for b, d in by_base.items():
        keys = sorted(d)
        path = CACHE / "pairs" / f"retr-{b}.npz"
        np.savez(path, query=np.array([d[k][0] for k in keys]), doc=np.array([d[k][1] for k in keys]))
        (CACHE / "pairs" / f"retr-{b}.meta.json").write_text(json.dumps(keys))
        if private(b):
            for p in path.parent.glob(f"retr-{b}*"):
                p.chmod(0o600)
        print(f"retrieval pairs {b}: {len(keys)} for {len({(k[0], k[1]) for k in keys})} targets", flush=True)


def collect(datasets):
    for ds in datasets:
        meta = json.loads((CACHE / "pairs" / f"retr-{base(ds)}.meta.json").read_text())
        sc = np.load(CACHE / "pairs" / f"retr-{base(ds)}.conv.npy")
        score = {tuple(k): float(v) for k, v in zip(meta, sc)}
        embs = load_emb(EMB, base(ds))
        out, kept = {}, 0
        for f in load_dataset(ds):
            fname = f["name"].removesuffix(".masked")
            for i in f["eval_ids"]:
                ranked = sorted(((j, score[(fname, i, j)]) for j in candidates(f, i, embs[fname])), key=lambda x: -x[1])
                top = [[j, round(p, 4)] for j, p in ranked[:TOP] if p >= MIN_P]
                if top:
                    out.setdefault(f["name"], {})[str(i)] = top
                    kept += 1
        path = PRIVATE_DIR / f"retrieval.{ds}.json" if private(ds) else CACHE / "retrieval" / f"{ds}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out))
        if private(ds):
            path.chmod(0o600)
        n = sum(len(f["eval_ids"]) for f in load_dataset(ds))
        print(f"retrieval {ds}: {kept}/{n} targets have a historical candidate with P>={MIN_P}", flush=True)


if __name__ == "__main__":
    {"pairs": pairs, "collect": collect}[sys.argv[1]](sys.argv[2:])
