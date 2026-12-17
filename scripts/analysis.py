"""panoptibot-analysis: the analysis pipeline on the GPU host (spec 2).

  panoptibot-analysis check     the role's privileges and Qdrant, from this host
  panoptibot-analysis nightly   one nightly run (stage 1: records an empty run)

Env (ANALYSIS_ENV_FILE, default .env.analysis): ANALYSIS_DATABASE_URL, QDRANT_URL, QDRANT_API_KEY.
Prints counts and ids only.
"""
import asyncio
import os
import sys
import urllib.request

import psycopg
from dotenv import load_dotenv

from panoptibot.analysis.store import begin_run, finish_run

PIPELINE_STAGES: list[str] = []  # stage 2 adds assignment, embedding, assembly, subtopics, titles


async def nightly(url: str) -> int:
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        run_id = await begin_run(conn, "nightly", config={"stages": PIPELINE_STAGES})
        await finish_run(conn, run_id, ok=True, counts={"messages": 0})
    return run_id


async def check(url: str, qdrant_url: str, qdrant_key: str) -> list[tuple[str, bool]]:
    results: list[tuple[str, bool]] = []
    async with await psycopg.AsyncConnection.connect(url, autocommit=True, connect_timeout=10) as conn:
        await conn.execute("SELECT 1 FROM v_messages LIMIT 1")
        results.append(("reads v_messages", True))
        await conn.execute("SELECT 1 FROM analysis.runs LIMIT 1")
        results.append(("reads analysis", True))
        try:
            await conn.execute("SELECT 1 FROM messages LIMIT 1")
            results.append(("cannot read raw messages", False))
        except psycopg.errors.InsufficientPrivilege:
            results.append(("cannot read raw messages", True))
    request = urllib.request.Request(f"{qdrant_url}/readyz", headers={"api-key": qdrant_key})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            results.append(("qdrant ready", response.status == 200))
    except OSError:
        results.append(("qdrant ready", False))
    return results


def main() -> None:
    load_dotenv(os.getenv("ANALYSIS_ENV_FILE", ".env.analysis"))
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    url = os.environ.get("ANALYSIS_DATABASE_URL", "")
    if command not in ("check", "nightly") or not url:
        sys.exit(__doc__)
    if command == "nightly":
        print(f"run={asyncio.run(nightly(url))} status=ok")
        return
    results = asyncio.run(check(url, os.getenv("QDRANT_URL", "http://127.0.0.1:6333"), os.getenv("QDRANT_API_KEY", "")))
    for name, ok in results:
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    sys.exit(0 if all(ok for _, ok in results) else 1)


if __name__ == "__main__":
    main()
