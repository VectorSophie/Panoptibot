"""GPU encoders: message embeddings and cross-encoder pair scores. Run under gpuq (-G 1).

  python encode.py embed  MODEL DATASET...      -> cache/emb/<model>/<dataset>.npz   (one array per file)
  python encode.py rerank INSTRUCTION PAIRS.npz -> PAIRS.<instruction>.npy        (P(yes) per pair)

Models are loaded from the shared HF cache by exact revision (see models.yaml in the lab workspace).
"""
from __future__ import annotations

import os
import sys
import time

import numpy as np
import torch
from transformers import AutoModel, AutoModelForCausalLM, AutoTokenizer

from data import LAB, load_dataset

CACHE = LAB / "cache"
REVISIONS = {
    "Qwen/Qwen3-Embedding-4B": "5cf2132abc99cad020ac570b19d031efec650f2b",
    "Qwen/Qwen3-Embedding-0.6B": "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3",
    "BAAI/bge-m3": "5617a9f61b028005a4858fdac845db406aefb181",
    "Qwen/Qwen3-Reranker-8B": "77d193c791ed757ca307ee72715aa132723da912",
}
EMB_TASK = "Given a chat message, retrieve earlier messages from the same conversation thread"

# The reranker is asked two different questions so we can tell conversational structure apart from topical relevance.
INSTRUCTIONS = {
    "conv": "The Query is a message in a multi-party group chat and the Document is an earlier message from the same chat. "
            "Answer yes only if the Query belongs to the same conversation thread as the Document: it replies to it, answers it, "
            "reacts to it or directly continues it. Messages about a similar topic from a different exchange do not count.",
    "rel": "Given a web search query, retrieve relevant passages that answer the query",
}


def _rev(name):
    r = REVISIONS.get(name)
    return {"revision": r} if r and len(r) == 40 else {}


def fmt(m: dict) -> str:
    text = m["text"] if m["text"].strip() else ("[attachment]" if m.get("media") else "[empty]")
    return f"{m['name']}: {text}"[:1000]


@torch.inference_mode()
def embed(model_name: str, datasets: list[str], batch: int = 128):
    tok = AutoTokenizer.from_pretrained(model_name, padding_side="left", **_rev(model_name))
    model = AutoModel.from_pretrained(model_name, dtype=torch.bfloat16, **_rev(model_name)).cuda().eval()
    qwen = "Qwen3-Embedding" in model_name
    for ds in datasets:
        t0, out = time.time(), {}
        for f in load_dataset(ds):
            texts = [fmt(m) for m in f["messages"]]
            if qwen:  # every message acts as both query and document; queries carry the instruction
                texts = [f"Instruct: {EMB_TASK}\nQuery:{t}" for t in texts]
            order = np.argsort([len(x) for x in texts])  # length bucketing: far less padding
            vecs = np.zeros((len(texts), model.config.hidden_size), dtype=np.float16)
            for k in range(0, len(texts), batch):
                idx = order[k:k + batch]
                enc = tok([texts[i] for i in idx], padding=True, truncation=True, max_length=256, return_tensors="pt").to("cuda")
                h = model(**enc).last_hidden_state
                v = h[:, -1] if qwen else h[:, 0]  # last-token pooling (left padded) vs CLS for bge-m3
                vecs[idx] = torch.nn.functional.normalize(v.float(), dim=-1).cpu().numpy()
            out[f["name"]] = vecs
        path = CACHE / "emb" / model_name.replace("/", "__") / f"{ds}.npz"
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(path, **out)
        n = sum(len(v) for v in out.values())
        print(f"embed {model_name} {ds}: {n} msgs in {time.time() - t0:.0f}s, peak {torch.cuda.max_memory_allocated() / 2**30:.1f} GiB", flush=True)


@torch.inference_mode()
def embed_texts(texts: list[str], task: str | None = None, model_name: str = "Qwen/Qwen3-Embedding-4B") -> np.ndarray:
    """Normalised Qwen3-Embedding vectors for free texts (queries carry `task` as their instruction)."""
    tok = AutoTokenizer.from_pretrained(model_name, padding_side="left", **_rev(model_name))
    model = AutoModel.from_pretrained(model_name, dtype=torch.bfloat16, **_rev(model_name)).cuda().eval()
    texts = [f"Instruct: {task}\nQuery:{t}" if task else t for t in texts]
    out = []
    for k in range(0, len(texts), 64):
        enc = tok(texts[k:k + 64], padding=True, truncation=True, max_length=512, return_tensors="pt").to("cuda")
        v = model(**enc).last_hidden_state[:, -1]
        out.append(torch.nn.functional.normalize(v.float(), dim=-1).cpu().numpy())
    del model
    torch.cuda.empty_cache()
    return np.concatenate(out) if out else np.zeros((0, 2560), dtype=np.float32)


@torch.inference_mode()
def rerank(instruction: str, pairs_path: str, batch: int = 64):
    """pairs npz holds parallel string arrays `query` and `doc` (already formatted)."""
    name = "Qwen/Qwen3-Reranker-8B"
    tok = AutoTokenizer.from_pretrained(name, padding_side="left", **_rev(name))
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.bfloat16, **_rev(name)).cuda().eval()
    yes, no = tok.convert_tokens_to_ids("yes"), tok.convert_tokens_to_ids("no")
    prefix = ("<|im_start|>system\nJudge whether the Document meets the requirements based on the Query and the Instruct "
              "provided. Note that the answer can only be \"yes\" or \"no\".<|im_end|>\n<|im_start|>user\n")
    suffix = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
    p = np.load(pairs_path, allow_pickle=False)
    uniq, inv = np.unique(np.stack([p["query"], p["doc"]], 1), axis=0, return_inverse=True)  # score each distinct pair once
    q, d = uniq[:, 0], uniq[:, 1]
    order = np.argsort([len(a) + len(b) for a, b in zip(q, d)])  # length bucketing
    scores = np.zeros(len(q), dtype=np.float32)
    t0 = time.time()
    for k in range(0, len(order), batch):
        idx = order[k:k + batch]
        texts = [f"{prefix}<Instruct>: {INSTRUCTIONS[instruction]}\n<Query>: {q[i]}\n<Document>: {d[i]}{suffix}" for i in idx]
        enc = tok(texts, padding=True, truncation=True, max_length=768, return_tensors="pt").to("cuda")
        logits = model(**enc).logits[:, -1, [no, yes]].float()
        scores[idx] = torch.softmax(logits, -1)[:, 1].cpu().numpy()
    out = pairs_path.replace(".npz", f".{instruction}.npy")
    np.save(out, scores[inv.reshape(-1)])
    if "discord" in out:
        os.chmod(out, 0o600)
    print(f"rerank {instruction}: {len(inv)} pairs, {len(q)} distinct, in {time.time() - t0:.0f}s "
          f"({len(q) / (time.time() - t0):.0f}/s), peak {torch.cuda.max_memory_allocated() / 2**30:.1f} GiB", flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "embed":
        embed(sys.argv[2], sys.argv[3:])
    elif sys.argv[1] == "rerank":
        rerank(sys.argv[2], sys.argv[3])
