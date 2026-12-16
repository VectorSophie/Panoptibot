"""Evaluation beyond the benchmark tables. Prints metrics and counts only; writes results/analysis-<cmd>.json.

  python analysis.py irc-split     IRC test gold: same-conversation recall for addressed vs implicit gold links, by
                                   distance, with a false-merge control (a nearby message from another gold conversation)
  python analysis.py masked        Discord with reply metadata hidden: is each hidden reply put with its parent?
                                   Nearby non-replied messages are the control. Enforced constraints are not evidence,
                                   so the unmasked numbers are reported separately as graph constraints only.
  python analysis.py sessions      Discord cross-session structure per method (production representations)
  python analysis.py size          conversation size vs purity/context on IRC, label-free merge diagnostics validated
                                   on IRC (real large conversations, synthetic merges, predicted clusters), then
                                   applied to the large Discord conversations
  python analysis.py split         hierarchical splitting of impure IRC clusters and synthetic merges
"""
from __future__ import annotations

import json
import random
import sys
from collections import Counter, defaultdict

import numpy as np
from scipy.stats import spearmanr

from data import PRIVATE_DIR, load_dataset
from graph import RESOLUTIONS, components, links_for, llm_decisions, scores_for, subtopics
from linkmodel import RESULTS, load_emb
from metrics import ari

EMB = "Qwen__Qwen3-Embedding-4B"
LONG_GAP = 6 * 3600
WEAK = 0.1          # a link the ranker gives P < WEAK is "weak": the LLM alone holds it
RNG_SEED = 0


def ens_hi(cfg):
    ens = json.loads((RESULTS / "ensemble.json").read_text()) if (RESULTS / "ensemble.json").exists() else []
    return next((e["hi"] for e in ens if e["llm"] == "Qwen4-35B-A3B" and e["config"] == cfg),
                next((e["hi"] for e in ens if e["llm"] == "Qwen4-35B-A3B" and e["config"] == cfg.replace(".ra", "")), 0.95))


def methods(ds):
    """name -> (method, decisions-by-file or None, hi) for the Qwen4-thinking runs available on this dataset."""
    out = {"ranker": ("ranker", None, None)}
    for ra in ("", ".ra"):
        cfg = f"prev40.subs5.think{ra}"
        p = (PRIVATE_DIR / f"llm.Qwen4-35B-A3B.{ds}.{cfg}.json" if ds.startswith("discord")
             else RESULTS / "llm" / f"Qwen4-35B-A3B.{ds}.{cfg}.json")
        if p.exists():
            dec, tag = llm_decisions(p), "RA-" if ra else ""
            out[f"{tag}Qwen4"] = ("llm", dec, None)
            out[f"{tag}ensemble"] = ("ensemble", dec, ens_hi(cfg))
    return out


def conv_labels(f, ds, spec):
    method, dec, hi = spec
    d = dec.get(f["name"], {}) if dec is not None else {}
    if method != "ranker" and not d:
        return None, None
    links, sc = links_for(method, f, "discord" if ds.startswith("discord") else "irc", d, hi or 0.8)
    comps = components(f["eval_ids"], [(c, p) for c, (p, _, _) in links.items()])
    return {m: k for k, cv in enumerate(comps) for m in cv}, links


def rate(xs):
    return round(100 * float(np.mean(xs)), 1) if xs else None


def pair_table(name, rows):
    """rows: (bin, kept, control_kept_list)."""
    out = {}
    for b in sorted({r[0] for r in rows}):
        sel = [r for r in rows if r[0] == b]
        k, c = rate([r[1] for r in sel]), rate([x for r in sel for x in r[2]])
        out[b] = {"n": len(sel), "kept": k, "control": c, "lift": None if k is None or c is None else round(k - c, 1)}
    print(f"  {name:12s} " + "  ".join(f"{b}: n={v['n']} kept {v['kept']} ctrl {v['control']} lift {v['lift']}" for b, v in out.items()), flush=True)
    return out


# ---------------- IRC: addressed vs implicit gold links ----------------
def irc_split():
    data, rng, res = load_dataset("irc-test"), random.Random(RNG_SEED), {}
    for name, spec in methods("irc-test").items():
        rows = []
        for f in data:
            conv, _ = conv_labels(f, "irc-test", spec)
            if conv is None:
                continue
            msgs, ids = f["messages"], set(f["eval_ids"])
            gconv = {m: k for k, cv in enumerate(components(f["eval_ids"], f["gold"])) for m in cv}
            for c, p in sorted(f["gold"]):
                if c == p or p not in ids or c not in ids:
                    continue
                kind = "addressed" if msgs[p]["author"] in msgs[c]["mentions"] else "implicit"
                dist = "<=40" if c - p <= 40 else ">40"
                near = [q for q in range(p - 10, p + 11) if q in ids and q < c and q != p and gconv[q] != gconv[c]]
                ctrl = [conv[c] == conv[q] for q in rng.sample(near, min(3, len(near)))]
                rows.append((f"{kind} {dist}", conv[c] == conv[p], ctrl))
        res[name] = pair_table(name, rows)
    (RESULTS / "analysis-irc-split.json").write_text(json.dumps(res, indent=1))


# ---------------- Discord: hidden explicit replies ----------------
def masked():
    data, res = load_dataset("discord-masked"), {}
    for name, spec in methods("discord-masked").items():
        rng, rows, parent_hits = random.Random(RNG_SEED), [], []
        for f in data:
            conv, links = conv_labels(f, "discord-masked", spec)
            if conv is None:
                continue
            msgs, ids = f["messages"], set(f["eval_ids"])
            replied = {(m["idx"], m["gold_reply"]) for m in msgs if "gold_reply" in m}
            touch = defaultdict(set)
            for c, p in replied:
                touch[c].add(p)
                touch[p].add(c)
            for c, p in sorted(replied):
                if c not in ids or p not in ids or c == p:
                    continue
                gap = any(msgs[k + 1]["t"] - msgs[k]["t"] > LONG_GAP for k in range(p, c))
                # sample1-3 are ordinary traffic; sample4-7 were selected for long-range replies (a challenge set)
                group = "natural" if f["name"].startswith(("sample1", "sample2", "sample3")) else "challenge"
                b = f"{group} " + (">6h gap" if gap else ("<=40" if c - p <= 40 else ">40"))
                near = [q for q in range(p - 10, p + 11) if q in ids and q < c and q != p and q not in touch[c] | touch[p]
                        and msgs[q]["author"] not in (msgs[c]["author"], msgs[p]["author"])]
                ctrl = [conv[c] == conv[q] for q in rng.sample(near, min(3, len(near)))]
                rows.append((b, conv[c] == conv[p], ctrl))
                if spec[0] in ("ranker", "ensemble"):
                    parent_hits.append(links[c][0] == p)
        res[name] = pair_table(name, rows)
        if parent_hits:
            res[name]["exact_parent"] = rate(parent_hits)
            print(f"  {'':12s} exact parent {rate(parent_hits)}% of {len(parent_hits)}")
    (RESULTS / "analysis-masked.json").write_text(json.dumps(res, indent=1))


# ---------------- Discord: cross-session structure ----------------
def sessions():
    R = json.loads((PRIVATE_DIR / "representations.json").read_text())
    res = {}
    for f in load_dataset("discord"):
        msgs, reps = f["messages"], R.get(f["name"], {})
        if not reps:
            continue
        n_sess = len(next(iter(reps.values()))["sessions"])
        print(f"{f['name']}: {len(f['eval_ids'])} msgs, {n_sess} sessions")
        for name, rep in reps.items():
            convs = rep["conversations"]
            row = {"conversations": len(convs), "multi_session": sum(len(c["sessions"]) > 1 for c in convs),
                   "resumed_over_6h": sum(any(msgs[b]["t"] - msgs[a]["t"] > LONG_GAP for a, b in zip(c["members"], c["members"][1:])) for c in convs),
                   "relations": dict(Counter(r["type"] for r in rep["relations"])), "largest": sorted((c["size"] for c in convs), reverse=True)[:3]}
            res.setdefault(f["name"], {})[name] = row
            print(f"  {name:36s} {row}")
    (RESULTS / "analysis-sessions.json").write_text(json.dumps(res, indent=1))


# ---------------- size, coherence and merges ----------------
def diag(conv, links, emb, sc):
    """Label-free coherence diagnostics for one conversation (list of idx)."""
    e = emb[conv].astype(np.float32)
    k = max(2, len(conv) // 5)
    a, b = e[:k].mean(0), e[-k:].mean(0)
    drift = float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))
    local = float(np.mean(np.sum(e[1:] * e[:-1], 1)))
    pos = set(conv)
    strong = []
    for c in conv:
        p = links[c][0]
        if p != c and p in pos:
            prob = dict(sc.get(c, [])).get(p, 0.0) if sc else 1.0
            if prob >= WEAK:
                strong.append((c, p))
    parts = [g for g in components(conv, strong) if len(g) >= 10]
    st = subtopics(conv, links, emb)
    groups = [g for g in (st[1]["groups"] if len(st) > 1 else []) if len(g) >= 5]
    sep = None
    if len(groups) >= 2:
        cents = [emb[g].astype(np.float32).mean(0) for g in groups]
        cents = [c / np.linalg.norm(c) for c in cents]
        intra = np.mean([np.mean(emb[g].astype(np.float32) @ c) for g, c in zip(groups, cents)])
        inter = np.mean([cents[i] @ cents[j] for i in range(len(cents)) for j in range(i + 1, len(cents))])
        sep = float(intra - inter)
    return {"size": len(conv), "drift_cos": round(drift, 3), "local_cos": round(local, 3), "weak_cut_parts": len(parts),
            "subtopics": len(groups), "subtopic_separation": None if sep is None else round(sep, 3)}


def purity(conv, gconv):
    return Counter(gconv[m] for m in conv).most_common(1)[0][1] / len(conv)


def size_analysis():
    data, emb, res = load_dataset("irc-test"), load_emb(EMB, "irc-test"), {"irc": {}, "discord": {}}
    # 1. size vs purity and context quality on IRC predictions
    bins = [(1, 2), (3, 9), (10, 29), (30, 99), (100, 10**6)]
    validation = []
    for name, spec in methods("irc-test").items():
        per_bin = defaultdict(lambda: {"clusters": 0, "msgs": 0, "pur": [], "ctxP": [], "ctxR": []})
        for f in data:
            conv, links = conv_labels(f, "irc-test", spec)
            if conv is None:
                continue
            gcomps = components(f["eval_ids"], f["gold"])
            gconv = {m: k for k, cv in enumerate(gcomps) for m in cv}
            pc = defaultdict(list)
            for m, k in conv.items():
                pc[k].append(m)
            sc = scores_for("irc", f["name"])
            for cv in pc.values():
                b = next(f"{lo}-{hi}" if hi < 10**6 else f"{lo}+" for lo, hi in bins if lo <= len(cv) <= hi)
                pb = per_bin[b]
                pb["clusters"] += 1
                pb["msgs"] += len(cv)
                pb["pur"].append(purity(cv, gconv))
                for m in cv:
                    g = set(gcomps[gconv[m]])
                    if len(g) >= 2:
                        pb["ctxP"].append(len(set(cv) & g) / len(cv))
                        pb["ctxR"].append(len(set(cv) & g) / len(g))
                if len(cv) >= 20 and spec[0] != "ranker":
                    validation.append(diag(cv, links, emb[f["name"]], sc) | {"purity": purity(cv, gconv), "method": name})
        res["irc"][name] = {b: {"clusters": v["clusters"], "messages": v["msgs"], "purity": rate(v["pur"]),
                                "context_precision": rate(v["ctxP"]), "context_recall": rate(v["ctxR"])} for b, v in sorted(per_bin.items())}
        print(name, json.dumps(res["irc"][name]), flush=True)
    # 2. references: real large gold conversations and synthetic merges of two interleaving gold conversations
    real, merged = [], []
    for f in data:
        gl = {c: (p, 1.0, "gold") for c, p in f["gold"]}
        gl.update({i: (i, 1.0, "gold") for i in f["eval_ids"] if i not in gl})
        big = [cv for cv in components(f["eval_ids"], f["gold"]) if len(cv) >= 20]
        sc = scores_for("irc", f["name"])
        real += [diag(cv, gl, emb[f["name"]], sc) for cv in big]
        for x in range(len(big)):
            for y in range(x + 1, len(big)):
                A, B = big[x], big[y]
                if not (A[0] < B[-1] and B[0] < A[-1]):
                    continue  # merge only conversations that overlap in time, the realistic mistake
                first, second = (A, B) if A[0] < B[0] else (B, A)
                bl = dict(gl)
                bl[second[0]] = (max(m for m in first if m < second[0]), 0.0, "bridge")
                merged.append(diag(sorted(A + B), bl, emb[f["name"]], sc))
    summ = lambda rows, k: None if not rows else round(float(np.median([r[k] for r in rows if r[k] is not None] or [np.nan])), 3)  # noqa: E731
    keys = ["size", "drift_cos", "local_cos", "weak_cut_parts", "subtopics", "subtopic_separation"]
    res["irc"]["reference"] = {"real_gold_ge20": {"n": len(real)} | {k: summ(real, k) for k in keys},
                               "synthetic_merges": {"n": len(merged)} | {k: summ(merged, k) for k in keys}}
    print("reference (medians)", json.dumps(res["irc"]["reference"]), flush=True)
    # 3. which diagnostics track purity on IRC predicted clusters (size >= 20)
    corr = {}
    for k in ["size", "drift_cos", "local_cos", "weak_cut_parts", "subtopics"]:
        xs = [(r[k], r["purity"]) for r in validation if r[k] is not None]
        if len(xs) >= 8:
            rho, pv = spearmanr([a for a, _ in xs], [b for _, b in xs])
            corr[k] = {"rho": round(float(rho), 3), "p": round(float(pv), 4), "n": len(xs)}
    rule = [r for r in validation if r["weak_cut_parts"] >= 2]
    res["irc"]["diagnostic_vs_purity"] = corr
    res["irc"]["merge_rule"] = {"rule": "weak_cut_parts >= 2", "flagged": len(rule), "of": len(validation),
                                "purity_flagged": rate([r["purity"] for r in rule]),
                                "purity_unflagged": rate([r["purity"] for r in validation if r["weak_cut_parts"] < 2])}
    print("spearman vs purity", json.dumps(corr), "| merge rule", json.dumps(res["irc"]["merge_rule"]), flush=True)
    # 4. Discord: the large conversations of each available method
    R = json.loads((PRIVATE_DIR / "representations.json").read_text())
    demb = load_emb(EMB, "discord")
    for f in load_dataset("discord"):
        for name, rep in R.get(f["name"], {}).items():
            if not name.startswith(("ranker", "ensemble:Qwen4-35B-A3B+think")):
                continue
            links = {a["child"]: (a["parent"], a["confidence"], a["source"]) for a in rep["associations"] if a["type"] != "uncertain"}
            links.update({i: (i, 1.0, "self") for i in f["eval_ids"] if i not in links})
            sc = scores_for("discord", f["name"])
            for c in rep["conversations"]:
                if c["size"] >= 50:
                    d = diag(c["members"], links, demb[f["name"]], sc)
                    d["class"] = ("suspected merge" if d["weak_cut_parts"] >= 2 else
                                  "related subtopics" if d["subtopics"] >= 2 else "sustained")
                    res["discord"].setdefault(name, []).append(d | {"sample": f["name"], "id": c["id"]})
    for name, rows in res["discord"].items():
        print(name, "large conversations:", len(rows), dict(Counter(r["class"] for r in rows)),
              "median local_cos", summ(rows, "local_cos"), "median drift", summ(rows, "drift_cos"), flush=True)
    (RESULTS / "analysis-size.json").write_text(json.dumps(res, indent=1, default=float))


# ---------------- hierarchical splitting ----------------
def split():
    data, emb = load_dataset("irc-test"), load_emb(EMB, "irc-test")
    cases = []   # (kind, conv, links, gold labels, sc)
    for f in data:
        gcomps = components(f["eval_ids"], f["gold"])
        gconv = {m: k for k, cv in enumerate(gcomps) for m in cv}
        sc = scores_for("irc", f["name"])
        for name, spec in methods("irc-test").items():
            if spec[0] == "ranker":
                continue
            conv, links = conv_labels(f, "irc-test", spec)
            if conv is None:
                continue
            pc = defaultdict(list)
            for m, k in conv.items():
                pc[k].append(m)
            for cv in pc.values():
                if len(cv) >= 12 and purity(sorted(cv), gconv) < 0.8:
                    cases.append((f"impure {name}", sorted(cv), links, gconv, sc))
        gl = {c: (p, 1.0, "gold") for c, p in f["gold"]}
        gl.update({i: (i, 1.0, "gold") for i in f["eval_ids"] if i not in gl})
        big = [cv for cv in gcomps if len(cv) >= 10]
        for x in range(len(big)):
            for y in range(x + 1, len(big)):
                A, B = big[x], big[y]
                if A[0] < B[-1] and B[0] < A[-1]:
                    first, second = (A, B) if A[0] < B[0] else (B, A)
                    bl = dict(gl)
                    bl[second[0]] = (max(m for m in first if m < second[0]), 0.0, "bridge")
                    cases.append(("synthetic merge", sorted(A + B), bl, gconv, sc))
    res = defaultdict(lambda: defaultdict(list))
    for kind, cv, links, gconv, sc in cases:
        truth = {m: gconv[m] for m in cv}
        e = emb_for(data, cv, gconv, emb)
        st = subtopics(cv, links, e)
        for lvl, res_param in zip(st, RESOLUTIONS):
            lab = {m: k for k, g in enumerate(lvl["groups"]) for m in g}
            lab.update({m: f"s{m}" for m in cv if m not in lab})
            res[kind][f"leiden {res_param}"].append((ari(truth, lab), wpurity(lab, truth), len(set(lab.values()))))
        strong = [(c, links[c][0]) for c in cv if links[c][0] != c and links[c][0] in set(cv)
                  and dict(sc.get(c, [])).get(links[c][0], 0.0) >= WEAK]
        lab = {m: k for k, g in enumerate(components(cv, strong)) for m in g}
        res[kind]["weak-link cut"].append((ari(truth, lab), wpurity(lab, truth), len(set(lab.values()))))
        res[kind]["no split"].append((0.0, wpurity({m: 0 for m in cv}, truth), 1))
    out = {}
    for kind, by in res.items():
        out[kind] = {m: {"n": len(v), "ARI": round(float(np.mean([x[0] for x in v])), 1), "purity": round(100 * float(np.mean([x[1] for x in v])), 1),
                         "parts": round(float(np.median([x[2] for x in v])), 1)} for m, v in by.items()}
        print(kind, json.dumps(out[kind]), flush=True)
    (RESULTS / "analysis-split.json").write_text(json.dumps(out, indent=1))


_FILE_OF = {}


def emb_for(data, cv, gconv, emb):
    """Embedding array of the file a case comes from (cases never span files)."""
    key = id(gconv)
    if key not in _FILE_OF:
        _FILE_OF[key] = next(f["name"] for f in data if set(f["eval_ids"]) >= set(gconv))
    return emb[_FILE_OF[key]]


def wpurity(lab, truth):
    groups = defaultdict(list)
    for m, k in lab.items():
        groups[k].append(truth[m])
    return sum(Counter(g).most_common(1)[0][1] for g in groups.values()) / len(lab)


if __name__ == "__main__":
    {"irc-split": irc_split, "masked": masked, "sessions": sessions, "size": size_analysis, "split": split}[sys.argv[1]]()
