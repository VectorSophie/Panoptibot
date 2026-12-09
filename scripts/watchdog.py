import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from panoptibot.ops.heartbeat import read_beats
from panoptibot.ops.watchdog import evaluate, format_alert, post_webhook, transitions


async def _read(url: str):
    try:
        async with await psycopg.AsyncConnection.connect(url, connect_timeout=5) as conn:
            return await read_beats(conn)
    except (psycopg.Error, OSError):
        return None


def main() -> None:
    load_dotenv(os.getenv("WATCHDOG_ENV_FILE", ".env.watchdog"))
    state_path = Path(
        os.getenv("WATCHDOG_STATE_PATH", "~/.local/state/panoptibot-watchdog.json")
    ).expanduser()
    previous = set(json.loads(state_path.read_text())) if state_path.exists() else set()
    beats = asyncio.run(_read(os.environ["WATCHDOG_DATABASE_URL"]))
    new, recovered, still = transitions(evaluate(datetime.now(UTC), beats), previous)
    text = format_alert(new, recovered)
    if text:
        post_webhook(os.environ["WATCHDOG_WEBHOOK_URL"], text)  # raises: state not saved, retried next run
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(sorted(still)))
    print(f"failing={sorted(still)}")


if __name__ == "__main__":
    main()
