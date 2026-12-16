"""Conversational memory retrieval: which historical CONVERSATION does a long-range message continue?

Long-range targets: Discord hidden replies (discord-masked) and IRC gold links whose parent is more than 40
messages back. At each target the memory is the set of conversations that existed just before it: replayed from a
finished plain DLA run (Discord, IRC) or the gold conversations (IRC). The correct conversation is the one that
contains the parent. A target is "available in the window" if that conversation has a member among the last 40
messages; otherwise it needs historical retrieval over the conversations active in the past 7 days (at most 60, most
recent first).

Candidate generators (each ranks the historical conversations):
  msg-sem        best member cosine to the raw target embedding (message-level retrieval mapped to conversations)
  conv-centroid  conversation centroid; conv-recent: mean of its last 5 members; conv-medoid: representative member
  ctx-*          the same with a contextualised query: 3 previous messages + target + 2 following
  author-*       the same with the author's 3 latest messages + target as the query
  segment        cosine between the contextualised query and the embedded text of the conversation's latest segment
  rerank-conv    Qwen3-Reranker (conversation instruction) on (contextualised query, latest segment text)
  participant    conversations the author took part in, most recent participation first
  temporal       most recently active first
  union@5        union of the top 5 of the semantic, participant and temporal generators
  learned        gradient boosting over all cheap features, trained on IRC train long-range targets (gold memory);
                 never trained or tuned on Discord
Plus: exact-parent message retrieval, the reranker's discrimination of parents against plausible negatives, and a
check of whether the parent author's recent messages are in the correct conversation.

  python convmem.py prep [SET...]   (gpuq -G 1) contextual query and segment embeddings, reranker pair files
  python encode.py rerank conv ../cache/pairs/cm-<set>.npz      for each pair file prep lists
  python convmem.py eval     -> results/convmem.json (counts and recall only)
"""
from __future__ import annotations

import bisect
import json
import math
import random
import sys
from collections import Counter, defaultdict

import numpy as np

from data import PRIVATE_DIR, load_dataset
from encode import CACHE, fmt
from graph import components, llm_decisions
from linkmodel import RESULTS, is_system, load_emb

EMB = "Qwen__Qwen3-Embedding-4B"
WIN, MAX_AGE, CAP = 40, 7 * 86400, 60
QUERY_TASK = "Given a chat excerpt around a target message, retrieve earlier messages from the conversation the target belongs to"
SETS = {  # name -> (dataset, memory)
    "irc-train-gold": ("irc-train", "gold"), "irc-test-gold": ("irc-test", "gold"), "irc-test-plain": ("irc-test", "plain"),
    "discord-plain": ("discord-masked", "plain")}
EVAL_SETS = ["irc-test-gold", "irc-test-plain", "discord-plain"]
OUT = CACHE / "convmem"


def private(name):
    return name.startswith("discord")


def state_of(f, ds, memory):
    """message idx -> conversation id, for evaluated messages, from gold links or a finished plain DLA run."""
    if memory == "gold":
        return {m: k for k, cv in enumerate(components(f["eval_ids"], f["gold"])) for m in cv}
    p = (PRIVATE_DIR / f"llm.Qwen4-35B-A3B.{ds}.prev40.subs5.think.json" if ds.startswith("discord")
         else RESULTS / "llm" / f"Qwen4-35B-A3B.{ds}.prev40.subs5.think.json")
    dec = llm_decisions(p).get(f["name"], {})
    return {k: v["dialogue"] for k, v in dec.items()}


def targets(name):
    ds, memory = SETS[name]
    for f in load_dataset(ds):
        msgs, ids = f["messages"], set(f["eval_ids"])
        if ds.startswith("discord"):
            pairs = {(m["idx"], m["gold_reply"]) for m in msgs if "gold_reply" in m}
            group = "natural" if f["name"].startswith(("sample1", "sample2", "sample3")) else "challenge"
        else:
            pairs, group = {(c, p) for c, p in f["gold"] if c != p}, "irc"
        long = sorted((c, p) for c, p in pairs if c in ids and p in ids and c - p > WIN)
        if not long:
            continue
        conv = state_of(f, ds, memory)
        if not conv:
            continue
        order = sorted(conv)
        members = defaultdict(list)
        for k in order:
            members[conv[k]].append(k)
        for c, p in long:
            if p not in conv:
                continue
            yield {"f": f, "c": c, "p": p, "group": group, "conv": conv, "members": members, "order": order,
                   "addressed": msgs[p]["author"] in msgs[c]["mentions"] and not ds.startswith("discord")}


def memory_at(t):
    """Recent conversations (window) and historical candidates (older, active within 7 days, most recent first)."""
    f, c, conv, members = t["f"], t["c"], t["conv"], t["members"]
    msgs = f["messages"]
    recent = {conv[k] for k in range(c - WIN, c) if k in conv}
    hist = []
    for d, ms in members.items():
        before = ms[:bisect.bisect_left(ms, c)]
        if not before or d in recent:
            continue
        # IRC logs carry HH:MM only and day rollovers inflate gaps, so the age cap applies to Discord only
        if not f["name"].startswith("sample") or msgs[c]["t"] - msgs[before[-1]]["t"] <= MAX_AGE:
            hist.append((before[-1], d, before))
    hist.sort(reverse=True)
    return recent, [(d, before) for _, d, before in hist[:CAP]], len(hist)


def ctx_text(msgs, c):
    prev = [fmt(msgs[k]) for k in range(max(0, c - 3), c)]
    nxt = [fmt(msgs[k]) for k in range(c + 1, min(len(msgs), c + 3))]
    return "\n".join(prev + [">> " + fmt(msgs[c])] + nxt)


def author_text(msgs, c):
    own = [k for k in range(c - 1, max(-1, c - 400), -1) if msgs[k]["author"] == msgs[c]["author"]][:3]
    return "\n".join([fmt(msgs[k]) for k in sorted(own)] + [">> " + fmt(msgs[c])])


def segment_text(msgs, before):
    return "\n".join(fmt(msgs[k]) for k in before[-6:])


def key(t):
    return f"{t['f']['name']}:{t['c']}"


# ---------------- prep (GPU) ----------------
def prep(names=None):
    from encode import embed_texts
    OUT.mkdir(parents=True, exist_ok=True)
    listing = []
    for name in names or SETS:
        ts = list(targets(name))
        q_ctx = {key(t): ctx_text(t["f"]["messages"], t["c"]) for t in ts}
        q_auth = {key(t): author_text(t["f"]["messages"], t["c"]) for t in ts}
        keys = sorted(q_ctx)
        vec = {"keys": keys, "ctx": embed_texts([q_ctx[k] for k in keys], QUERY_TASK),
               "auth": embed_texts([q_auth[k] for k in keys], QUERY_TASK)}
        seg_keys, seg_txt, pq, pd, meta = [], [], [], [], []
        if name in EVAL_SETS:
            for t in ts:
                msgs = t["f"]["messages"]
                _, hist, _ = memory_at(t)
                for d, before in hist:
                    seg_keys.append(f"{key(t)}|{d}")
                    seg_txt.append(segment_text(msgs, before))
                    pq.append(q_ctx[key(t)])
                    pd.append(seg_txt[-1])
                    meta.append(["conv", key(t), d])
                # message-level discrimination: the parent against plausible negatives
                for j in msg_candidates(t):
                    pq.append(fmt(msgs[t["c"]]))
                    pd.append(fmt(msgs[j]))
                    meta.append(["msg", key(t), j])
            vec["seg_keys"] = seg_keys
            vec["seg"] = embed_texts(seg_txt) if seg_txt else np.zeros((0, 2560), np.float32)
            path = CACHE / "pairs" / f"cm-{name}.npz"
            np.savez(path, query=np.array(pq), doc=np.array(pd))
            (CACHE / "pairs" / f"cm-{name}.meta.json").write_text(json.dumps(meta))
            listing.append(str(path))
            if private(name):
                path.chmod(0o600)
                (CACHE / "pairs" / f"cm-{name}.meta.json").chmod(0o600)
        vp = OUT / f"{name}.npz"
        np.savez(vp, keys=np.array(vec["keys"]), ctx=vec["ctx"], auth=vec["auth"],
                 seg_keys=np.array(vec.get("seg_keys", [])), seg=vec.get("seg", np.zeros((0, 2560), np.float32)))
        if private(name):
            vp.chmod(0o600)
        print(f"{name}: {len(ts)} long-range targets, {len(pq)} reranker pairs", flush=True)
    print("rerank next:", " ".join(listing))


def msg_candidates(t):
    """Parent + plausible negatives: 5 temporal neighbours of the parent by other authors and 5 embedding-nearest
    messages, none in the parent's conversation (gold) or reply chain (Discord)."""
    f, c, p, conv = t["f"], t["c"], t["p"], t["conv"]
    msgs = f["messages"]
    bad = {k for k in conv if conv[k] == conv[p]} if "gold_reply" not in msgs[c] else {p, c} | {
        m["idx"] for m in msgs if m.get("gold_reply") in (p, c)} | {msgs[p].get("gold_reply"), msgs[c].get("gold_reply")}
    pool = [k for k in range(max(0, p - 15), min(c - WIN, p + 16)) if k not in bad and msgs[k]["author"] != msgs[c]["author"]
            and not is_system(msgs[k])]
    near = sorted(pool, key=lambda k: abs(k - p))[:5]
    emb = file_emb(f)
    older = [k for k in range(0, c - WIN) if k not in bad and k not in near and not is_system(msgs[k])]
    top = [older[k] for k in np.argsort(-(emb[older].astype(np.float32) @ emb[c].astype(np.float32)))[:5]] if older else []
    return [p] + near + top


_EMB_CACHE = {}


def file_emb(f):
    """Message embeddings of one file (Discord masked files share the unmasked text embeddings)."""
    name = f["name"].removesuffix(".masked")
    if name not in _EMB_CACHE:
        for ds in ("discord", "irc-test", "irc-train", "irc-dev"):
            if ds not in _DS_EMB:
                _DS_EMB[ds] = load_emb(EMB, ds) or {}
            e = _DS_EMB[ds]
            if name in e:
                _EMB_CACHE[name] = e[name]
                break
    return _EMB_CACHE[name]


_DS_EMB = {}


# ---------------- features and evaluation ----------------
def norm(v):
    return v / (np.linalg.norm(v) + 1e-9)


def feats(t, d, before, emb, q, recent_authors):
    f, c = t["f"], t["c"]
    msgs = f["messages"]
    E = emb[before[-60:]].astype(np.float32)
    cen, rec = norm(E.mean(0)), norm(E[-5:].mean(0))
    sims = E @ E.T
    med = E[int(np.argmax(sims.sum(1)))]
    row = {}
    for qn, qv in q.items():
        row[f"{qn}-maxsim"] = float((E @ qv).max())
        row[f"{qn}-centroid"] = float(cen @ qv)
        row[f"{qn}-recent"] = float(rec @ qv)
        row[f"{qn}-medoid"] = float(med @ qv)
    me = msgs[c]["author"]
    parts = {msgs[k]["author"] for k in before}
    mine = [k for k in before if msgs[k]["author"] == me]
    own_recent = [k for k in range(c - 1, max(-1, c - 400), -1) if msgs[k]["author"] == me][:3]
    partners = {msgs[j]["author"] for k in own_recent for j in range(max(0, k - 2), min(c, k + 3))} - {me}
    row.update({
        "author_in": float(bool(mine)), "author_gap": math.log1p(c - mine[-1]) if mine else 10.0,
        "participants": math.log1p(len(parts)), "recent_overlap": float(len(parts & recent_authors)),
        "partner_overlap": float(len(parts & partners)), "mentions_participant": float(bool(set(msgs[c]["mentions"]) & parts)),
        "since_last": math.log1p(c - before[-1]), "since_last_s": math.log1p(max(0.0, msgs[c]["t"] - msgs[before[-1]]["t"])),
        "size": math.log1p(len(before)), "active_6h": float(msgs[c]["t"] - msgs[before[-1]]["t"] <= 6 * 3600)})
    return row


GENERATORS = {
    "msg-sem": lambda r: r["raw-maxsim"], "conv-centroid": lambda r: r["raw-centroid"], "conv-recent": lambda r: r["raw-recent"],
    "conv-medoid": lambda r: r["raw-medoid"], "ctx-maxsim": lambda r: r["ctx-maxsim"], "ctx-centroid": lambda r: r["ctx-centroid"],
    "ctx-recent": lambda r: r["ctx-recent"], "author-maxsim": lambda r: r["auth-maxsim"], "author-recent": lambda r: r["auth-recent"],
    "segment": lambda r: r.get("segment", -1.0), "rerank-conv": lambda r: r.get("rerank", -1.0),
    "participant": lambda r: r["author_in"] * 100 - r["author_gap"] + 0.1 * r["partner_overlap"],
    "temporal": lambda r: -r["since_last"],
}
UNION = ["msg-sem", "ctx-recent", "segment", "participant", "temporal"]
CHEAP = None  # feature names used by the learned model (set on first use: everything except segment/rerank)


def rows_for(name, with_pairs=True):
    vec = np.load(OUT / f"{name}.npz")
    kidx = {k: i for i, k in enumerate(vec["keys"])}
    seg = {k: i for i, k in enumerate(vec["seg_keys"])}
    rr = {}
    pp = CACHE / "pairs" / f"cm-{name}.conv.npy"
    if with_pairs and pp.exists():
        meta = json.loads((CACHE / "pairs" / f"cm-{name}.meta.json").read_text())
        for (kind, k, x), s in zip(meta, np.load(pp)):
            rr[(kind, k, x)] = float(s)
    ds = SETS[name][0]
    out = []
    for t in targets(name):
        f, c, p = t["f"], t["c"], t["p"]
        emb = file_emb(f)
        k = key(t)
        if k not in kidx:
            continue
        q = {"raw": emb[c].astype(np.float32), "ctx": vec["ctx"][kidx[k]].astype(np.float32), "auth": vec["auth"][kidx[k]].astype(np.float32)}
        recent, hist, n_hist = memory_at(t)
        recent_authors = {f["messages"][j]["author"] for j in range(c - WIN, c)}
        gold = t["conv"][p]
        cands = []
        for d, before in hist:
            r = feats(t, d, before, emb, q, recent_authors)
            r["_last"] = before[-1]
            sk = f"{k}|{d}"
            if sk in seg:
                r["segment"] = float(vec["seg"][seg[sk]].astype(np.float32) @ q["ctx"])
            if ("conv", k, d) in rr:
                r["rerank"] = rr[("conv", k, d)]
            cands.append((d, r))
        # the 55/62 check: is the parent author's latest message in the window in the correct conversation?
        pa = f["messages"][p]["author"]
        lastpa = next((j for j in range(c - 1, c - WIN - 1, -1) if f["messages"][j]["author"] == pa), None)
        msg_scores = {x: rr[("msg", k, x)] for (kind, kk, x) in rr if kind == "msg" and kk == k} if rr else {}
        out.append({"t": t, "gold": gold, "in_window": gold in recent, "in_cap": any(d == gold for d, _ in hist), "n_hist": n_hist,
                    "cands": cands, "pa_recent": lastpa is not None, "pa_recent_same_conv": lastpa is not None and t["conv"].get(lastpa) == gold,
                    "msg_scores": msg_scores, "group": t["group"]})
    return out


def recall_at(rows, score, ks=(1, 3, 5, 10)):
    hits = Counter()
    for r in rows:
        ranked = [d for d, _ in sorted(r["cands"], key=lambda x: -score(x[1]))]
        rank = ranked.index(r["gold"]) + 1 if r["gold"] in ranked else None
        for k in ks:
            hits[k] += rank is not None and rank <= k
    return {f"R@{k}": hits[k] for k in ks}


def learned_model():
    from sklearn.ensemble import HistGradientBoostingClassifier
    global CHEAP
    X, y = [], []
    for r in rows_for("irc-train-gold", with_pairs=False):
        if r["in_window"]:
            continue
        for d, f in r["cands"]:
            CHEAP = CHEAP or sorted(k for k in f if k not in ("segment", "rerank", "_last"))
            X.append([f[k] for k in CHEAP])
            y.append(float(d == r["gold"]))
    clf = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.08, random_state=0).fit(np.array(X), np.array(y))
    print(f"learned combination: trained on {int(sum(y))} positives / {len(y)} candidates from IRC train (gold memory)", flush=True)
    return clf


def evaluate():
    clf = learned_model()
    res = {}
    for name in EVAL_SETS:
        if not (OUT / f"{name}.npz").exists():
            continue
        rows = rows_for(name)
        if not rows:
            continue
        for r in rows:
            for d, f in r["cands"]:
                f["learned"] = float(clf.predict_proba(np.array([[f[k] for k in CHEAP]]))[0, 1])
        gens = dict(GENERATORS) | {"learned": lambda r: r["learned"]}
        for group in sorted({r["group"] for r in rows}):
            rs = [r for r in rows if r["group"] == group]
            need = [r for r in rs if not r["in_window"]]
            out = {"targets": len(rs), "conversation_in_window": sum(r["in_window"] for r in rs), "needs_retrieval": len(need),
                   "gold_within_7d_cap": sum(r["in_cap"] for r in need),
                   "median_historical_candidates": float(np.median([len(r["cands"]) for r in need])) if need else 0,
                   "parent_author_spoke_in_window": sum(r["pa_recent"] for r in rs),
                   "that_message_in_correct_conversation": sum(r["pa_recent_same_conv"] for r in rs)}
            out["generators"] = {g: recall_at(need, fn) for g, fn in gens.items()}
            out["pool_size_curve"] = {g: recall_at(need, gens[g], ks=(1, 2, 3, 5, 8, 12, 20))
                                      for g in ("learned", "rerank-conv", "participant", "msg-sem", "ctx-recent")}
            if name == "irc-test-plain":
                # earlier assignment errors: is the parent's predicted conversation the same as its gold conversation?
                clean, dirty = [], []
                for r in need:
                    t = r["t"]
                    gold_c = {m: k for k, cv in enumerate(components(t["f"]["eval_ids"], t["f"]["gold"])) for m in cv}
                    pred = {m for m in t["conv"] if t["conv"][m] == r["gold"] and m < t["c"]}
                    true = {m for m in gold_c if gold_c[m] == gold_c[t["p"]] and m < t["c"]}
                    (clean if len(pred & true) / max(1, len(pred | true)) >= 0.8 else dirty).append(r)
                out["memory_errors"] = {"clean_parent_conversation": {"n": len(clean)} | recall_at(clean, gens["learned"]),
                                        "parent_conversation_has_errors": {"n": len(dirty)} | recall_at(dirty, gens["learned"])}
            ranked_out = {}
            for r in need:
                ranked_out[key(r["t"])] = [[int(d), int(f_["_last"])] for d, f_ in sorted(r["cands"], key=lambda x: -x[1]["learned"])[:5]]
            rp = (PRIVATE_DIR if private(name) else OUT) / f"convmem-ranked.{name}.json"
            prev = json.loads(rp.read_text()) if rp.exists() and group != sorted({x["group"] for x in rows})[0] else {}
            rp.write_text(json.dumps(prev | ranked_out))
            if private(name):
                rp.chmod(0o600)
            pool = []
            for r in need:
                top = set()
                for g in UNION:
                    top |= {d for d, _ in sorted(r["cands"], key=lambda x: -gens[g](x[1]))[:5]}
                pool.append((r["gold"] in top, len(top)))
            out["union@5"] = {"recall": sum(h for h, _ in pool), "median_pool": float(np.median([n for _, n in pool])) if pool else 0}
            best = max(out["generators"], key=lambda g: (out["generators"][g]["R@5"], out["generators"][g]["R@1"]))
            out["availability"] = {"in_window": out["conversation_in_window"],
                                   f"retrieved_by_{best}@5": out["generators"][best]["R@5"],
                                   "unavailable_without_oracle": len(need) - out["generators"][best]["R@5"]}
            # reranker discrimination: parent vs plausible negatives (message level)
            pos, neg, top1 = [], [], 0
            for r in rs:
                s = r["msg_scores"]
                if r["t"]["p"] in s and len(s) > 1:
                    ps = s[r["t"]["p"]]
                    ns = [v for x, v in s.items() if x != r["t"]["p"]]
                    pos.append(ps)
                    neg += ns
                    top1 += ps > max(ns)
            if pos:
                auc = float(np.mean([float(a > b) + 0.5 * float(a == b) for a in pos for b in neg]))
                out["reranker_message_discrimination"] = {"targets": len(pos), "negatives": len(neg), "AUC": round(auc, 3),
                                                          "parent_top1": top1, "median_P_parent": round(float(np.median(pos)), 3),
                                                          "median_P_negative": round(float(np.median(neg)), 3),
                                                          "negatives_P_ge_0.5": round(float(np.mean(np.array(neg) >= 0.5)), 3)}
            res[f"{name} {group}"] = out
            print(f"{name} {group}", json.dumps(out), flush=True)
    (RESULTS / "convmem.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    if sys.argv[1] == "prep":
        prep(sys.argv[2:])
    else:
        evaluate()
