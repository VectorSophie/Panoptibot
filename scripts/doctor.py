import asyncio

from panoptibot.bot.config import load_settings
from panoptibot.bot.doctor import check_database, check_scope, check_writable_directory


def main() -> None:
    try:
        settings = load_settings(require_discord=False)
    except Exception as exc:
        print(f"settings: FAILED {exc}")
        raise SystemExit(1)
    results = [
        check_writable_directory("logs_dir", settings.logs_dir),
        check_scope(settings.scope_path),
        asyncio.run(check_database(settings.database_url)),
    ]
    for result in results:
        print(f"{result.name}: {'ok' if result.ok else 'FAILED'} {result.detail}")
    if not all(result.ok for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
