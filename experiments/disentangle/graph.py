"""Conversation graph: typed associations -> conversations -> subtopics, episodes, relations, derived views.

Layers (each derived from the one below, all keyed by message idx):
  messages            the stream
  activity sessions   silence gaps > SESSION_GAP (activity only, not meaning)
  associations        typed edges: responds_to (explicit reply / mention / model), same_author_continuation,
                      uncertain (runner-up candidate close to the chosen one), bridge (second parent: overlap)
  conversations       connected components of chosen links; non-contiguous; bridge messages belong to two
  subtopics           multi-resolution Leiden inside large conversations (reply edges + semantic kNN edges)
  episodes            a conversation, or interleaved conversations in one session joined by related_topic
  relations           continues (same participants resume after a session gap), related_topic (topic only:
                      never membership), recurring topics (clusters of conversations across sessions)
  standalone/ambient  self-linked messages nobody answered: kept as meaningful standalone or marked ambient

  python graph.py ensemble-eval          # tune the ranker+LLM ensemble on IRC dev, score on IRC test
  python graph.py build                  # build Discord representations for every method (private)
"""
from __future__ import annotations

import json
import re
import sys
from collections import defaultdict

import igraph as ig
import leidenalg
import numpy as np

from data import LAB, PRIVATE_DIR, load_dataset
from encode import CACHE
from linkmodel import RESULTS, evaluate, is_system

SESSION_GAP = 1800
UNCERTAIN_MARGIN = 0.15
BRIDGE_P = 0.5
RELATED_COS = 0.35   # floor on centred-centroid cosine; the effective cut is the sample's 95th percentile
RESOLUTIONS = [0.02, 0.08, 0.2]
AMBIENT = re.compile(r"^\W*(ㅋ+|ㅎ+|ㅠ+|ㅜ+|lol+|lmao+|haha+|xd+|ok+|k|ㅇㅇ|ㄹㅇ|ㄷㄷ+|\?+|!+)?\W*$", re.I)


# ---------------- link choice per method ----------------
def scores_for(ds_name, fname):
    base = PRIVATE_DIR if ds_name.startswith("discord") else CACHE / "scores"
    raw = json.loads((base / f"{fname}.scores.json").read_text())
    return {int(c): sorted(((int(j), p) for j, p in v), key=lambda x: -x[1]) for c, v in raw.items()}


def llm_decisions(path):
    if not path.exists():
        return {}
    d = json.loads(path.read_text())["decisions"]
    return {f: {int(i): v for i, v in dec.items()} for f, dec in d.items()}


def ensemble(msgs, i, cands, dec, hi):
    """explicit reply > confident ranker > LLM dialogue (best ranker candidate inside it) > ranker."""
    if msgs[i].get("reply_to") is not None:
        return msgs[i]["reply_to"], 1.0, "explicit"
    best, p = cands[0]
    if p >= hi or i not in dec:
        return best, p, "ranker"
    d = dec[i]
    if d["new"]:
        return i, p, "llm-new"
    dialogue_of = {k: v["dialogue"] for k, v in dec.items()}
    inside = [(j, q) for j, q in cands if j != i and dialogue_of.get(j) == d["dialogue"]]
    if inside:
        return inside[0][0], inside[0][1], "llm+ranker"
    prev = [k for k, v in dec.items() if k < i and v["dialogue"] == d["dialogue"]]
    return (max(prev) if prev else best), p, "llm"


def links_for(method, f, ds_name, dec, hi=0.8):
    """child -> (parent, confidence, source) for evaluated messages."""
    msgs, out = f["messages"], {}
    sc = scores_for(ds_name, f["name"]) if method in ("ranker", "ensemble") else None
    last = {}
    for i in f["eval_ids"]:
        m = msgs[i]
        if method == "silence":
            prev = i - 1
            out[i] = (prev, 1.0, "silence") if i and m["t"] - msgs[prev]["t"] < SESSION_GAP else (i, 1.0, "silence")
        elif method == "explicit":
            latest = {}
            for k in range(max(0, i - 50), i):
                latest[msgs[k]["author"]] = k
            addr = [latest[a] for a in m["mentions"] if a in latest]
            p = m["reply_to"] if m.get("reply_to") is not None else (max(addr) if addr else i)
            out[i] = (p, 1.0, "explicit")
        elif method == "ranker":
            if m.get("reply_to") is not None:
                out[i] = (m["reply_to"], 1.0, "explicit")
            else:
                j, p = sc[i][0]
                out[i] = (j, p, "ranker")
        elif method == "llm":
            d = dec[i]["dialogue"]
            out[i] = (last.get(d, i), 1.0, "llm")
            last[d] = i
        elif method == "ensemble":
            out[i] = ensemble(msgs, i, sc[i], dec, hi)
    return out, sc


def method_name(method, llm_file):
    """'ensemble:Qwen4-35B-A3B+think+ra' from 'llm.Qwen4-35B-A3B.discord.prev40.subs5.think.ra.json'."""
    tag = llm_file[4:].split(".discord")[0]
    return f"{method}:{tag}{'+think' if '.think' in llm_file else ''}{'+ra' if '.ra.' in llm_file else ''}"


# ---------------- IRC evaluation of the ensemble ----------------
def ensemble_eval():
    rows = []
    for test_p in sorted((RESULTS / "llm").glob("*.irc-test.*.json")):
        model_tag, tag = test_p.name.split(".irc-test.")
        # a retrieval-augmented run reuses the dev threshold of the same config without retrieval (no extra dev run)
        dev_p = RESULTS / "llm" / f"{model_tag}.irc-dev.{tag.replace('.ra.', '.')}"
        if not dev_p.exists():
            continue
        dev, test = load_dataset("irc-dev"), load_dataset("irc-test")
        ddev, dtest = llm_decisions(dev_p), llm_decisions(test_p)
        dev = [f for f in dev if f["name"] in ddev]

        def run(data, dec, hi):
            return evaluate(data, {f["name"]: {(c, p) for c, (p, _, _) in links_for("ensemble", f, "irc", dec[f["name"]], hi)[0].items()}
                                   for f in data})
        grid = {hi: run(dev, ddev, hi)["em_f"] for hi in [0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 1.01]}
        hi = max(grid, key=grid.get)
        r = run(test, dtest, hi)
        rows.append({"llm": model_tag, "config": tag.removesuffix(".json"), "hi": hi, "dev_grid": grid, "test": r})
        print(model_tag, tag, "hi", hi, {k: round(v, 1) for k, v in r.items()}, flush=True)
    (RESULTS / "ensemble.json").write_text(json.dumps(rows, indent=1, default=float))


TAKADA_DEV = ["2005-06-27_12", "2005-08-08_01"]   # the 500-message dev subset of their open-model ablation


def takada_subset():
    """Score every LLM dev run on the dev subset Takada & Mori used for open models (their qwen3-32b DLA+SC sub=5: EM F1 46.9)."""
    dev = [f for f in load_dataset("irc-dev") if f["name"] in TAKADA_DEV]
    out = {}
    for p in sorted((RESULTS / "llm").glob("*.irc-dev.*")):
        dec = llm_decisions(p)
        if not all(f["name"] in dec for f in dev):
            continue
        links = {}
        for f in dev:
            last = {}
            for i in sorted(dec[f["name"]]):
                d = dec[f["name"]][i]["dialogue"]
                links.setdefault(f["name"], set()).add((i, last.get(d, i)))
                last[d] = i
        out[p.stem] = evaluate(dev, links) | {"n": sum(len(f["eval_ids"]) for f in dev)}
        print(p.stem, {k: round(v, 1) for k, v in out[p.stem].items() if k in ("scaled_vi", "ari", "one_to_one", "em_f", "n")})
    (RESULTS / "takada_subset.json").write_text(json.dumps(out, indent=1, default=float))


def retrieval_eval():
    """Context quality for a retrieval hit: when Recall/Catch-up hits message m, the unit returned around it should be
    m's gold conversation. Precision/recall/F1 of the unit against that conversation, averaged over messages whose gold
    conversation has 2+ messages. Units: fixed windows (20, stride 10; the window where m is most central), silence
    sessions, and each method's predicted conversations."""
    from metrics import clusters_from_links
    test = load_dataset("irc-test")
    llm_files = sorted((RESULTS / "llm").glob("*.irc-test.*.json"))
    ens = json.loads((RESULTS / "ensemble.json").read_text()) if (RESULTS / "ensemble.json").exists() else []
    units = defaultdict(dict)
    for f in test:
        ids = f["eval_ids"]
        units["gold"][f["name"]] = clusters_from_links(ids, f["gold"])
        units["window 20/10"][f["name"]] = None
        units["silence session"][f["name"]] = clusters_from_links(ids, {(c, p) for c, (p, _, _) in links_for("silence", f, "irc", {})[0].items()})
        sp = CACHE / "scores" / f"{f['name']}.scores.json"
        if sp.exists():
            units["ranker"][f["name"]] = clusters_from_links(ids, {(c, p) for c, (p, _, _) in links_for("ranker", f, "irc", {})[0].items()})
        for lp in llm_files:
            dec = llm_decisions(lp).get(f["name"], {})
            model_tag, cfg = lp.name.removesuffix(".json").split(".irc-test.")
            tag = f"{model_tag} {cfg}"
            units[f"llm {tag}"][f["name"]] = clusters_from_links(ids, {(c, p) for c, (p, _, _) in links_for("llm", f, "irc", dec)[0].items()})
            for e in ens:
                if e["llm"] == model_tag and e["config"] == cfg and sp.exists():
                    units[f"ensemble {tag}"][f["name"]] = clusters_from_links(
                        ids, {(c, p) for c, (p, _, _) in links_for("ensemble", f, "irc", dec, e["hi"])[0].items()})
    out = {}
    for name, by in units.items():
        P, R = [], []
        for f in test:
            if f["name"] not in by:
                break
            gold = units["gold"][f["name"]]
            ids = f["eval_ids"]
            g_members = defaultdict(set)
            for m, c in gold.items():
                g_members[c].add(m)
            if by[f["name"]] is None:
                wins = [set(ids[k:k + 20]) for k in range(0, len(ids), 10)]
                unit_of = {m: max((w for w in wins if m in w), key=lambda w: -abs(sorted(w).index(m) - len(w) / 2)) for m in ids}
            else:
                p_members = defaultdict(set)
                for m, c in by[f["name"]].items():
                    p_members[c].add(m)
                unit_of = {m: p_members[by[f["name"]][m]] for m in ids}
            for m in ids:
                g = g_members[gold[m]]
                if len(g) < 2:
                    continue
                u = unit_of[m]
                P.append(len(u & g) / len(u))
                R.append(len(u & g) / len(g))
        else:
            p, r = float(np.mean(P)), float(np.mean(R))
            out[name] = {"context_precision": 100 * p, "context_recall": 100 * r, "context_f1": 100 * 2 * p * r / (p + r), "n": len(P)}
            print(name, {k: round(v, 1) for k, v in out[name].items()}, flush=True)
    (RESULTS / "retrieval.json").write_text(json.dumps(out, indent=1))


# ---------------- representation ----------------
def components(nodes, edges):
    parent = {n: n for n in nodes}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b in edges:
        if a in parent and b in parent:
            parent[find(a)] = find(b)
    groups = defaultdict(list)
    for n in nodes:
        groups[find(n)].append(n)
    return sorted((sorted(g) for g in groups.values()), key=lambda g: g[0])


def is_ambient(m):
    t = (m["text"] or "").strip()
    return (not t and m.get("media")) or len(t) <= 2 or bool(AMBIENT.match(t))


def subtopics(conv, links, emb):
    """Multi-resolution Leiden on reply edges plus within-conversation semantic kNN edges."""
    if len(conv) < 12:
        return []
    pos = {m: k for k, m in enumerate(conv)}
    edges, weights = [], []
    for c in conv:
        p = links[c][0]
        if p != c and p in pos:
            edges.append((pos[c], pos[p])); weights.append(1.0)
    e = emb[conv].astype(np.float32)
    sims = e @ e.T
    np.fill_diagonal(sims, -1)
    for a in range(len(conv)):
        for b in np.argsort(-sims[a])[:3]:
            if sims[a, b] > 0.5:
                edges.append((a, int(b))); weights.append(float(sims[a, b]) * 0.5)
    g = ig.Graph(n=len(conv), edges=edges)
    g.es["weight"] = weights
    levels = []
    for res in RESOLUTIONS:
        part = leidenalg.find_partition(g, leidenalg.CPMVertexPartition, weights="weight", resolution_parameter=res, seed=0)
        groups = [sorted(conv[v] for v in comm) for comm in part if len(comm) >= 3]
        levels.append({"resolution": res, "groups": sorted(groups, key=lambda x: x[0])})
    return levels


def build(f, method, links, sc, emb):
    msgs = f["messages"]
    ids = f["eval_ids"]
    sessions = components(ids, [(i, i - 1) for i in ids if i - 1 in set(ids) and msgs[i]["t"] - msgs[i - 1]["t"] < SESSION_GAP])
    assoc = []
    bridges = []
    for c, (p, conf, src) in links.items():
        if p != c:
            kind = "same_author_continuation" if msgs[p]["author"] == msgs[c]["author"] else "responds_to"
            assoc.append({"child": c, "parent": p, "type": kind, "confidence": round(conf, 3), "source": src})
        if sc and c in sc:
            alts = [(j, q) for j, q in sc[c] if j != p]
            if alts and alts[0][1] >= 0.3 and conf - alts[0][1] < UNCERTAIN_MARGIN and src != "explicit":
                assoc.append({"child": c, "parent": alts[0][0], "type": "uncertain", "confidence": round(alts[0][1], 3),
                              "chosen_confidence": round(conf, 3), "source": "runner-up"})
            if alts and alts[0][1] >= BRIDGE_P and alts[0][0] != c:
                bridges.append((c, alts[0][0]))
    convs = components(ids, [(c, p) for c, (p, _, _) in links.items()])
    conv_of = {m: k for k, cv in enumerate(convs) for m in cv}
    # overlap: a bridge message also belongs to the other conversation it plausibly answers
    also = defaultdict(set)
    for c, j in bridges:
        if j in conv_of and conv_of[j] != conv_of[c]:
            also[conv_of[j]].add(c)
    answered = {p for c, (p, _, _) in links.items() if p != c}
    out_convs, standalone, ambient = [], [], []
    for k, cv in enumerate(convs):
        if len(cv) == 1 and cv[0] not in answered and not also[k]:
            (ambient if is_ambient(msgs[cv[0]]) else standalone).append(cv[0])
            continue
        span_ids = [i for i in ids if cv[0] <= i <= cv[-1]]
        interleaved = sum(1 for i in span_ids if conv_of[i] != k)
        sess = sorted({next(s for s, ss in enumerate(sessions) if m in ss) for m in cv})
        out_convs.append({
            "id": f"c{k}", "members": cv, "bridge_members": sorted(also[k]), "size": len(cv),
            "participants": sorted({msgs[m]["name"] for m in cv}), "start": msgs[cv[0]].get("ts", msgs[cv[0]]["t"]),
            "end": msgs[cv[-1]].get("ts", msgs[cv[-1]]["t"]), "sessions": sess,
            "contiguous": interleaved == 0, "interleaved_messages_in_span": interleaved,
            "interrupted_and_resumed": len(sess) > 1,
            "subtopics": subtopics(cv, links, emb),
        })
    # relations between conversations: mean-centred centroids (removes the shared chat-style component), a per-sample
    # top-5% cut and at most two relations per conversation. Topic relations never change membership.
    big = [c for c in out_convs if c["size"] >= 3]
    rel = []
    if len(big) >= 3:
        mu = emb[ids].astype(np.float32).mean(0)
        V = np.stack([emb[c["members"]].astype(np.float32).mean(0) - mu for c in big])
        V /= np.linalg.norm(V, axis=1, keepdims=True) + 1e-9
        S = V @ V.T
        cut = max(RELATED_COS, float(np.percentile(S[np.triu_indices(len(big), 1)], 95)))
        per = defaultdict(int)
        for x, y in sorted(((x, y) for x in range(len(big)) for y in range(x + 1, len(big))), key=lambda p: -S[p]):
            if S[x, y] < cut or per[x] >= 2 or per[y] >= 2:
                continue
            a, b = sorted((big[x], big[y]), key=lambda c: c["members"][0])
            shared = set(a["participants"]) & set(b["participants"])
            gap = msgs[b["members"][0]]["t"] - msgs[a["members"][-1]]["t"]
            kind = "continues" if shared and gap > SESSION_GAP else "related_topic"
            rel.append({"type": kind, "from" if kind == "continues" else "a": a["id"], "to" if kind == "continues" else "b": b["id"],
                        "cos": round(float(S[x, y]), 3), "shared": len(shared)})
            per[x] += 1
            per[y] += 1
    # episodes: conversations in the same session joined by related_topic edges
    epi_edges = [(r["a"], r["b"]) for r in rel if r["type"] == "related_topic"
                 and set(next(c for c in out_convs if c["id"] == r["a"])["sessions"]) & set(next(c for c in out_convs if c["id"] == r["b"])["sessions"])]
    episodes = [g for g in components([c["id"] for c in out_convs], epi_edges)]
    sig = sorted(out_convs, key=lambda c: -c["size"] * len(c["participants"]))[:5]
    return {"method": method, "sample": f["name"], "n_messages": len(ids), "sessions": sessions, "associations": assoc,
            "conversations": out_convs, "standalone": standalone, "ambient": ambient, "relations": rel,
            "episodes": episodes, "significant": [c["id"] for c in sig]}


def build_all():
    em = np.load(CACHE / "emb" / "Qwen__Qwen3-Embedding-4B" / "discord.npz")
    ens = json.loads((RESULTS / "ensemble.json").read_text()) if (RESULTS / "ensemble.json").exists() else []
    llm_paths = sorted(PRIVATE_DIR.glob("llm.*.discord.*.json"))
    out = {}
    for f in load_dataset("discord"):
        reps = {}
        for method in ["silence", "explicit", "ranker", "llm", "ensemble"]:
            for lp in (llm_paths if method in ("llm", "ensemble") else [None]):
                dec = llm_decisions(lp).get(f["name"], {}) if lp else {}
                if method in ("llm", "ensemble") and not dec:
                    continue
                if method in ("ranker", "ensemble") and not (PRIVATE_DIR / f"{f['name']}.scores.json").exists():
                    continue
                name = method if lp is None else method_name(method, lp.name)
                tag = lp.name[4:].split(".discord.")[0] if lp else None
                cfg = lp.name.split(".discord.")[1].removesuffix(".json") if lp else None
                hi = next((e["hi"] for e in ens if e["llm"] == tag and e["config"] == cfg), 0.8)
                links, sc = links_for(method, f, "discord", dec, hi)
                reps[name] = build(f, name, links, sc, em[f["name"]])
        out[f["name"]] = reps
        print(f["name"], {k: (len(v["conversations"]), len(v["standalone"]), len(v["ambient"])) for k, v in reps.items()}, flush=True)
    p = PRIVATE_DIR / "representations.json"
    p.write_text(json.dumps(out, ensure_ascii=False, default=str))
    p.chmod(0o600)


if __name__ == "__main__":
    {"ensemble-eval": ensemble_eval, "build": build_all, "takada-subset": takada_subset, "retrieval-eval": retrieval_eval}[sys.argv[1]]()
