"""Coherence judge for large conversations: is it one sustained conversation, related subtopics, or a false merge?

A local LLM (Qwen4, thinking) compares two 8-message excerpts and says whether they belong to one conversation.
It is used on Discord only after it is validated against IRC gold (spec 2a rule: an LLM judge counts only where it
agrees with gold). Validation pairs: early vs late excerpts of one gold conversation (same) and excerpts of two gold
conversations that overlap in time (different). Discord: the boundaries between consecutive Leiden subtopics (or
time thirds) of each conversation of 50+ messages. Discord verdicts and reasons are private; counts are printed.

A second, independent judge (GLM-5.3, not the model that recovered the conversations) runs the same protocol.

  python judge.py validate [--model M --endpoint URL --no-think]         -> results/judge-irc.<M>.json
  python judge.py discord  [--method METHOD --model M ...]               -> private/judge.discord.<M>.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random

from openai import AsyncOpenAI

from data import PRIVATE_DIR, load_dataset
from graph import components
from linkmodel import RESULTS
from llm_dla import ENDPOINT, complete, utt

MODEL, THINK = "Qwen4-35B-A3B", True
SEG = 8
N_PER_CLASS = 120
PROMPT = """You are given two excerpts from the same multi-user group chat. Excerpt B comes later than excerpt A; other unrelated messages may have been posted in between and are not shown.

Decide whether the two excerpts belong to ONE conversation (the same exchange continuing, even if it drifted to a new subtopic or paused) or to TWO SEPARATE conversations that merely happened in the same channel. Sharing a general theme or some of the same people is not enough for one conversation; there must be a continuing exchange.

# Excerpt A
{a}

# Excerpt B
{b}

Return JSON: {{"same_conversation": true/false, "relation": "continuation" | "subtopic_shift" | "separate", "reason": "one short sentence"}}"""
SCHEMA = {"type": "object", "properties": {"same_conversation": {"type": "boolean"},
                                           "relation": {"type": "string", "enum": ["continuation", "subtopic_shift", "separate"]},
                                           "reason": {"type": "string"}}, "required": ["same_conversation", "relation", "reason"]}


async def ask(client, msgs, a, b):
    fmt = lambda seg: json.dumps([utt(msgs[k], msgs) for k in seg], ensure_ascii=False, indent=1)  # noqa: E731
    for _ in range(3):
        r = await complete(client, model=MODEL, temperature=0, max_tokens=4096 if THINK else 400,
                           messages=[{"role": "user", "content": PROMPT.format(a=fmt(a), b=fmt(b))}],
                           response_format={"type": "json_schema", "json_schema": {"name": "verdict", "schema": SCHEMA}},
                           extra_body={"chat_template_kwargs": {"enable_thinking": THINK}})
        try:
            return json.loads(r.choices[0].message.content)
        except Exception:  # noqa: BLE001
            continue
    return {"same_conversation": None, "relation": "error", "reason": ""}


def irc_pairs():
    rng, same, diff = random.Random(0), [], []
    for f in load_dataset("irc-test"):
        big = [cv for cv in components(f["eval_ids"], f["gold"]) if len(cv) >= 2 * SEG + 4]
        # B is always a mid-conversation excerpt, so "a conversation starts here" is no cue for either class
        for cv in big:
            mid = len(cv) // 2
            same.append((f, cv[max(0, mid - SEG - 4):mid - 4], cv[mid:mid + SEG]))
        for x in big:
            for y in big:
                b = y[len(y) // 2:len(y) // 2 + SEG]
                if x is not y and x[0] < b[0] < x[-1]:   # x is still going when B is posted: interleaved
                    a = [m for m in x if m < b[0]][-SEG:]
                    if len(a) == SEG:
                        diff.append((f, a, b))
    rng.shuffle(same)
    rng.shuffle(diff)
    return same[:N_PER_CLASS], diff[:N_PER_CLASS]


async def validate(endpoint):
    client = AsyncOpenAI(base_url=endpoint, api_key="local", timeout=1800)
    same, diff = irc_pairs()
    jobs = [(True, p) for p in same] + [(False, p) for p in diff]
    out = await asyncio.gather(*(ask(client, f["messages"], a, b) for _, (f, a, b) in jobs))
    rows = [(truth, v["same_conversation"], v["relation"]) for (truth, _), v in zip(jobs, out)]
    ok = [r for r in rows if r[1] is not None]
    acc = sum(t == p for t, p, _ in ok) / len(ok)
    sep_flags = [t for t, p, _ in ok if p is False]
    res = {"n_same": len(same), "n_different": len(diff), "errors": len(rows) - len(ok), "accuracy": round(100 * acc, 1),
           "recall_same": round(100 * sum(p for t, p, _ in ok if t) / max(1, sum(t for t, _, _ in ok)), 1),
           "recall_separate": round(100 * sum(not p for t, p, _ in ok if not t) / max(1, sum(not t for t, _, _ in ok)), 1),
           "precision_separate": round(100 * sum(not t for t in sep_flags) / max(1, len(sep_flags)), 1),
           "relations": {k: sum(1 for _, _, r in ok if r == k) for k in ("continuation", "subtopic_shift", "separate")}}
    print(json.dumps(res), flush=True)
    (RESULTS / f"judge-irc.{MODEL}.json").write_text(json.dumps(res | {"model": MODEL, "thinking": THINK}, indent=1))


async def discord(method, endpoint):
    client = AsyncOpenAI(base_url=endpoint, api_key="local", timeout=1800)
    R = json.loads((PRIVATE_DIR / "representations.json").read_text())
    jobs = []
    for f in load_dataset("discord"):
        rep = R.get(f["name"], {}).get(method)
        for c in (rep or {}).get("conversations", []):
            if c["size"] < 50:
                continue
            groups = [g for g in (c["subtopics"][0]["groups"] if c["subtopics"] else []) if len(g) >= SEG]
            if len(groups) < 2:   # no coarse subtopics: compare time thirds instead
                k = len(c["members"]) // 3
                groups = [c["members"][:k], c["members"][k:2 * k], c["members"][2 * k:]]
            groups.sort(key=lambda g: g[0])
            for g1, g2 in zip(groups, groups[1:]):
                a = [m for m in g1 if m < g2[0]][-SEG:] or g1[:SEG]
                jobs.append((f, c, a, g2[:SEG]))
    out = await asyncio.gather(*(ask(client, f["messages"], a, b) for f, _, a, b in jobs))
    per = {}
    for (f, c, a, b), v in zip(jobs, out):
        per.setdefault((f["name"], c["id"]), {"size": c["size"], "boundaries": []})["boundaries"].append(
            {"a": a, "b": b} | v)
    summary = {}
    for (s, cid), d in per.items():
        rel = [x["relation"] for x in d["boundaries"]]
        d["class"] = ("suspected merge" if "separate" in rel else "related subtopics" if "subtopic_shift" in rel else "sustained")
        summary[d["class"]] = summary.get(d["class"], 0) + 1
    p = PRIVATE_DIR / f"judge.discord.{MODEL}.json"
    p.write_text(json.dumps({"method": method, "judge": MODEL, "conversations": {f"{s}/{cid}": d for (s, cid), d in per.items()}}, ensure_ascii=False))
    p.chmod(0o600)
    print(json.dumps({"method": method, "conversations": len(per), "boundaries": len(jobs), "classes": summary,
                      "sizes_by_class": {k: sorted(d["size"] for d in per.values() if d["class"] == k) for k in summary}}), flush=True)


def agree(a_model, b_model):
    """Per-boundary agreement of two judges on the same Discord boundaries (counts only)."""
    A, B = (json.loads((PRIVATE_DIR / f"judge.discord.{m}.json").read_text())["conversations"] for m in (a_model, b_model))
    sep = lambda x: x["relation"] == "separate"  # noqa: E731
    both = n = only_a = only_b = 0
    big = {"a": 0, "b": 0, "both": 0, "n": 0}
    for k, da in A.items():
        for x, y in zip(da["boundaries"], B[k]["boundaries"]):
            assert x["a"] == y["a"] and x["b"] == y["b"]
            if "error" in (x["relation"], y["relation"]):
                continue
            n += 1
            both += sep(x) and sep(y)
            only_a += sep(x) and not sep(y)
            only_b += sep(y) and not sep(x)
        fa, fb = (any(sep(x) for x in d["boundaries"]) for d in (da, B[k]))
        if da["size"] >= 150:
            big["n"] += 1; big["a"] += fa; big["b"] += fb; big["both"] += fa and fb  # noqa: E702
    flag = {m: sum(any(sep(x) for x in d["boundaries"]) for d in D.values()) for m, D in ((a_model, A), (b_model, B))}
    flag_both = sum(any(sep(x) for x in A[k]["boundaries"]) and any(sep(x) for x in B[k]["boundaries"]) for k in A)
    print(json.dumps({"boundaries": n, "separate_both": both, f"separate_only_{a_model}": only_a,
                      f"separate_only_{b_model}": only_b, "agreement": round(100 * (n - only_a - only_b) / n, 1),
                      "conversations": len(A), "flagged": flag, "flagged_both": flag_both, "size_150_plus": big}))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["validate", "discord", "agree"])
    ap.add_argument("--method", default="ensemble:Qwen4-35B-A3B+think")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--endpoint", default=ENDPOINT)
    ap.add_argument("--no-think", action="store_true")
    ap.add_argument("--against", default="Qwen4-35B-A3B", help="agree: the other judge")
    a = ap.parse_args()
    MODEL, THINK = a.model, not a.no_think
    if a.cmd == "agree":
        agree(a.against, a.model)
    else:
        asyncio.run(validate(a.endpoint) if a.cmd == "validate" else discord(a.method, a.endpoint))
