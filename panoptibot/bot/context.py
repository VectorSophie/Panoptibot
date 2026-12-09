from __future__ import annotations

from dataclasses import dataclass

from panoptibot.bot.config import Settings
from panoptibot.bot.logger import JsonlLogger
from panoptibot.bot.rate_limit import SlidingWindowRateLimiter


@dataclass(slots=True)
class ServiceContainer:
    settings: Settings
    logger: JsonlLogger
    rate_limiter: SlidingWindowRateLimiter
