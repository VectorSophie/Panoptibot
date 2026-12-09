import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from panoptibot.ops.heartbeat import read_beats
from panoptibot.ops.watchdog import evaluate, format_alert, post_webhook, transitions


QUERY_TIMEOUT = 20  # seconds for connect plus query; a hang counts as database unreachable


async def _read_beats(url: str):
    async with await psycopg.AsyncConnection.connect(url, connect_timeout=5) as conn:
        return await read_beats(conn)


async def _read(url: str):
    try:
        return await asyncio.wait_for(_read_beats(url), QUERY_TIMEOUT)
    except (psycopg.Error, OSError, TimeoutError):
        return None


def load_state(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        return set(json.loads(path.read_text()))
    except (ValueError, TypeError, OSError):
        print(f"state file {path.name} is unreadable, treating as empty state")
        return set()


def save_state(path: Path, failing: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(sorted(failing)))
    os.replace(tmp, path)


def main() -> None:
    load_dotenv(os.getenv("WATCHDOG_ENV_FILE", ".env.watchdog"))
    state_path = Path(
        os.getenv("WATCHDOG_STATE_PATH", "~/.local/state/panoptibot-watchdog.json")
    ).expanduser()
    previous = load_state(state_path)
    beats = asyncio.run(_read(os.environ["WATCHDOG_DATABASE_URL"]))
    new, recovered, still = transitions(evaluate(datetime.now(UTC), beats), previous)
    text = format_alert(new, recovered)
    if text:
        post_webhook(os.environ["WATCHDOG_WEBHOOK_URL"], text)  # raises: state not saved, retried next run
    save_state(state_path, still)
    print(f"failing={sorted(still)}")


if __name__ == "__main__":
    main()
