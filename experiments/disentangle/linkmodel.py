"""Reply-link prediction: structural baselines, embedding/reranker scorers and a learned pairwise ranker.

Every method outputs links {(child_idx, parent_idx)} (a self-link starts a conversation) for the evaluated
messages of each file. Training and calibration use only the IRC train split (CC-BY-4.0). Discord samples are
scored with the IRC-trained model; nothing is trained on Discord content.

  python linkmodel.py stage1      # baselines + learned ranker without reranker; writes reranker pair files
  python linkmodel.py stage2      # adds reranker features; writes results table and Discord links
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

from data import LAB, PRIVATE_DIR, load_dataset
from encode import CACHE, fmt
from metrics import all_metrics

W = 50          # candidate window (previous messages)
TOPK = 8        # candidates passed to the reranker
SEED = 0
RESULTS = LAB / "results"
EMB_MODELS = ["Qwen__Qwen3-Embedding-4B", "Qwen__Qwen3-Embedding-0.6B", "BAAI__bge-m3"]
DISCORD = ["discord", "discord-masked"]   # Discord datasets the IRC-trained models are applied to (never trained on)
RERANK_TRAIN_FILES = 40   # reranker features are computed on a fixed subset of train files (sorted by name)

FEATURES = ["is_self", "log_dist", "log_dt_min", "same_author", "i_addr_j", "j_addr_i", "explicit_reply",
            "j_latest_of_author", "i_system", "j_system", "i_has_addr", "i_has_reply", "j_question", "i_len", "j_len",
            "i_author_recent", "log_gap_prev", "cos", "cos_rank", "cos_minus_max"]


def is_system(m):
    return m["author"] == "=SYSTEM="


def file_index(f):
    """Per message: latest message idx of each author before it (sliding), and recent authors."""
    latest, latest_at = {}, []
    for m in f["messages"]:
        latest_at.append(dict(latest))
        latest[m["author"]] = m["idx"]
    return latest_at


def pair_rows(f, i, latest_at, emb=None):
    msgs = f["messages"]
    mi = msgs[i]
    cands = list(range(max(0, i - W), i + 1))
    cos = (emb[cands].astype(np.float32) @ emb[i].astype(np.float32)) if emb is not None else np.zeros(len(cands))
    cos[-1] = 0.0
    others = cos[:-1]
    cmax = float(others.max()) if len(others) else 0.0
    rank = np.argsort(np.argsort(-others)) if len(others) else np.array([])
    gap_prev = (mi["t"] - msgs[i - 1]["t"]) / 60 if i else 0.0
    recent = {msgs[k]["author"] for k in range(max(0, i - W), i)}
    rows = []
    for c, j in enumerate(cands):
        mj = msgs[j]
        self_ = j == i
        rows.append([
            float(self_), math.log1p(i - j), math.log1p(max(0.0, (mi["t"] - mj["t"]) / 60)),
            float(mi["author"] == mj["author"] and not self_), float(mj["author"] in mi["mentions"] and not self_),
            float(mi["author"] in mj["mentions"] and not self_), float(mi.get("reply_to") == j and not self_),
            float(latest_at[i].get(mj["author"]) == j and not self_), float(is_system(mi)), float(is_system(mj)),
            float(bool(mi["mentions"])), float(mi.get("reply_to") is not None), float("?" in mj["text"]),
            math.log1p(len(mi["text"])), math.log1p(len(mj["text"])), float(mi["author"] in recent),
            math.log1p(max(0.0, gap_prev)), float(cos[c]), float(rank[c] / W) if not self_ else 1.0,
            float(cos[c] - cmax) if not self_ else 0.0,
        ])
    return cands, np.array(rows, dtype=np.float32)


def load_emb(model, ds):
    p = CACHE / "emb" / model / f"{ds}.npz"
    return dict(np.load(p)) if p.exists() else None


def build(ds, emb_model=None, files=None):
    """All (i, candidate) rows for evaluated messages: X, y, group ids, candidate idx, file names."""
    data = load_dataset(ds)
    if files is not None:
        data = [f for f in data if f["name"] in files]
    embs = load_emb(emb_model, ds) if emb_model else None
    X, y, grp, cand, fname = [], [], [], [], []
    g = 0
    for f in data:
        latest_at = file_index(f)
        gold = f["gold"] or set()
        e = embs[f["name"]] if embs else None
        for i in f["eval_ids"]:
            cands, rows = pair_rows(f, i, latest_at, e)
            X.append(rows)
            y.extend(float((i, j) in gold) for j in cands)
            grp.extend([g] * len(cands))
            cand.extend(cands)
            fname.extend([f["name"]] * len(cands))
            g += 1
    return data, np.concatenate(X), np.array(y), np.array(grp), np.array(cand), np.array(fname)


def argmax_links(scores, grp, cand, fname, child_of_group):
    links = {}
    order = np.lexsort((-scores, grp))
    seen = set()
    for k in order:
        if grp[k] in seen:
            continue
        seen.add(grp[k])
        links.setdefault(fname[k], set()).add((child_of_group[grp[k]], int(cand[k])))
    return links


def children(data):
    return [i for f in data for i in f["eval_ids"]]


def evaluate(data, pred_links):
    per = {}
    gold_all, pred_all, ids_all, order_all = set(), set(), [], []
    for f in data:  # pool all files into one evaluation, keys namespaced by file (as the official scorer does)
        ns = lambda x: (f["name"], x)  # noqa: E731
        gold_all |= {(ns(a), ns(b)) for a, b in f["gold"]}
        pred_all |= {(ns(a), ns(b)) for a, b in pred_links.get(f["name"], set())}
        ids_all += [ns(i) for i in f["eval_ids"]]
        order_all += [ns(m["idx"]) for m in f["messages"]]
    per = all_metrics(gold_all, pred_all, ids_all, order_all)
    return per


# ---------------- unlearned baselines ----------------
def baseline_links(data, kind, emb=None, thr=None):
    out = {}
    for f in data:
        msgs, latest_at, links = f["messages"], file_index(f), set()
        for i in f["eval_ids"]:
            m = msgs[i]
            if is_system(m) or i == 0:
                links.add((i, i)); continue
            addr = [latest_at[i][a] for a in m["mentions"] if a in latest_at[i]]
            prev = next((k for k in range(i - 1, -1, -1) if not is_system(msgs[k])), i)
            if kind == "previous":
                p = prev
            elif kind == "silence30":
                p = prev if (m["t"] - msgs[prev]["t"]) < 1800 else i
            elif kind == "explicit":
                p = m["reply_to"] if m.get("reply_to") is not None else (max(addr) if addr else i)
            elif kind == "explicit+author":
                own = latest_at[i].get(m["author"])
                p = m["reply_to"] if m.get("reply_to") is not None else (
                    max(addr) if addr else (own if own is not None and m["t"] - msgs[own]["t"] < 600 else i))
            elif kind == "author-grouping":  # Katoch: one thread per speaker
                p = latest_at[i].get(m["author"], i)
            elif kind == "embedding-argmax":  # topical similarity alone
                e = emb[f["name"]].astype(np.float32)
                cands = list(range(max(0, i - W), i))
                sims = e[cands] @ e[i]
                k = int(np.argmax(sims))
                p = cands[k] if sims[k] >= thr else i
            links.add((i, p))
        out[f["name"]] = links
    return out


def fit(X, y):
    clf = HistGradientBoostingClassifier(max_iter=300, learning_rate=0.08, max_leaf_nodes=31,
                                         l2_regularization=1.0, random_state=SEED)
    t0 = time.time()
    clf.fit(X, y)
    return clf, time.time() - t0


def fmt_row(name, r, extra=""):
    return (f"| {name} | {r['link_p']:.1f} | {r['link_r']:.1f} | {r['link_f']:.1f} | {r['scaled_vi']:.1f} | "
            f"{r['vi_merge']:.3f} | {r['vi_split']:.3f} | {r['one_to_one']:.1f} | {r['ari']:.1f} | {r['em_p']:.1f} | "
            f"{r['em_r']:.1f} | {r['em_f']:.1f} | {r['interrupted_kept']:.1f} | {r['single_p']:.1f}/{r['single_r']:.1f} |{extra}")


HEADER = ("| method | link P | link R | link F | VI (scaled) | H(G|P) merge | H(P|G) split | 1-1 | ARI | EM P | EM R | EM F1 | "
          "interrupted kept | singleton P/R | notes |\n|" + "---|" * 16)


def stage1():
    RESULTS.mkdir(parents=True, exist_ok=True)
    test = load_dataset("irc-test")
    rows, res = [], {}
    cover = np.mean([any(i - W <= p <= i for (c, p) in f["gold"] if c == i) for f in test for i in f["eval_ids"]])
    print(f"gold parent inside window W={W}: {100 * cover:.1f}% of test messages", flush=True)
    for kind in ["previous", "silence30", "explicit", "explicit+author", "author-grouping"]:
        res[kind] = evaluate(test, baseline_links(test, kind))
        rows.append(fmt_row(kind, res[kind], " unlearned |"))
    # topical similarity alone, threshold tuned on dev
    dev = load_dataset("irc-dev")
    for em in EMB_MODELS:
        ed, et = load_emb(em, "irc-dev"), load_emb(em, "irc-test")
        if ed is None:
            continue
        best = max(np.arange(0.3, 0.95, 0.05), key=lambda th: evaluate(dev, baseline_links(dev, "embedding-argmax", ed, th))["link_f"])
        r = evaluate(test, baseline_links(test, "embedding-argmax", et, best))
        res[f"embedding-argmax {em}"] = r
        rows.append(fmt_row(f"embedding argmax ({em.split('__')[1]})", r, f" topical only, thr {best:.2f} (dev) |"))
    # learned pairwise ranker, with and without embeddings
    for em in [None] + EMB_MODELS:
        if em and load_emb(em, "irc-train") is None:
            continue
        _, Xtr, ytr, *_ = build("irc-train", em)
        cols = slice(None) if em else slice(0, FEATURES.index("cos"))
        clf, secs = fit(Xtr[:, cols], ytr)
        data, X, y, grp, cand, fname = build("irc-test", em)
        links = argmax_links(clf.predict_proba(X[:, cols])[:, 1], grp, cand, fname, children(data))
        name = f"ranker struct+{em.split('__')[1]}" if em else "ranker struct"
        res[name] = evaluate(data, links)
        rows.append(fmt_row(name, res[name], f" HGB, IRC train, fit {secs:.0f}s |"))
        print(rows[-1], flush=True)
        if em == "Qwen__Qwen3-Embedding-4B":
            write_pairs(clf, em)
    (RESULTS / "stage1.md").write_text(HEADER + "\n" + "\n".join(rows) + "\n")
    (RESULTS / "stage1.json").write_text(json.dumps(res, indent=1, default=float))
    print(HEADER + "\n" + "\n".join(rows))


def write_pairs(clf, em):
    """Top-K candidates (excluding self) per evaluated message, formatted for the reranker, with thread context."""
    train_files = sorted(f["name"] for f in load_dataset("irc-train"))[:RERANK_TRAIN_FILES]
    for ds, files in [("irc-train", set(train_files)), ("irc-dev", None), ("irc-test", None)] + [(d, None) for d in DISCORD]:
        if ds.startswith("discord") and not list(PRIVATE_DIR.glob("sample*.jsonl")):
            continue
        data, X, y, grp, cand, fname = build(ds, em, files)
        s = clf.predict_proba(X)[:, 1]
        by_file = {f["name"]: f for f in data}
        best_parent = {}  # stage-1 parent of every evaluated message, used as the candidate's thread context
        for k in np.lexsort((-s, grp)):
            ch = children(data)[grp[k]]
            best_parent.setdefault((fname[k], ch), int(cand[k]))
        q, d, meta = [], [], []
        for g in np.unique(grp):
            ks = np.where(grp == g)[0]
            ch = children(data)[g]
            ks = [k for k in ks[np.argsort(-s[ks])] if cand[k] != ch][:TOPK]
            f = by_file[fname[ks[0]]] if ks else None
            for k in ks:
                j = int(cand[k])
                pj = best_parent.get((fname[k], j), j)
                ctx = f"(earlier in its thread) {fmt(f['messages'][pj])}\n" if pj != j else ""
                q.append(fmt(f["messages"][ch]))
                d.append(ctx + fmt(f["messages"][j]))
                meta.append((fname[k], ch, j))
        path = CACHE / "pairs" / f"{ds}.npz"
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(path, query=np.array(q), doc=np.array(d))
        (CACHE / "pairs" / f"{ds}.meta.json").write_text(json.dumps(meta))
        if ds.startswith("discord"):
            for p in path.parent.glob("discord*"):
                p.chmod(0o600)
        print(f"pairs {ds}: {len(q)}", flush=True)


def rerank_lookup(ds, instr):
    meta = json.loads((CACHE / "pairs" / f"{ds}.meta.json").read_text())
    sc = np.load(CACHE / "pairs" / f"{ds}.{instr}.npy")
    return {(a, b, c): float(v) for (a, b, c), v in zip(meta, sc)}


def restricted(ds, em, files, lookups):
    """Rows restricted to top-K + self, with one reranker column per lookup (self rows get 0)."""
    data, X, y, grp, cand, fname = build(ds, em, files)
    chs = children(data)
    keep = np.array([(f, chs[g], int(c)) in lookups[0] or chs[g] == c for f, g, c in zip(fname, grp, cand)])
    extra = np.array([[lk.get((f, chs[g], int(c)), 0.0) for lk in lookups] for f, g, c in zip(fname, grp, cand)],
                     dtype=np.float32).reshape(len(cand), len(lookups))
    X = np.hstack([X, extra])
    return data, X[keep], y[keep], grp[keep], cand[keep], fname[keep]


def stage2():
    em = "Qwen__Qwen3-Embedding-4B"
    train_files = set(sorted(f["name"] for f in load_dataset("irc-train"))[:RERANK_TRAIN_FILES])
    rows, res = [], {}
    n_base = len(FEATURES)
    variants = {"top-K, no reranker": [], "+ reranker (relevance instruction)": ["rel"],
                "+ reranker (conversation instruction)": ["conv"], "+ reranker (both)": ["conv", "rel"]}
    models = {}
    for name, instrs in variants.items():
        lk_tr = [rerank_lookup("irc-train", i) for i in instrs] or [rerank_lookup("irc-train", "conv")]
        lk_te = [rerank_lookup("irc-test", i) for i in instrs] or [rerank_lookup("irc-test", "conv")]
        _, Xtr, ytr, *_ = restricted("irc-train", em, train_files, lk_tr)
        data, X, y, grp, cand, fname = restricted("irc-test", em, None, lk_te)
        cols = list(range(n_base)) + [n_base + k for k in range(len(instrs))]
        clf, secs = fit(Xtr[:, cols], ytr)
        links = argmax_links(clf.predict_proba(X[:, cols])[:, 1], grp, cand, fname, children(data))
        res[name] = evaluate(data, links)
        rows.append(fmt_row(f"ranker struct+emb4B {name}", res[name], f" {len(train_files)} train files |"))
        models[name] = (clf, cols, instrs)
        print(rows[-1], flush=True)
    # reranker alone (argmax over top-K, self if below a dev-tuned threshold), to see what it captures by itself
    dev = load_dataset("irc-dev")
    for instr in ["conv", "rel"]:
        def links_for(ds_data, lk, thr):
            out = {}
            for (f, ch, j), v in lk.items():
                cur = out.setdefault(f, {}).get(ch)
                if cur is None or v > cur[1]:
                    out[f][ch] = (j, v)
            return {f["name"]: {(i, out.get(f["name"], {}).get(i, (i, 0))[0] if out.get(f["name"], {}).get(i, (i, 0))[1] >= thr else i)
                                for i in f["eval_ids"]} for f in ds_data}
        lk_d, lk_t = rerank_lookup("irc-dev", instr), rerank_lookup("irc-test", instr)
        thr = max(np.arange(0.05, 1.0, 0.05), key=lambda t: evaluate(dev, links_for(dev, lk_d, t))["link_f"])
        test = load_dataset("irc-test")
        r = evaluate(test, links_for(test, lk_t, thr))
        res[f"reranker-only {instr}"] = r
        rows.append(fmt_row(f"reranker argmax over top-K ({instr})", r, f" thr {thr:.2f} (dev) |"))
    (RESULTS / "stage2.md").write_text(HEADER + "\n" + "\n".join(rows) + "\n")
    (RESULTS / "stage2.json").write_text(json.dumps(res, indent=1, default=float))
    print(HEADER + "\n" + "\n".join(rows))
    for ds in ["irc-dev", "irc-test"] + DISCORD:
        score_dataset(ds, em, models["+ reranker (conversation instruction)"])


def score_dataset(ds, em, model):
    """Per-candidate link probabilities (top-K + self) for every evaluated message. Discord output is private."""
    pairs = CACHE / "pairs" / f"{ds}.conv.npy"
    if not pairs.exists():
        return
    clf, cols, instrs = model
    lks = [rerank_lookup(ds, i) for i in instrs]
    data, X, y, grp, cand, fname = restricted(ds, em, None, lks)
    s = clf.predict_proba(X[:, cols])[:, 1]
    chs = children(data)
    out = {}
    for g, c, f, v in zip(grp, cand, fname, s):
        out.setdefault(f, {}).setdefault(str(chs[g]), []).append([int(c), float(v)])
    private = ds.startswith("discord")
    for f, d in out.items():
        p = (PRIVATE_DIR if private else CACHE / "scores") / f"{f}.scores.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d))
        if private:
            p.chmod(0o600)
    print(f"scores written: {ds}, {len(out)} files", flush=True)


if __name__ == "__main__":
    {"stage1": stage1, "stage2": stage2}[sys.argv[1]]()
