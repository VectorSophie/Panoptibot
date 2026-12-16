"""Titles, grounded descriptions, subtopic titles and topic probes for recovered conversations (local LLM).

Each description must cite member message ids; citations outside the conversation are dropped and a conversation
with no valid citation is marked ungrounded. Identical member sets share one call across methods.

  python titles.py [MODEL]      reads/writes private/representations.json
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from openai import AsyncOpenAI

from data import PRIVATE_DIR, load_dataset
from llm_dla import ENDPOINT, complete

MODEL = sys.argv[1] if len(sys.argv) > 1 else "Qwen4-35B-A3B"
# Only describe the methods whose names start with one of these prefixes (comma-separated; empty = all methods).
METHODS = [m for m in os.environ.get("PB_TITLE_METHODS", "").split(",") if m]
# Topic probes ({key: description}) live in private/probes.json: they name what the server talks about.
PROBES = json.loads((PRIVATE_DIR / "probes.json").read_text()) if (PRIVATE_DIR / "probes.json").exists() else {}
STYLE = ("Write plainly and specifically, like a careful archivist. No slogans, no hype, no em dashes. Never use the "
         "patterns 'it's not X, it's Y' or 'X was this. You didn't.'. Describe only what the messages show.")
SCHEMA = {"type": "object", "required": ["title", "description", "evidence", "subtopics", "probes"], "properties": {
    "title": {"type": "string"}, "description": {"type": "string"},
    "evidence": {"type": "array", "items": {"type": "integer"}},
    "subtopics": {"type": "array", "items": {"type": "object", "required": ["group", "title", "probes"],
                                              "properties": {"group": {"type": "integer"}, "title": {"type": "string"},
                                                             "probes": {"type": "array", "items": {"enum": list(PROBES)}}}}},
    "probes": {"type": "object", "required": list(PROBES), "properties": {k: {"type": "boolean"} for k in PROBES}}}}


def render(msgs, ids, limit=120):
    pick = ids if len(ids) <= limit else ids[:limit // 2] + ids[-limit // 2:]
    return "\n".join(f"[{i}] {msgs[i]['name']}: {(msgs[i]['text'] or '[attachment]')[:400]}" for i in pick)


async def describe(client, msgs, conv, sem):
    groups = next((lv["groups"] for lv in conv["subtopics"] if lv["resolution"] == 0.08), [])
    gtxt = "\n".join(f"group {k}: messages {g[0]}..{g[-1]} ({len(g)} messages, ids {g[:12]})" for k, g in enumerate(groups))
    probes = "\n".join(f"- {k}: true if the conversation is substantially about {v}" for k, v in PROBES.items())
    body = (f"Below is one conversation recovered from a group chat. Message ids are in brackets.\n\n{render(msgs, conv['members'])}\n\n"
            f"Return JSON with:\n- title: 3 to 8 words naming what the conversation is about\n"
            f"- description: one or two sentences; every claim must be supported by a message you cite\n"
            f"- evidence: the ids of the 1 to 4 messages that best support the description\n"
            f"- subtopics: for each group below, a short title and the probe keys (from the list after this) that the group is substantially about; empty list if there are no groups\n{gtxt}\n"
            f"- probes:\n{probes}\n\n{STYLE} Use English for the title and description; keep names and terms as written.")
    out = None
    for attempt in range(3):
        async with sem:
            r = await complete(
                client, model=MODEL, messages=[{"role": "user", "content": body}], temperature=0.3 * attempt, max_tokens=2000,
                response_format={"type": "json_schema", "json_schema": {"name": "conv", "schema": SCHEMA}},
                extra_body={"chat_template_kwargs": {"enable_thinking": False}})
        try:
            out = json.loads(r.choices[0].message.content)
            break
        except json.JSONDecodeError:
            continue
    if out is None:
        return {"title": "(description failed)", "description": "", "evidence": [], "subtopics": [], "grounded": False,
                "probes": {k: False for k in PROBES}}
    members = set(conv["members"]) | set(conv["bridge_members"])
    out["evidence"] = [i for i in out["evidence"] if i in members]
    out["grounded"] = bool(out["evidence"])
    return out


async def main():
    p = PRIVATE_DIR / "representations.json"
    reps = json.loads(p.read_text())
    msgs_by = {f["name"]: f["messages"] for f in load_dataset("discord")}
    client = AsyncOpenAI(base_url=ENDPOINT, api_key="local", timeout=600)
    sem = asyncio.Semaphore(8)
    cache, jobs = {}, []
    for sample, by_method in reps.items():
        for name, rep in by_method.items():
            if METHODS and not name.startswith(tuple(METHODS)):
                continue
            for conv in rep["conversations"]:
                if conv["size"] < 3:
                    continue
                key = (sample, tuple(conv["members"]))
                if key not in cache:
                    cache[key] = asyncio.ensure_future(describe(client, msgs_by[sample], conv, sem))
                jobs.append((conv, cache[key]))
    await asyncio.gather(*cache.values())
    for conv, fut in jobs:
        conv["summary"] = fut.result()
    p.write_text(json.dumps(reps, ensure_ascii=False))
    p.chmod(0o600)
    n = len(cache)
    ung = sum(1 for f in cache.values() if not f.result()["grounded"])
    print(f"described {n} distinct conversations ({ung} ungrounded)")


if __name__ == "__main__":
    asyncio.run(main())
