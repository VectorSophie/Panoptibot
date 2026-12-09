from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from panoptibot.bot.config import Settings
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.rate_limit import SlidingWindowRateLimiter
from panoptibot.db.database import Database
from panoptibot.scope.policy import Scope


@dataclass(slots=True)
class ServiceContainer:
    settings: Settings
    logger: JsonlLogger
    rate_limiter: SlidingWindowRateLimiter
    db: Database
    scope: Scope
    gate_open: bool = False
    force_verify: bool = False
    wake: asyncio.Event = field(default_factory=asyncio.Event)
