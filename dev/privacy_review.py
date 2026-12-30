#!/usr/bin/env python3
"""Second privacy pass: a local model reads text about to become public and flags what lists cannot catch,
such as a paraphrase of a real conversation or a figure about an identifiable member.

It runs where the local model is (the GPU host). It sends text only to the OpenAI-compatible endpoint in
$PRIVACY_REVIEW_URL (a local server), and prints `where  category` per flagged line. The model's reasons are
never printed, because they may restate what they flag. Lines are deduplicated, so a range of commits costs
about as much as its distinct added text.

  git diff -U0 A B | dev/privacy_review.py -          a diff on stdin
  dev/privacy_review.py --range A..B                  every commit in a range (in a checkout)

Exit status: 0 clean, 1 flagged, 3 model unavailable (nothing was checked; callers decide).
Without --load it only uses a model that is already loaded (llama-swap /running), so a review never starts one.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from privacy_check import added_lines, commits  # noqa: E402

CHUNK = 120
MIN_CHUNK = 15
PROMPT = """You check text that is about to be published in a PUBLIC code repository. The project analyses one
private Discord server. Publishing must never reveal anything about that server's real members or conversations.

Flag a line if it does any of these:
- quotes, paraphrases or summarises something a real member said, or describes a real conversation, incident,
  argument, joke, topic or story from the server (including "the admins' example about ...");
- gives the headline, title or caption of a real draft story;
- names a real member, channel, server, game or topic of conversation;
- states an exact figure about an identifiable member (days away, message counts, reactions);
- reproduces wording an admin typed (a search query, feedback, an example they chose).

Do not flag: code, configuration, engineering measurements and aggregate counts (calls, latency, recall,
conversation totals), descriptions of methods, and examples that are clearly synthetic (placeholder names such
as Sam Lee, Alice, Bob, X, Y; words like "synthetic", "fictional", "made up"; invented words such as blorp).

Lines are numbered. Answer with JSON only: {"flags": [{"n": <line number>, "category": "<one of: quote,
description, headline, name, member-figure, admin-wording>"}]}. Do not repeat or explain the flagged text.
An empty list is the usual answer.

"""


def post(url, model, text, timeout=600):
    body = {"model": model, "temperature": 0, "max_tokens": 800,
            "messages": [{"role": "user", "content": PROMPT + text}],
            "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.load(r)["choices"][0]["message"]["content"]
    m = re.search(r"\{.*\}", out, re.S)
    return json.loads(m.group(0)).get("flags", []) if m else None


def loaded(url, model) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/running", timeout=5) as r:
            return any(model in json.dumps(x) for x in json.load(r).get("running", []))
    except OSError:
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("diff", nargs="?", help="'-' for a diff on stdin")
    ap.add_argument("--range")
    ap.add_argument("--load", action="store_true", help="allow the request to load the model through llama-swap")
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args(argv)
    url = os.environ.get("PRIVACY_REVIEW_URL", "")
    model = os.environ.get("PRIVACY_REVIEW_MODEL", "")
    if not url or not model:
        print("privacy review: set PRIVACY_REVIEW_URL and PRIVACY_REVIEW_MODEL", file=sys.stderr)
        return 3
    if not a.load and not loaded(url, model):
        print("privacy review: model not loaded; nothing checked", file=sys.stderr)
        return 3

    items = []
    if a.range:
        for _sha, its, _names in commits([a.range]):
            items += its
    else:
        items = list(added_lines(sys.stdin.read()))
    where_of, order = {}, []
    for where, line in items:
        if line is None or len(line.strip()) < 12 or re.search(r"(^|/)(uv\.lock|.*\.svg)", where):
            continue
        key = line.strip()
        if key not in where_of:
            where_of[key] = []
            order.append(key)
        where_of[key].append(where)
    chunks = [order[i:i + CHUNK] for i in range(0, len(order), CHUNK)]
    flagged, failed = [], 0

    def ask(chunk):
        text = "\n".join(f"{i + 1}: {l[:400]}" for i, l in enumerate(chunk))
        for wait in (0, 10, 30):             # llama-swap caps concurrent requests per model; other work may hold them
            time.sleep(wait)
            try:
                got = post(url, model, text)
                if got is not None:
                    return got
            except (OSError, ValueError):
                pass
        return None

    def run(chunk):
        """A chunk that gets no usable answer is split in half and asked again, down to MIN_CHUNK lines."""
        got = ask(chunk)
        if got is not None:
            return [(chunk, got)]
        if len(chunk) <= MIN_CHUNK:
            return [(chunk, None)]
        half = len(chunk) // 2
        return run(chunk[:half]) + run(chunk[half:])

    with cf.ThreadPoolExecutor(a.workers) as ex:
        for chunk, got in (pair for pairs in ex.map(run, chunks) for pair in pairs):
            if got is None:
                failed += 1
                continue
            for f in got:
                try:
                    line = chunk[int(f["n"]) - 1]
                except (KeyError, ValueError, IndexError, TypeError):
                    continue
                flagged.append((where_of[line], str(f.get("category", "flag"))[:20]))
    for wheres, cat in flagged:
        print(f"{wheres[0]}  model:{cat}" + (f"  (+{len(wheres) - 1} more)" if len(wheres) > 1 else ""))
    print(f"privacy review: {len(order)} distinct lines in {len(chunks)} chunks, {len(flagged)} flagged, "
          f"{failed} chunks unanswered", file=sys.stderr)
    if failed:
        return 3 if not flagged else 1
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())
