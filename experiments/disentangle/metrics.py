"""Disentanglement metrics (Kummerfeld et al. 2019 / DSTC8 conventions), plus split/merge components.

Inputs are plain Python: links as sets of (child, parent) ids (a self-link starts a conversation),
clusterings as dicts {message_id: cluster_label} over the same evaluated message set.
Checked against the official irc-disentanglement scorers in check_official.py.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict

import numpy as np
from scipy.optimize import linear_sum_assignment


def link_prf(gold: set[tuple], pred: set[tuple]) -> dict:
    tp = len(gold & pred)
    p = tp / len(pred) if pred else 0.0
    r = tp / len(gold) if gold else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"link_p": 100 * p, "link_r": 100 * r, "link_f": 100 * f}


def clusters_from_links(ids: list, links: set[tuple]) -> dict:
    """Connected components of the full link graph (context messages can join two evaluated ones), reported for `ids`."""
    parent = {i: i for i in ids}
    for a, b in links:
        parent.setdefault(a, a)
        parent.setdefault(b, b)

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in links:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    return {i: find(i) for i in ids}


def _contingency(gold: dict, pred: dict):
    ids = list(gold)
    g_lab = {c: k for k, c in enumerate(sorted(set(gold.values()), key=str))}
    p_lab = {c: k for k, c in enumerate(sorted(set(pred[i] for i in ids), key=str))}
    m = np.zeros((len(g_lab), len(p_lab)), dtype=np.int64)
    for i in ids:
        m[g_lab[gold[i]], p_lab[pred[i]]] += 1
    return m


def _entropy(counts) -> float:
    n = counts.sum()
    p = counts[counts > 0] / n
    return float(-(p * np.log(p)).sum())


def vi_components(gold: dict, pred: dict) -> dict:
    """VI = H(G|P) + H(P|G). H(G|P) grows with false merges, H(P|G) with fragmentation.
    scaled_vi = 100 * (1 - VI / log n), as in DSTC8 (higher is better)."""
    m = _contingency(gold, pred)
    n = m.sum()
    h_g, h_p, h_gp = _entropy(m.sum(1)), _entropy(m.sum(0)), _entropy(m.ravel())
    merge = h_gp - h_p   # H(G|P)
    split = h_gp - h_g   # H(P|G)
    vi = merge + split
    return {
        "vi": vi,
        "scaled_vi": 100 * (1 - vi / math.log(n)) if n > 1 else 100.0,
        "vi_merge": merge,
        "vi_split": split,
    }


def one_to_one(gold: dict, pred: dict) -> float:
    m = _contingency(gold, pred)
    r, c = linear_sum_assignment(-m)
    return 100 * m[r, c].sum() / m.sum()


def ari(gold: dict, pred: dict) -> float:
    m = _contingency(gold, pred)
    comb = lambda x: x * (x - 1) / 2  # noqa: E731
    s_ij = comb(m).sum()
    s_a, s_b = comb(m.sum(1)).sum(), comb(m.sum(0)).sum()
    expected = s_a * s_b / comb(m.sum())
    denom = (s_a + s_b) / 2 - expected
    return 100 * (s_ij - expected) / denom if denom else 100.0


def exact_match(gold: dict, pred: dict, skip_singletons: bool = True) -> dict:
    """Conversation-level exact match. Kummerfeld et al. exclude single-message conversations."""
    def groups(lab):
        g = defaultdict(set)
        for i, c in lab.items():
            g[c].add(i)
        return [frozenset(v) for v in g.values() if not (skip_singletons and len(v) == 1)]

    g, p = groups(gold), groups({i: pred[i] for i in gold})
    hit = len(set(g) & set(p))
    prec = hit / len(p) if p else 0.0
    rec = hit / len(g) if g else 0.0
    f = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {"em_p": 100 * prec, "em_r": 100 * rec, "em_f": 100 * f}


def interrupted_recovery(gold: dict, pred: dict, order: list) -> dict:
    """Of gold conversations that are interrupted (another gold conversation's message falls between
    their first and last message), the share kept whole: all members in one predicted cluster."""
    pos = {m: k for k, m in enumerate(order) if m in gold}
    members = defaultdict(list)
    for m in pos:
        members[gold[m]].append(m)
    interrupted = kept = 0
    for conv, ms in members.items():
        if len(ms) < 2:
            continue
        lo, hi = min(pos[m] for m in ms), max(pos[m] for m in ms)
        inside = [m for m in pos if lo < pos[m] < hi and gold[m] != conv]
        if not inside:
            continue
        interrupted += 1
        kept += len({pred[m] for m in ms}) == 1
    return {"interrupted_n": interrupted, "interrupted_kept": 100 * kept / interrupted if interrupted else float("nan")}


def singleton_handling(gold: dict, pred: dict) -> dict:
    """Precision/recall of predicting 'this message stands alone' (a singleton cluster)."""
    gs = {m for m, c in Counter(gold.values()).items() if c == 1}
    gold_single = {m for m in gold if gold[m] in gs}
    pc = Counter(pred[m] for m in gold)
    pred_single = {m for m in gold if pc[pred[m]] == 1}
    tp = len(gold_single & pred_single)
    p = tp / len(pred_single) if pred_single else 0.0
    r = tp / len(gold_single) if gold_single else 0.0
    return {"single_p": 100 * p, "single_r": 100 * r, "gold_singletons": len(gold_single)}


def all_metrics(gold_links: set, pred_links: set, ids: list, order: list | None = None) -> dict:
    gold = clusters_from_links(ids, gold_links)
    pred = clusters_from_links(ids, pred_links)
    out = {**link_prf(gold_links, pred_links), **vi_components(gold, pred), "one_to_one": one_to_one(gold, pred),
           "ari": ari(gold, pred), **exact_match(gold, pred), **singleton_handling(gold, pred)}
    if order is not None:
        out.update(interrupted_recovery(gold, pred, order))
    return out


if __name__ == "__main__":
    # Self-check on a synthetic toy example.
    ids = list(range(6))
    gold_links = {(0, 0), (1, 0), (2, 2), (3, 1), (4, 2), (5, 5)}
    assert vi_components(clusters_from_links(ids, gold_links), clusters_from_links(ids, gold_links))["vi"] == 0
    perfect = all_metrics(gold_links, gold_links, ids, order=ids)
    assert perfect["link_f"] == 100 and abs(perfect["one_to_one"] - 100) < 1e-9 and perfect["em_f"] == 100
    merged = all_metrics(gold_links, {(i, 0) for i in ids}, ids, order=ids)
    assert merged["vi_split"] == 0 and merged["vi_merge"] > 0
    split = all_metrics(gold_links, {(i, i) for i in ids}, ids, order=ids)
    assert split["vi_merge"] == 0 and split["vi_split"] > 0
    assert perfect["interrupted_n"] == 2 and perfect["interrupted_kept"] == 100
    print("metrics self-check ok")
