"""LLM conversation disentanglement: DLA+SC (Takada & Mori, LaCATODA 2026), via the local llama-swap endpoint.

Greedy, chronological: each target message is assigned to one candidate dialogue (any dialogue with a member among
the previous W_PREV messages) or starts a new one; W_SUBS following messages are shown as reference only.
Deviations from the paper, recorded in results: dialogues in the prompt are capped at their last MAX_PER_DIALOGUE
utterances; output is constrained by a JSON schema (retries kept); Discord messages also carry their explicit
reply target and mentions; the 'reason' field is kept short.

Retrieval-augmented variant (--retrieve, our extension): the prompt also lists "earlier dialogues", the current
dialogues of historical messages proposed by retrieval.py (embedding + reranker, older than the W_PREV window).
They are candidates like the recent ones, so a message can continue a conversation from hours or days before.

  python llm_dla.py MODEL DATASET [--subs 5] [--prev 40] [--think] [--retrieve]   -> results/llm/<model>.<dataset>...json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from datetime import datetime, timezone

from openai import APIConnectionError, AsyncOpenAI, RateLimitError

from data import LAB, PRIVATE_DIR, load_dataset
from linkmodel import RESULTS, evaluate, is_system

ENDPOINT = os.environ.get("PB_LLM_ENDPOINT", "http://127.0.0.1:8013/v1")
MAX_PER_DIALOGUE = 30
RETRIES = 5
# llama-swap caps concurrent requests per model; two runs at 5 streams each stay under it. 429s back off and retry.
CONCURRENCY = int(os.environ.get("PB_LLM_CONCURRENCY", "5"))
_SEM = None


async def complete(client, **kw):
    global _SEM
    _SEM = _SEM or asyncio.Semaphore(CONCURRENCY)
    for wait in [5, 15, 30, 60, 120, 240, 240, 240]:
        try:
            async with _SEM:
                return await client.chat.completions.create(**kw)
        except (RateLimitError, APIConnectionError):
            await asyncio.sleep(wait)
    async with _SEM:
        return await client.chat.completions.create(**kw)

INSTRUCTION = """# Instruction
You are given a multi-user chat with each line labeled with an index number, timestamp, speaker's name, and text message for an utterance. Your task is to identify to which previous dialogue the target utterance is responding. Assign the target utterance to exactly one existing dialogue from candidate dialogue IDs, or determine it starts a new dialogue. Note that the utterance is more likely to be responding to a nearby one. Subsequent utterances are provided only as reference information - never select the id from Subsequent utterances.

# Rule
chat contains system messages that are fundamentally different from user-generated messages. The following rule should be followed when handling these messages.

## Definition of system message
- "speaker" is "system_message".
- "message" starts with "===".

## How to assign
Most system messages have no response relationship to other utterances. Generally, you should set "is_new_dialogue" to true.
"""

EARLIER = """
## Earlier dialogues
Earlier dialogues are older conversations that a retrieval system found similar to the target. Each shows the matching utterance and its latest utterances. Choose one only if the target clearly continues that conversation; a similar topic alone is not enough.
"""

OUTPUT = """# Output
Return a JSON object:
- "is_new_dialogue": true if the target starts a new dialogue.
- "dialogue_id": if is_new_dialogue is false, the ID of the selected candidate dialogue.
- "reason": one short sentence.
"""

SCHEMA = {"type": "object", "properties": {"is_new_dialogue": {"type": "boolean"}, "dialogue_id": {"type": "string"},
                                           "reason": {"type": "string"}},
          "required": ["is_new_dialogue", "dialogue_id", "reason"]}


def utt(m, msgs):
    ts = datetime.fromtimestamp(m["t"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    sys_ = is_system(m)
    u = {"utterance_id": m["idx"], "timestamp": ts, "speaker": "system_message" if sys_ else m["name"],
         "message": ("=== " + m["text"]) if sys_ else (m["text"] or ("[attachment]" if m.get("media") else ""))}
    if m.get("reply_to") is not None:
        u["replies_to_utterance_id"] = m["reply_to"]
    if m.get("mentions") and "reply_to_id" in m:  # Discord: mentions are user ids; show names when known
        names = {x["author"]: x["name"] for x in msgs}
        u["mentions"] = [names.get(a, "someone") for a in m["mentions"]]
    return u


def prompt(msgs, i, dialogue_of, members, w_prev, w_subs, retrieved=(), earlier_full=False, earlier_text=EARLIER):
    """earlier_full/earlier_text: oracle.py diagnose only (earlier dialogues rendered like recent ones, other wording)."""
    prev = range(max(0, i - w_prev), i)
    cands = sorted({dialogue_of[k] for k in prev if k in dialogue_of}, key=lambda d: members[d][0])
    dialogues = []
    for d in cands:
        ms = members[d][-MAX_PER_DIALOGUE:]
        dialogues.append({"dialogue_id": str(d), "participants": sorted({msgs[k]["name"] for k in members[d]}),
                          "time_difference_from_target_seconds": float(msgs[i]["t"] - msgs[members[d][-1]]["t"]),
                          "utterances": [utt(msgs[k], msgs) for k in ms]})
    earlier, seen = [], set(cands)
    for j, _p in retrieved:  # best first; a dialogue already in the recent window is not repeated
        d = dialogue_of.get(j)
        if d is None or d in seen:
            continue
        seen.add(d)
        head = {"dialogue_id": str(d), "participants": sorted({msgs[k]["name"] for k in members[d]}),
                "time_difference_from_target_seconds": float(msgs[i]["t"] - msgs[members[d][-1]]["t"])}
        if earlier_full:
            ms = members[d][-MAX_PER_DIALOGUE:]
            ms = ms if j in ms else [j] + ms[1:]   # keep the retrieved utterance (the parent, in the oracle condition)
            earlier.append(head | {"utterances": [utt(msgs[k], msgs) for k in ms]})
            continue
        tail = [k for k in members[d][-3:] if k != j]
        earlier.append(head | {"matching_utterance": utt(msgs[j], msgs), "latest_utterances": [utt(msgs[k], msgs) for k in tail]})
    ids = cands + [int(e["dialogue_id"]) for e in earlier]
    subs = [utt(msgs[k], msgs) for k in range(i + 1, min(len(msgs), i + 1 + w_subs))]
    target = json.dumps(utt(msgs[i], msgs), ensure_ascii=False, indent=1)
    body = (f"{INSTRUCTION}{earlier_text if earlier else ''}\n# Chat data\n\n## Candidate dialogue IDs\n" + "\n".join(str(d) for d in ids) +
            "\n\n## Previous dialogues\n" + json.dumps(dialogues, ensure_ascii=False, indent=1) +
            ("\n\n## Earlier dialogues\n" + json.dumps(earlier, ensure_ascii=False, indent=1) if earlier else "") +
            f"\n\n## Target utterance\n{target}\n\n## Subsequent utterances\n" + json.dumps(subs, ensure_ascii=False, indent=1) +
            f"\n\n{OUTPUT}\n# Confirm\nYou assign this target utterance.\n{target}")
    return body, {str(d) for d in ids}


async def run_file(client, model, f, args, stats, retr=None):
    msgs = f["messages"]
    retr = retr or {}
    start = max(0, f["eval_ids"][0] - args.prev)
    end = f["eval_ids"][-1] + 1
    dialogue_of, members, decisions = {}, {}, {}
    for i in range(start, end):
        body, valid = prompt(msgs, i, dialogue_of, members, args.prev, args.subs, retr.get(str(i), ()))
        choice, reason, extra = None, "", ""
        for attempt in range(RETRIES):
            t0 = time.time()
            r = await complete(
                client, model=model, messages=[{"role": "user", "content": body + extra}], temperature=0, max_tokens=4096 if args.think else 300,
                response_format={"type": "json_schema", "json_schema": {"name": "assignment", "schema": SCHEMA}},
                extra_body={"chat_template_kwargs": {"enable_thinking": bool(args.think)}})
            stats["calls"] += 1
            stats["secs"] += time.time() - t0
            stats["prompt_tokens"] += r.usage.prompt_tokens
            stats["completion_tokens"] += r.usage.completion_tokens
            try:
                out = json.loads(r.choices[0].message.content)
                if out["is_new_dialogue"] or not valid:
                    choice = None
                elif str(out["dialogue_id"]) in valid:
                    choice = int(out["dialogue_id"])
                else:
                    raise ValueError("not a candidate")
                reason = out.get("reason", "")[:300]
                break
            except Exception:  # noqa: BLE001
                stats["retries"] += 1
                extra = "\n\nWARNING: your previous answer was invalid. Return valid JSON and choose a dialogue_id from the candidate list."
        d = choice if choice is not None else i
        dialogue_of[i] = d
        members.setdefault(d, []).append(i)
        decisions[i] = {"dialogue": d, "new": choice is None, "reason": reason}
        if choice is not None and str(choice) in valid and not any(dialogue_of.get(k) == choice for k in range(max(0, i - args.prev), i)):
            decisions[i]["historical"] = True   # chose an earlier (retrieved) dialogue
    return f["name"], decisions


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("dataset")
    ap.add_argument("--prev", type=int, default=40)
    ap.add_argument("--subs", type=int, default=5)
    ap.add_argument("--think", action="store_true")
    ap.add_argument("--files", type=int, default=0, help="limit to the first N files (smoke runs)")
    ap.add_argument("--only", default="", help="comma-separated file names (e.g. the Takada dev subset)")
    ap.add_argument("--retrieve", action="store_true", help="add retrieved earlier dialogues (retrieval.py collect first)")
    args = ap.parse_args()
    data = load_dataset(args.dataset)
    if args.files:
        data = data[:args.files]
    if args.only:
        data = [f for f in data if f["name"] in args.only.split(",")]
    client = AsyncOpenAI(base_url=ENDPOINT, api_key="local", timeout=1800)
    stats = {"calls": 0, "secs": 0.0, "retries": 0, "prompt_tokens": 0, "completion_tokens": 0}
    t0 = time.time()
    retr = {}
    if args.retrieve:
        rp = PRIVATE_DIR / f"retrieval.{args.dataset}.json" if args.dataset.startswith("discord") else LAB / "cache" / "retrieval" / f"{args.dataset}.json"
        retr = json.loads(rp.read_text())
    res = dict(await asyncio.gather(*(run_file(client, args.model, f, args, stats, retr.get(f["name"])) for f in data)))
    stats["wall_secs"] = time.time() - t0
    tag = (f"{args.model}.{args.dataset}.prev{args.prev}.subs{args.subs}{'.think' if args.think else ''}{'.ra' if args.retrieve else ''}"
           f"{'.only' + str(len(data)) if args.only else ''}")
    out = {"config": vars(args) | {"max_per_dialogue": MAX_PER_DIALOGUE, "endpoint": "llama-swap"}, "stats": stats | {"historical_choices": sum(
               1 for d in res.values() for v in d.values() if v.get("historical"))},
           "decisions": {k: {str(i): v for i, v in d.items()} for k, d in res.items()}}
    if args.dataset.startswith("discord"):
        path = PRIVATE_DIR / f"llm.{tag}.json"   # reasons quote private content
    else:
        # Links for evaluation: each message to the previous member of its dialogue (cluster metrics are what count)
        links = {}
        for name, dec in res.items():
            last = {}
            for i in sorted(dec):
                d = dec[i]["dialogue"]
                links.setdefault(name, set()).add((i, last.get(d, i)))
                last[d] = i
        out["metrics"] = evaluate(data, links)
        path = RESULTS / "llm" / f"{tag}.json"
        print(json.dumps({k: round(v, 2) for k, v in out["metrics"].items()}), flush=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, default=float))
    if args.dataset.startswith("discord"):
        path.chmod(0o600)
    print(json.dumps(stats), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
