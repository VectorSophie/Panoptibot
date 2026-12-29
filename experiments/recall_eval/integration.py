"""The /recall reranking integration, measured through the code the bot would run (bounded; prints numbers only).

Each query goes the production way (query embedding, Qdrant search, grouping by active conversation) and then
through panoptibot.analysis.recall.rerank against a test instance of the GPU host's service started with
RERANK_SERVE=1 on another port, so the production service is untouched. The bot falls back to its own order on any
failure; these runs say how often, and at what cost.

  quality      every query set of rerank.py (the admins' real queries, the benchmark subset, the event queries):
               first wanted rank before and after, outcome and seconds per query
  load         the same 12 queries at 1, 2 and 4 at once: latency and how many fell back (the service takes 2)
  timeout      12 queries with a 2 second budget on the bot side: how fallback behaves when the model is slow
  unavailable  12 queries with the model unloaded: the service must answer at once and nothing may load
  checks       permissions (no token, wrong token), filters (date and channel filtered searches stay inside their
               filter, and reranking only permutes what the filter let through), fallback order (unchanged)
  busy         12 queries while this script keeps 8 synthetic generation requests running on the model: the
               service should decline at once ("model busy") instead of waiting out the budget
  recovery     the test service stopped and started again, Qdrant connections dropped by a local proxy (the
               search retries), and, with --unload, the model unloaded and loaded again (only when nothing else
               is using it)

Env: ANALYSIS_ENV_FILE, RECALL_EVAL_DIR, EMBED_LOCAL_URL, EMBED_TOKEN, QDRANT_URL, RERANK_URL (default
http://127.0.0.1:8461), LLM_ENDPOINT (to read llama-swap's running models).
"""
from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import time
import urllib.request
from collections import defaultdict

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis import recall as R            # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
from rerank import query_sets                          # noqa: E402
from run import private, retried, save                 # noqa: E402

URL = os.environ.get("RERANK_URL", "http://127.0.0.1:8461")
SYNTHETIC = "Count from 1 to 300 in words, one number per line."      # synthetic load, no server content
TOKEN = os.environ.get("EMBED_TOKEN", "")


def running() -> list[str]:
    swap = os.environ["LLM_ENDPOINT"].rsplit("/v1", 1)[0]
    with urllib.request.urlopen(f"{swap}/running", timeout=5) as r:
        return [f"{m['model']}:{m['state']}" for m in json.load(r)["running"]]


async def candidates(conn, q: str) -> list[dict]:
    vec = await retried(R.embed_query, os.environ.get("EMBED_LOCAL_URL", "http://127.0.0.1:8460"), TOKEN, q)
    hits = await retried(R.search, os.environ["QDRANT_URL"], os.environ.get("QDRANT_API_KEY", ""), vec,
                         None, None, None)        # the tailnet drops a connection now and then
    return await R.group(conn, hits, "conversation")


async def one(conn, q: str, wanted: set[int], timeout: float) -> dict:
    groups = await candidates(conn, q)
    t0 = time.monotonic()
    out, how = await R.rerank(URL, TOKEN, q, groups, timeout)
    first = lambda gs: next((k + 1 for k, g in enumerate(gs) if g["conversation"] in wanted), None)  # noqa: E731
    return {"before": first(groups), "after": first(out), "outcome": how, "seconds": round(time.monotonic() - t0, 2)}


def summary(rows: list[dict]) -> dict:
    secs = sorted(r["seconds"] for r in rows)
    out = {"n": len(rows), "p50": secs[len(secs) // 2] if secs else None,
           "p90": secs[int(len(secs) * 0.9)] if secs else None, "max": secs[-1] if secs else None,
           "outcomes": dict(sorted({o: sum(r["outcome"] == o for r in rows) for o in {r["outcome"] for r in rows}}
                                   .items()))}
    if rows and "before" in rows[0]:
        r4 = lambda k: round(sum(1 for r in rows if r[k] and r[k] <= R.RESULTS) / len(rows), 3)   # noqa: E731
        mrr = lambda k: round(sum(1 / r[k] for r in rows if r[k]) / len(rows), 3)                 # noqa: E731
        out |= {"r@4_before": r4("before"), "r@4_after": r4("after"), "mrr_before": mrr("before"),
                "mrr_after": mrr("after")}
    return out


async def checks(conn, sets) -> dict:
    import aiohttp
    from datetime import timedelta
    out: dict = {}
    async with aiohttp.ClientSession() as s:
        for name, head in (("no_token", {}), ("wrong_token", {"Authorization": "Bearer wrong"})):
            async with s.post(f"{URL}/rerank", json={"query": "q", "candidates": []}, headers=head) as r:
                out[name] = r.status
    vec_of = lambda q: retried(R.embed_query, os.environ.get("EMBED_LOCAL_URL", "http://127.0.0.1:8460"), TOKEN, q)  # noqa: E731
    qurl, qkey = os.environ["QDRANT_URL"], os.environ.get("QDRANT_API_KEY", "")
    inside = permuted = same_fallback = total = 0
    for _, q, _, _ in [x for x in sets if x[0] == "real"] + sets[::40][:6]:
        vec = await vec_of(q)
        hits = await retried(R.search, qurl, qkey, vec, None, None, None)
        top = await R.group(conn, hits[:10], "conversation")
        if not top:
            continue
        cid = (await (await conn.execute("SELECT channel_id, created_at FROM v_messages WHERE id = %s",
                                         (top[0]["hits"][0],))).fetchone())
        containers = await R.containers_of(conn, cid[0])
        since, until = cid[1] - timedelta(days=10), cid[1] + timedelta(days=10)
        fh = await retried(R.search, qurl, qkey, vec, containers, since, until)
        rows = await (await conn.execute("SELECT id, channel_id, created_at FROM v_messages WHERE id = ANY(%s)",
                                         ([i for i, _ in fh],))).fetchall()
        allowed = set(containers)
        inside += all(since <= at < until and ch in allowed for _, ch, at in rows)
        groups = await R.group(conn, fh, "conversation")
        out_groups, how = await R.rerank(URL, TOKEN, q, groups, 25)
        key = lambda gs: sorted(g["conversation"] for g in gs)    # noqa: E731
        permuted += key(out_groups) == key(groups) and len(out_groups) == len(groups)
        fb, _ = await R.rerank("http://127.0.0.1:9", TOKEN, q, groups, 2)
        same_fallback += fb == groups
        total += 1
    out |= {"filtered_queries": total, "hits_inside_filter": inside, "rerank_only_permutes": permuted,
            "fallback_keeps_order": same_fallback, "containers_note": "channel plus its threads"}
    return out


async def synthetic_load(stop: asyncio.Event, n: int = 8) -> int:
    import aiohttp
    done = 0
    endpoint, model = os.environ["LLM_ENDPOINT"], os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")

    async def worker():
        nonlocal done
        async with aiohttp.ClientSession() as s:
            while not stop.is_set():
                async with s.post(f"{endpoint}/chat/completions", json={
                        "model": model, "messages": [{"role": "user", "content": SYNTHETIC}], "max_tokens": 1500,
                        "chat_template_kwargs": {"enable_thinking": False}}) as r:
                    await r.read()
                    done += 1
    tasks = [asyncio.create_task(worker()) for _ in range(n)]
    await stop.wait()
    for t in tasks:
        t.cancel()
    return done


async def dropping_proxy(target: str, drops: int) -> tuple[str, asyncio.AbstractServer, dict]:
    """A local TCP proxy to Qdrant that closes the first `drops` connections at once (a refused or reset
    connection, as the tailnet sometimes does), then forwards."""
    from urllib.parse import urlparse
    u = urlparse(target)
    state = {"dropped": 0, "forwarded": 0}

    async def pipe(r, w):
        try:
            while data := await r.read(65536):
                w.write(data)
                await w.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            w.close()

    async def handle(r, w):
        if state["dropped"] < drops:
            state["dropped"] += 1
            w.transport.abort()
            return
        state["forwarded"] += 1
        ur, uw = await asyncio.open_connection(u.hostname, u.port or 80)
        await asyncio.gather(pipe(r, uw), pipe(ur, w))
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", server, state


async def main(mode: str) -> None:
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        _, sets = await query_sets(conn)
        sample = [s for s in sets if s[0] == "real"] + [s for s in sets if s[0] != "real"][::25][:10]
        result: dict = {"mode": mode, "models_running_before": running()}
        if mode == "quality":
            rows = defaultdict(list)
            for k in range(0, len(sets), 2):                       # two at once: the service's own limit
                for (name, *_), r in zip(sets[k:k + 2], await asyncio.gather(
                        *(one(conn, q, w, 25) for _, q, w, _ in sets[k:k + 2]))):
                    rows[name].append(r)
            result["sets"] = {n: summary(rs) for n, rs in rows.items()}
            result["real_ranks"] = [(r["before"], r["after"]) for r in rows["real"]]
            result["rows"] = {n: [(r["before"], r["after"], r["outcome"]) for r in rs] for n, rs in rows.items()}
        elif mode == "load":
            result["levels"] = {}
            for level in (1, 2, 4):
                rows = []
                for k in range(0, len(sample), level):
                    rows += await asyncio.gather(*(one(conn, q, w, 25) for _, q, w, _ in sample[k:k + level]))
                result["levels"][level] = summary(rows)
        elif mode == "checks":
            result["checks"] = await checks(conn, sets)
        elif mode == "busy":
            stop = asyncio.Event()
            load = asyncio.create_task(synthetic_load(stop))
            await asyncio.sleep(5)
            result["summary"] = summary([await one(conn, q, w, 25) for _, q, w, _ in sample])
            stop.set()
            result["synthetic_requests_finished"] = await load
        elif mode == "recovery":
            result["steps"] = steps = {}
            q, w = sample[0][1], sample[0][2]
            steps["before"] = (await one(conn, q, w, 25))["outcome"]
            pid = int(open(os.environ["RERANK_PIDFILE"]).read())
            os.kill(pid, 15)
            await asyncio.sleep(2)
            r = await one(conn, q, w, 25)
            steps["service_stopped"] = [r["outcome"], r["seconds"]]
            os.system(os.environ["RERANK_START"])          # starts the test instance again, writes the pid file
            for _ in range(30):
                await asyncio.sleep(1)
                r = await one(conn, q, w, 25)
                if r["outcome"] == "reranked":
                    break
            steps["service_restarted"] = [r["outcome"], r["seconds"]]
            real_qdrant = os.environ["QDRANT_URL"]
            for drops in (1, 2, 3):
                url, server, state = await dropping_proxy(real_qdrant, drops)
                os.environ["QDRANT_URL"] = url
                stats: dict = {}
                vec = await retried(R.embed_query, os.environ.get("EMBED_LOCAL_URL", "http://127.0.0.1:8460"), TOKEN, q)
                try:
                    await asyncio.to_thread(R.search, url, os.environ.get("QDRANT_API_KEY", ""), vec, None, None,
                                            None, stats)
                    steps[f"qdrant_drops_{drops}"] = ["ok", stats["search_tries"]]
                except R.Unavailable as exc:
                    steps[f"qdrant_drops_{drops}"] = [f"unavailable: {exc}", stats["search_tries"]]
                server.close()
                os.environ["QDRANT_URL"] = real_qdrant
            if "--unload" in sys.argv:
                from panoptibot.analysis import rerank as RK
                load = RK.model_load(os.environ.get("RERANK_METRICS_URL", "http://127.0.0.1:8014/metrics"))
                if load is None or sum(load) > 0:
                    steps["unload"] = f"skipped: model in use or unreadable ({load})"
                else:
                    swap = os.environ["LLM_ENDPOINT"].rsplit("/v1", 1)[0]
                    model = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")
                    urllib.request.urlopen(urllib.request.Request(f"{swap}/api/models/unload/{model}", method="POST"),
                                           timeout=120).read()
                    r = await one(conn, q, w, 25)
                    steps["model_unloaded"] = [r["outcome"], r["seconds"], running()]
                    body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Say ok."}],
                                       "max_tokens": 5}).encode()      # loads it, as any other job would
                    urllib.request.urlopen(urllib.request.Request(
                        f"{os.environ['LLM_ENDPOINT']}/chat/completions", data=body,
                        headers={"Content-Type": "application/json"}), timeout=1800).read()
                    r = await one(conn, q, w, 25)
                    steps["model_loaded_again"] = [r["outcome"], r["seconds"]]
        elif mode in ("timeout", "unavailable"):
            budget = 2 if mode == "timeout" else 25
            result["summary"] = summary([await one(conn, q, w, budget) for _, q, w, _ in sample])
        result["models_running_after"] = running()
    save(f"integration_{mode}.json", result)
    print(json.dumps(result))


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("quality", "load", "timeout", "unavailable", "checks", "busy",
                                                "recovery"):
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1]))
