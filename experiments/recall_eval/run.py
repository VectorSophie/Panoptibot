"""Known-item evaluation of /recall on the production graph (bounded experiment, GPU host, private outputs).

  python run.py queries   local LLM writes three memory-style queries per sampled conversation -> private
  python run.py score     every system on every query -> metrics (printed) and a private failure report

A sampled conversation is the item to find. The local model sees an excerpt and writes how a member might try to
recall it: a paraphrased gist (checked for copied 4-word sequences), a half-remembered fragment, and who-and-when.
Synthetic queries are a proxy: they say which system finds the right conversation more often, not whether real
questions are answered. Real admin questions are the next step. Prints metrics only.

`real` scores the admins' own queries (private real_queries.json; see the README).
Env: ANALYSIS_ENV_FILE (the GPU host's .env.analysis), RECALL_EVAL_DIR (private output directory).
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv

from panoptibot.analysis import recall as R
from panoptibot.analysis.llm import LLM
from panoptibot.observer import lore as L

SEED = 20261227
PER_BUCKET = 40
BUCKETS = ((10, 29), (30, 99), (100, 10_000))
EXCERPT = 40
K = 4                       # cards /recall shows
RRF_K = 60
QUERY_SCHEMA = {"type": "object", "properties": {
    "gist": {"type": "string", "maxLength": 200}, "fragment": {"type": "string", "maxLength": 200},
    "who_when": {"type": "string", "maxLength": 200}}, "required": ["gist", "fragment", "who_when"]}
PARSE_SCHEMA = {"type": "object", "properties": {
    "people": {"type": "array", "items": {"type": "string"}},
    "after": {"type": ["string", "null"]}, "before": {"type": ["string", "null"]}},
    "required": ["people", "after", "before"]}
QUERY_PROMPT = """Below is a conversation from a friend group's Discord server, from {date}. Today is {today}.
Write three short search queries (5 to 15 words each) that a member who half-remembers it might type to find it
again, each from a different kind of memory:
- gist: what it was about, in your own words. Do not copy any phrase of three or more words from the conversation.
- fragment: a half-remembered detail or approximate wording of something said; it may be slightly wrong.
- who_when: who was involved (at most two of: {people}) and roughly when, said the way a person would ("early
  December", "a couple of weeks ago"), plus a vague hint of the topic.

Conversation:
{lines}"""
PARSE_PROMPT = """Extract search constraints from this question about a group chat's history. Today is {today}.
Members: {members}. Return the members it names (exact names from the list), and an ISO date range it implies
(after, before; null when not implied). Question: {query}"""


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def private(name: str) -> Path:
    d = Path(env("RECALL_EVAL_DIR", "recall_eval")).expanduser()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d / name


def save(name: str, obj) -> None:
    p = private(name)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=str)


async def sample(conn) -> list[dict]:
    rows = await (await conn.execute(
        "SELECT c.id, count(*) FROM analysis.conversations c JOIN analysis.assignments a ON a.conversation_id = c.id"
        " WHERE c.status = 'active' AND c.title IS NOT NULL GROUP BY c.id")).fetchall()
    rng = random.Random(SEED)
    out = []
    for lo, hi in BUCKETS:
        ids = sorted(cid for cid, n in rows if lo <= n <= hi)
        out += [{"conversation": cid, "bucket": f"{lo}-{hi}"} for cid in rng.sample(ids, min(PER_BUCKET, len(ids)))]
    return out


async def members(conn, cid: int) -> list[tuple]:
    return await (await conn.execute(
        "SELECT m.id, u.display_name, m.created_at, COALESCE(m.content, '') FROM analysis.assignments a"
        " JOIN v_messages m ON m.id = a.message_id JOIN v_members u ON u.id = m.author_id"
        " WHERE a.conversation_id = %s ORDER BY m.id", (cid,))).fetchall()


def ngrams(text: str, n: int = 4) -> set[tuple]:
    w = re.findall(r"\w+", text.lower())
    return {tuple(w[k:k + n]) for k in range(len(w) - n + 1)}


async def make_queries() -> dict:
    tz = ZoneInfo(env("SERVER_TZ", "UTC"))
    today = datetime.now(tz).strftime("%Y-%m-%d")
    async with await psycopg.AsyncConnection.connect(env("ANALYSIS_DATABASE_URL")) as conn, \
            LLM(env("LLM_ENDPOINT"), env("LLM_MODEL", "Qwen4-35B-A3B"), concurrency=4) as llm:
        items = await sample(conn)

        async def one(it):
            ms = await members(conn, it["conversation"])
            step = max(1, len(ms) // EXCERPT)
            shown = ms[::step][:EXCERPT]
            people = sorted({m[1] for m in ms})
            out = await llm.json(QUERY_PROMPT.format(date=ms[0][2].astimezone(tz).strftime("%Y-%m-%d"), today=today,
                                                     people=", ".join(people[:8]),
                                                     lines="\n".join(f"{m[1]}: {m[3][:300]}" for m in shown)),
                                 QUERY_SCHEMA, think=False, max_tokens=800, temperature=0.4)
            if not isinstance(out, dict):
                return None
            text = " ".join(m[3] for m in ms)
            leak = bool(ngrams(out["gist"]) & ngrams(text))
            return it | {"queries": out, "gist_leaks": leak}

        done = [x for x in await asyncio.gather(*map(one, items)) if x]
        save("queries.json", {"seed": SEED, "model": llm.model, "made": today, "items": done,
                              "usage": llm.usage.as_dict()})
    return {"items": len(done), "gist_leaks": sum(x["gist_leaks"] for x in done)}


class BM25:
    def __init__(self, docs: dict[int, list[str]], k1: float = 1.2, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs = docs
        self.len = {d: len(t) for d, t in docs.items()}
        self.avg = sum(self.len.values()) / max(len(docs), 1)
        self.tf = {d: Counter(t) for d, t in docs.items()}
        df = Counter(w for t in docs.values() for w in set(t))
        n = len(docs)
        self.idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}
        self.post: dict[str, list[int]] = defaultdict(list)
        for d, t in docs.items():
            for w in set(t):
                self.post[w].append(d)

    def search(self, query: list[str], limit: int = 100) -> list[tuple[int, float]]:
        score: Counter = Counter()
        for w in set(query):
            for d in self.post.get(w, ()):
                tf = self.tf[d][w]
                score[d] += self.idf[w] * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * self.len[d] / self.avg))
        return score.most_common(limit)


def tokens(text: str) -> list[str]:
    return [t for t in L.terms(text) if " " not in t]


def by_conversation(hits: list[tuple[int, float]], conv_of: dict[int, int], agg: str = "max") -> list[int]:
    scores: dict[int, list[float]] = defaultdict(list)
    for mid, s in hits:
        if mid in conv_of:
            scores[conv_of[mid]].append(s)
    f = (lambda v: max(v)) if agg == "max" else (lambda v: sum(sorted(v, reverse=True)[:3]))
    return sorted(scores, key=lambda c: -f(scores[c]))


def rrf(*rankings: list[int]) -> list[int]:
    s: Counter = Counter()
    for r in rankings:
        for k, c in enumerate(r):
            s[c] += 1 / (RRF_K + k + 1)
    return [c for c, _ in s.most_common()]


def wanted_ids(xs: list) -> list[int]:
    """Message ids from ids or Discord jump links (the last number in the link is the message)."""
    out = []
    for x in xs:
        m = re.findall(r"\d+", str(x))
        if m:
            out.append(int(m[-1]))
    return out


async def score(real: bool = False) -> dict:
    """Every system on every query. real: the admins' own queries from real_queries.json instead of the synthetic
    set, each [{"query", "asked": "YYYY-MM-DD", "wanted": [message ids or jump links], "observed": what /recall
    showed, "verdict": "found" | "partly" | "missed"}]; a query counts as found by a system when any conversation
    holding a wanted message is ranked."""
    tz = ZoneInfo(env("SERVER_TZ", "UTC"))
    if real:
        reals = json.loads(private("real_queries.json").read_text())
        q = {"made": max(r["asked"] for r in reals), "items": [
            {"conversation": None, "wanted": wanted_ids(r["wanted"]), "bucket": "real", "gist_leaks": False,
             "queries": {"real": r["query"]}, "asked": r["asked"], "verdict": r.get("verdict")} for r in reals]}
    else:
        q = json.loads(private("queries.json").read_text())
    today = q["made"]
    url, token = env("EMBED_LOCAL_URL", "http://127.0.0.1:8460"), env("EMBED_TOKEN")
    async with await psycopg.AsyncConnection.connect(env("ANALYSIS_DATABASE_URL")) as conn, \
            LLM(env("LLM_ENDPOINT"), env("LLM_MODEL", "Qwen4-35B-A3B"), concurrency=4) as llm:
        rows = await (await conn.execute(
            "SELECT a.message_id, a.conversation_id, m.author_id, m.created_at, COALESCE(m.content, '')"
            " FROM analysis.assignments a JOIN v_messages m ON m.id = a.message_id"
            " JOIN analysis.conversations c ON c.id = a.conversation_id AND c.status = 'active'")).fetchall()
        names = dict(await (await conn.execute("SELECT id, display_name FROM v_members")).fetchall())
        conv_of = {r[0]: r[1] for r in rows}
        people: dict[int, set] = defaultdict(set)
        span: dict[int, list] = {}
        for mid, cid, author, at, _ in rows:
            people[cid].add(names.get(author, "").lower())
            span.setdefault(cid, [at, at])
            span[cid][0], span[cid][1] = min(span[cid][0], at), max(span[cid][1], at)
        bm = BM25({r[0]: tokens(r[4]) for r in rows})
        cache_path = private("parsed.json")
        cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
        results = []
        for it in q["items"]:
            targets = {conv_of[m] for m in it.get("wanted", []) if m in conv_of} if real else {it["conversation"]}
            for kind, query in it["queries"].items():
                vec = await retried(R.embed_query, url, token, query)
                dense_hits = await retried(R.search, env("QDRANT_URL"), env("QDRANT_API_KEY"), vec, None, None, None)
                lex_hits = bm.search(tokens(query))
                dense = by_conversation(dense_hits, conv_of)
                dense3 = by_conversation(dense_hits, conv_of, "top3")
                lex = by_conversation(lex_hits, conv_of)
                hybrid = rrf(dense, lex)
                if query not in cache:
                    cache[query] = await llm.json(PARSE_PROMPT.format(
                        today=today, members=", ".join(sorted(names.values())), query=query), PARSE_SCHEMA,
                        think=False, max_tokens=300)
                parsed = cache[query]

                def constrained(ranking):
                    if not isinstance(parsed, dict):
                        return ranking
                    want = {p.lower() for p in parsed.get("people") or [] if isinstance(p, str)}
                    lo, hi = _day(parsed.get("after"), tz), _day(parsed.get("before"), tz)
                    keep = [c for c in ranking if want <= people[c] and (lo is None or span[c][1] >= lo)
                            and (hi is None or span[c][0] < hi + timedelta(days=1))]
                    return keep or ranking
                filtered = constrained(hybrid)
                dense_filtered = constrained(dense)
                asked = it.get("asked", today)
                parsed = rule_parse(query, sorted(names.values()), datetime.fromisoformat(asked).replace(tzinfo=tz))
                dense_rules = constrained(dense)
                first = lambda r: next((k + 1 for k, c in enumerate(r) if c in targets), None)   # noqa: E731
                ranks = {name: first(r)
                         for name, r in (("dense", dense), ("dense_top3", dense3), ("bm25", lex), ("hybrid", hybrid),
                                         ("hybrid_filtered", filtered), ("dense_filtered", dense_filtered),
                                         ("dense_rules", dense_rules))}
                results.append({"conversation": it["conversation"], "bucket": it["bucket"], "kind": kind,
                                "leak": kind == "gist" and it["gist_leaks"], "ranks": ranks,
                                "targets_in_graph": len(targets), "verdict": it.get("verdict")})
        save("parsed.json", cache)
        save("real_results.json" if real else "results.json", {"made": datetime.now(UTC).isoformat(),
                                                              "results": results, "usage": llm.usage.as_dict()})
    if real:     # few queries: per query ranks, no text
        return {f"real[{k}]": {"verdict": r["verdict"], "in_graph": r["targets_in_graph"], **r["ranks"]}
                for k, r in enumerate(results)}
    return metrics(results)


def rule_parse(query: str, members: list[str], today: datetime) -> dict:
    """The production parser (panoptibot.analysis.recall.hints), as the evaluation's constraint dict."""
    h = R.hints(query, members, today)
    return {"people": h.people, "after": h.after.date().isoformat() if h.after else None,
            "before": h.before.date().isoformat() if h.before else None}


async def retried(f, *args, attempts: int = 5):
    """The tailnet drops a connection now and then (it cost one scoring run): retry with backoff."""
    for k in range(attempts):
        try:
            out = f(*args)
            return await out if asyncio.iscoroutine(out) else out
        except (R.Unavailable, OSError):
            if k == attempts - 1:
                raise
            await asyncio.sleep(5 * 2 ** k)


def _day(s, tz):
    try:
        return datetime.fromisoformat(s).replace(tzinfo=tz) if s else None
    except ValueError:
        return None


def metrics(results: list[dict]) -> dict:
    out = {}
    systems = list(results[0]["ranks"]) if results else []
    for kind in ("gist", "fragment", "who_when", "all"):
        rs = [r for r in results if (kind == "all" or r["kind"] == kind) and not r["leak"]]
        for s in systems:
            ranks = [r["ranks"][s] for r in rs]
            out[f"{kind}.{s}"] = {
                "n": len(ranks),
                "r@1": round(sum(1 for x in ranks if x == 1) / max(len(ranks), 1), 3),
                f"r@{K}": round(sum(1 for x in ranks if x and x <= K) / max(len(ranks), 1), 3),
                "mrr": round(sum(1 / x for x in ranks if x) / max(len(ranks), 1), 3)}
    return out


def check() -> None:
    """Self-check of the pure parts (run: python run.py check)."""
    bm = BM25({1: ["soup", "is", "hot"], 2: ["soup", "soup", "cold"], 3: ["bread"]})
    assert [d for d, _ in bm.search(["soup", "cold"])][:1] == [2]
    assert rrf([1, 2], [2, 3])[0] == 2
    assert by_conversation([(10, 0.9), (11, 0.5), (12, 0.8)], {10: 1, 11: 2, 12: 2}, "top3") == [2, 1]
    m = metrics([{"kind": "gist", "leak": False, "ranks": {"dense": 1}}, {"kind": "gist", "leak": False,
                 "ranks": {"dense": None}}, {"kind": "gist", "leak": True, "ranks": {"dense": 1}}])
    assert m["gist.dense"] == {"n": 2, "r@1": 0.5, "r@4": 0.5, "mrr": 0.5}
    today = datetime(2026, 12, 27, tzinfo=UTC)
    got = rule_parse("that thing ann and bennett said in early December", ["ann", "bennett", "cyd"], today)
    assert got == {"people": ["ann", "bennett"], "after": "2026-12-01", "before": "2026-12-14"}, got
    got = rule_parse("benn ranting a couple of weeks ago", ["ann", "bennett", "cyd"], today)
    assert got == {"people": ["bennett"], "after": "2026-12-02", "before": "2026-12-23"}, got   # 2 weeks, plus or minus 1.5
    assert wanted_ids(["https://discord.com/channels/1/2/345", 678]) == [345, 678]
    print("ok")


def main() -> None:
    load_dotenv(env("ANALYSIS_ENV_FILE", ".env.analysis"))
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "check":
        check()
    elif cmd == "queries":
        print(json.dumps(asyncio.run(make_queries())))
    elif cmd in ("score", "real"):
        for k, v in asyncio.run(score(real=cmd == "real")).items():
            print(k, json.dumps(v))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
