from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os

from dotenv import load_dotenv

ANALYSIS_WINDOW_DAYS = 30
RECENT_WINDOW_DAYS = 7


@dataclass(slots=True)
class Settings:
    discord_token: str
    admin_channel_id: int
    database_url: str
    qdrant_url: str
    qdrant_api_key: str
    scope_path: Path
    server_tz: str
    logs_dir: Path
    log_retention_days: int
    command_rate_limit_count: int
    command_rate_limit_window: int
    embed_url: str = ""      # /recall: the GPU host's query embedding endpoint (spec 2, section 8)
    embed_token: str = ""
    recall_rerank: bool = False   # experimental contextual reranking through the embedding service; off by default
    recall_rerank_timeout: float = 25.0


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def load_settings(*, require_discord: bool = True) -> Settings:
    load_dotenv()
    project_root = Path(__file__).resolve().parents[2]
    data_dir = Path(os.getenv("PANOPTIBOT_HOME", str(project_root))).expanduser().resolve()
    logs_dir = Path(os.getenv("LOGS_DIR", str(data_dir / "logs"))).expanduser().resolve()
    settings = Settings(
        discord_token=_required("DISCORD_TOKEN") if require_discord else os.getenv("DISCORD_TOKEN", ""),
        admin_channel_id=int(_required("ADMIN_CHANNEL_ID"))
        if require_discord
        else int(os.getenv("ADMIN_CHANNEL_ID") or 0),
        database_url=_required("DATABASE_URL"),
        qdrant_url=os.getenv("QDRANT_URL", "http://127.0.0.1:6333"),
        qdrant_api_key=os.getenv("QDRANT_API_KEY", ""),
        scope_path=Path(os.getenv("SCOPE_PATH", str(project_root / "scope.toml"))).expanduser().resolve(),
        server_tz=os.getenv("SERVER_TZ", "Asia/Seoul"),
        logs_dir=logs_dir,
        log_retention_days=int(os.getenv("LOG_RETENTION_DAYS", "30")),
        command_rate_limit_count=int(os.getenv("COMMAND_RATE_LIMIT_COUNT", "4")),
        command_rate_limit_window=int(os.getenv("COMMAND_RATE_LIMIT_WINDOW", "60")),
        embed_url=os.getenv("EMBED_URL", ""),
        recall_rerank=os.getenv("RECALL_RERANK", "") == "1",
        recall_rerank_timeout=float(os.getenv("RECALL_RERANK_TIMEOUT", "25")),
        embed_token=os.getenv("EMBED_TOKEN", ""),
    )
    (settings.logs_dir / "errors").mkdir(parents=True, exist_ok=True)
    return settings
