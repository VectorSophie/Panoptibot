import asyncio
import os

import psycopg

from panoptibot.bot.config import load_settings
from panoptibot.db.migrate import apply_migrations
from panoptibot.db.roles import ensure_analysis_role, ensure_ml_role


async def _run() -> None:
    settings = load_settings(require_discord=False)
    async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
        print(f"applied_migrations={await apply_migrations(conn)}")
        password = os.getenv("ML_DB_PASSWORD")
        if password:
            await ensure_ml_role(conn, password)
            print("ml_role=ok")
        else:
            print("ml_role=skipped (ML_DB_PASSWORD not set)")
        password = os.getenv("ANALYSIS_DB_PASSWORD")
        if password:
            await ensure_analysis_role(conn, password)
            print("analysis_role=ok")
        else:
            print("analysis_role=skipped (ANALYSIS_DB_PASSWORD not set)")


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
