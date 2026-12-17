"""Regression harness for the production assigner (spec 2, section 9). Runs panoptibot.analysis.assign unchanged,
with its default configuration (window, conversation memory, rendering), over pinned data. Nothing here is imported
by runtime code.

  python prod_check.py irc [--files N]       IRC test, pooled exact-match F1 (gate: >= 55.6)
  python prod_check.py discord-SAMPLE        a pinned sample (sample1..3): explicit-reply retention next to the spike's
                                             Qwen4 run (316/324 on sample3) and ARI against it (diagnostic)

Run under gpuq with llama-swap serving Qwen4 (PB_LLM_ENDPOINT, PB_LLM_CONCURRENCY). The panoptibot checkout must be
importable (PYTHONPATH). Decisions go to results/prod/ (IRC) or private/ (Discord, 0600); stdout has counts only.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from data import LAB, PRIVATE_DIR, load_dataset
from metrics import all_metrics, ari, clusters_from_links

from panoptibot.analysis import assign as A
from panoptibot.analysis.llm import LLM
from panoptibot.analysis.pipeline import run_config

ENDPOINT = os.environ.get("PB_LLM_ENDPOINT", "http://127.0.0.1:8013/v1")
CONCURRENCY = int(os.environ.get("PB_LLM_CONCURRENCY", "4"))
MODEL = os.environ.get("PB_LLM_MODEL", "Qwen4-35B-A3B")
GATE = 55.6
GAP = 6 * 3600


def to_msgs(f: dict, *, mentions: bool) -> tuple[list[A.Msg], dict[int, str]]:
    authors: dict[str, int] = {}
    for m in f["messages"]:
        authors.setdefault(m["author"], len(authors) + 1)
    return [A.Msg(id=m["idx"], container_id=0, author_id=authors[m["author"]], author_name=m["name"],
                  at=datetime.fromtimestamp(m["t"], UTC), text=m["text"] or "", has_media=bool(m.get("media")),
                  reply_to_id=m.get("reply_to"), system=m["author"] == "=SYSTEM=",
                  mention_ids=tuple(authors[a] for a in m.get("mentions", ()) if a in authors) if mentions else ())
            for m in f["messages"]], {authors[m["author"]]: m["name"] for m in f["messages"]}


async def run_file(llm: LLM, f: dict, start: int, end: int, *, mentions: bool) -> dict[int, dict]:
    msgs, names = to_msgs(f, mentions=mentions)
    state, out = A.State(), {}
    for i in range(start, end):
        m = msgs[i]
        parent = msgs[m.reply_to_id] if m.reply_to_id is not None else None
        d = await A.assign(llm, state, m, msgs[i + 1:i + 1 + A.W_SUBS], names, parent)
        out[i] = {"conversation": d.conversation, "decision": d.decision, "flags": d.flags, "reason": d.reason,
                  "historical": d.evidence.get("historical", False), "earlier": len(d.evidence.get("earlier", []))}
    return out


def links_of(dec: dict[int, dict]) -> set[tuple[int, int]]:
    links, last = set(), {}
    for i in sorted(dec):
        c = dec[i]["conversation"]
        links.add((i, last.get(c, i)))
        last[c] = i
    return links


# the commit of the code actually imported, taken at start (the checkout may move during a long run)
REV = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                     cwd=Path(A.__file__).resolve().parents[2]).stdout.strip()


def provenance(llm: LLM, wall: float) -> dict:
    return {"config": run_config(MODEL) | {"endpoint": "llama-swap", "concurrency": CONCURRENCY},
            "code_version": REV, "stats": llm.usage.as_dict() | {"wall_secs": round(wall, 1)}}


async def irc(files: int) -> None:
    data = load_dataset("irc-test")[: files or None]
    t0 = time.time()
    async with LLM(ENDPOINT, MODEL, concurrency=CONCURRENCY) as llm:
        res = await asyncio.gather(*(run_file(llm, f, max(0, f["eval_ids"][0] - A.W_PREV), f["eval_ids"][-1] + 1,
                                              mentions=False) for f in data))
    gold, pred, ids, order = set(), set(), [], []
    for f, dec in zip(data, res):
        ns = lambda x, n=f["name"]: (n, x)  # noqa: E731
        gold |= {(ns(a), ns(b)) for a, b in f["gold"]}
        pred |= {(ns(a), ns(b)) for a, b in links_of(dec)}
        ids += [ns(i) for i in f["eval_ids"]]
        order += [ns(m["idx"]) for m in f["messages"]]
    metrics = all_metrics(gold, pred, ids, order)
    out = provenance(llm, time.time() - t0) | {
        "dataset": "irc-test", "files": len(data), "messages": len(ids), "metrics": metrics,
        "gate": {"em_f_min": GATE, "pass": metrics["em_f"] >= GATE},
        "decisions": {f["name"]: {str(i): v for i, v in d.items()} for f, d in zip(data, res)}}
    path = LAB / "results" / "prod" / f"irc-test.{out['code_version'][:8]}.{len(data)}files.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, default=float))
    print(json.dumps({k: round(metrics[k], 1) for k in ("em_p", "em_r", "em_f", "ari", "one_to_one")}
                     | {"pass": out["gate"]["pass"], "files": len(data), "messages": len(ids)} | out["stats"]))


def reply_bins(msgs: list[dict], conv: dict[int, int]) -> dict[str, str]:
    """Explicit replies kept in their parent's conversation, binned as in the spike's reply_check.py."""
    bins = {"all": [0, 0], "parent 41-200 back": [0, 0], "parent >200 back": [0, 0], "across a >6 h gap": [0, 0]}
    for i, m in enumerate(msgs):
        p = m.get("reply_to")
        if p is None or i not in conv or p not in conv:
            continue
        kept = conv[i] == conv[p]
        keys = ["all"] + (["parent 41-200 back"] if 40 < i - p <= 200 else []) + (["parent >200 back"] if i - p > 200 else [])
        keys += ["across a >6 h gap"] if any(msgs[k]["t"] - msgs[k - 1]["t"] > GAP for k in range(p + 1, i + 1)) else []
        for k in keys:
            bins[k][0] += kept
            bins[k][1] += 1
    return {k: f"{a}/{b}" for k, (a, b) in bins.items()}


async def discord_sample(name: str) -> None:
    """A pinned Discord sample (no gold): reply retention and ARI against the spike's Qwen4 thinking run."""
    f = next(x for x in load_dataset("discord") if x["name"] == name)
    msgs = f["messages"]
    t0 = time.time()
    async with LLM(ENDPOINT, MODEL, concurrency=CONCURRENCY) as llm:
        dec = await run_file(llm, f, 0, len(msgs), mentions=True)
    spike = json.loads((PRIVATE_DIR / "llm.Qwen4-35B-A3B.discord.prev40.subs5.think.json").read_text())["decisions"][name]
    spike_conv = {int(i): v["dialogue"] for i, v in spike.items()}
    ids = sorted(dec)
    ours = clusters_from_links(ids, links_of(dec))
    theirs = clusters_from_links(ids, links_of({i: {"conversation": c} for i, c in spike_conv.items()}))
    out = provenance(llm, time.time() - t0) | {
        "dataset": f"discord/{name}", "messages": len(ids),
        "reply_retention": reply_bins(msgs, {i: v["conversation"] for i, v in dec.items()}),
        "reply_retention_spike_qwen4": reply_bins(msgs, spike_conv),
        "ari_vs_spike_qwen4": ari(ours, theirs),  # metrics.ari is already a percentage
        "conversations": len({v["conversation"] for v in dec.values()}),
        "conversations_spike_qwen4": len(set(spike_conv.values())),
        "historical_choices": sum(v["historical"] for v in dec.values()),
        "flags": {k: sum(k in v["flags"] for v in dec.values()) for k in ("reply_elsewhere", "schema_retry")},
        "decisions": {str(i): v for i, v in dec.items()}}
    path = PRIVATE_DIR / f"prod.{name}.{out['code_version'][:8]}.json"   # reasons quote private content
    path.write_text(json.dumps(out, ensure_ascii=False, default=float))
    path.chmod(0o600)
    print(json.dumps({k: v for k, v in out.items() if k not in ("decisions", "config")}, default=float))


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "irc":
        asyncio.run(irc(int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[2] == "--files" else 0))
    elif cmd.startswith("discord-"):
        asyncio.run(discord_sample(cmd.removeprefix("discord-")))
    else:
        raise SystemExit(__doc__)
