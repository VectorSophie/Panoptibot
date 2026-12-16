"""Separate historical-candidate retrieval from the LLM's assignment decision on long-range links.

Targets: Discord hidden replies (discord-masked) and IRC gold links whose parent is more than 40 messages back.
For each target, the dialogue state just before it is replayed from a finished DLA run (plain, no retrieval), so
the probe asks exactly the question that run faced, with a controlled candidate set:

  window    recent dialogues only (what plain DLA saw)
  retrieved recent + the retrieval.py candidates (what RA-DLA sees)
  oracle    recent + the correct historical dialogue + the retrieved distractors

Reported per target set: message-level retrieval recall (parent message in the pool / kept top 3), dialogue-level
reachability (parent's dialogue in the window, or retrieved), and decision accuracy (chose the parent's dialogue)
under each candidate set. Discord decisions are private; only counts are printed.

  python oracle.py discord     -> results/oracle-discord.json (counts)
  python oracle.py irc         -> results/oracle-irc.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter

from openai import AsyncOpenAI

from data import LAB, PRIVATE_DIR, load_dataset
from graph import llm_decisions
from linkmodel import RESULTS, load_emb
from llm_dla import ENDPOINT, SCHEMA, complete, prompt
from retrieval import EMB, HIST_GAP, base, candidates

NATURAL = ("sample1", "sample2", "sample3")
CONDS = ("plain", "window", "retrieved", "oracle", "conv@1", "conv@3", "conv@5")   # pinned samples; sample4-7 were selected for long-range replies


def targets(ds):
    out = []
    for f in load_dataset(ds):
        ids, msgs = set(f["eval_ids"]), f["messages"]
        pairs = ({(m["idx"], m["gold_reply"]) for m in msgs if "gold_reply" in m} if ds.startswith("discord")
                 else {(c, p) for c, p in f["gold"] if c != p})
        for c, p in sorted(pairs):
            if c in ids and p in ids and c - p > HIST_GAP:
                group = ("natural" if f["name"].startswith(NATURAL) else "challenge") if ds.startswith("discord") else "irc"
                out.append((f, c, p, group))
    return out


async def decide(client, msgs, i, dialogue_of, members, retrieved):
    body, valid = prompt(msgs, i, dialogue_of, members, HIST_GAP, 5, retrieved)
    for _ in range(3):
        r = await complete(client, model="Qwen4-35B-A3B", temperature=0, max_tokens=4096,
                           messages=[{"role": "user", "content": body}],
                           response_format={"type": "json_schema", "json_schema": {"name": "assignment", "schema": SCHEMA}},
                           extra_body={"chat_template_kwargs": {"enable_thinking": True}})
        try:
            out = json.loads(r.choices[0].message.content)
            if out["is_new_dialogue"] or not valid:
                return None
            if str(out["dialogue_id"]) in valid:
                return int(out["dialogue_id"])
        except Exception:  # noqa: BLE001
            pass
    return None


async def run(which):
    ds = "discord-masked" if which == "discord" else "irc-test"
    plain = (PRIVATE_DIR / f"llm.Qwen4-35B-A3B.{ds}.prev40.subs5.think.json" if which == "discord"
             else RESULTS / "llm" / f"Qwen4-35B-A3B.{ds}.prev40.subs5.think.json")
    retr_p = PRIVATE_DIR / f"retrieval.{ds}.json" if which == "discord" else LAB / "cache" / "retrieval" / f"{ds}.json"
    dec, retr, emb = llm_decisions(plain), json.loads(retr_p.read_text()), load_emb(EMB, base(ds))
    # conversation-level candidates from convmem.py (learned combination, top 5 per target): pool-size conditions
    cm_name = "discord-plain" if which == "discord" else "irc-test-plain"
    cm_p = (PRIVATE_DIR if which == "discord" else LAB / "cache" / "convmem") / f"convmem-ranked.{cm_name}.json"
    conv_ranked = json.loads(cm_p.read_text()) if cm_p.exists() else {}
    client = AsyncOpenAI(base_url=ENDPOINT, api_key="local", timeout=1800)
    rows, jobs = [], []
    for f, c, p, group in targets(ds):
        d = dec.get(f["name"], {})
        if not d or p not in d:
            continue
        msgs = f["messages"]
        dialogue_of = {k: v["dialogue"] for k, v in d.items() if k < c}
        members = {}
        for k in sorted(dialogue_of):
            members.setdefault(dialogue_of[k], []).append(k)
        gold_d = dialogue_of[p]
        recent = {dialogue_of[k] for k in range(c - HIST_GAP, c) if k in dialogue_of}
        got = [(j, s) for j, s in retr.get(f["name"], {}).get(str(c), [])]
        pool = candidates(f, c, emb[f["name"].removesuffix(".masked")])
        row = {"group": group, "in_pool": p in pool, "in_top3": p in {j for j, _ in got},
               "dialogue_in_window": gold_d in recent,
               "dialogue_retrieved": gold_d in {dialogue_of.get(j) for j, _ in got},
               "plain_correct": d[c]["dialogue"] == gold_d}
        rows.append(row)
        oracle = [(p, 1.0)] + [x for x in got if x[0] != p][:2]
        conds = [("window", ()), ("retrieved", got), ("oracle", oracle)]
        cr = conv_ranked.get(f"{f['name']}:{c}")
        if cr is not None:   # the last member of each ranked conversation stands for it in the prompt
            conds += [(f"conv@{k}", [(last, 1.0) for _, last in cr[:k]]) for k in (1, 3, 5)]
            row["conv_ranked_available"] = True
        for cond, cand in conds:
            jobs.append((row, cond, decide(client, msgs, c, dialogue_of, members, cand), gold_d))
    outs = await asyncio.gather(*(j[2] for j in jobs))
    for (row, cond, _, gold_d), choice in zip(jobs, outs):
        row[f"{cond}_correct"] = choice == gold_d
    res = {}
    for group in sorted({r["group"] for r in rows}):
        rs = [r for r in rows if r["group"] == group]
        cnt = lambda k, sub=rs: sum(r[k] for r in sub)  # noqa: E731
        hard = [r for r in rs if not r["dialogue_in_window"]]
        res[group] = {
            "targets": len(rs),
            "retrieval": {"parent_in_pool": cnt("in_pool"), "parent_in_top3": cnt("in_top3"),
                          "dialogue_in_window": cnt("dialogue_in_window"), "dialogue_retrieved": cnt("dialogue_retrieved"),
                          "dialogue_reachable": sum(r["dialogue_in_window"] or r["dialogue_retrieved"] for r in rs)},
            "decision_all": {k: sum(r.get(f"{k}_correct", False) for r in rs) for k in CONDS},
            "decision_dialogue_not_in_window": {"n": len(hard)} | {k: sum(r.get(f"{k}_correct", False) for r in hard) for k in CONDS},
            "failure_breakdown_retrieved": dict(Counter(
                "correct" if r["retrieved_correct"] else
                ("LLM decision (candidate was available)" if r["dialogue_in_window"] or r["dialogue_retrieved"] else "retrieval (not available)")
                for r in rs)),
        }
        print(group, json.dumps(res[group]), flush=True)
    (RESULTS / f"oracle-{which}.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("which", choices=["discord", "irc"])
    asyncio.run(run(ap.parse_args().which))
