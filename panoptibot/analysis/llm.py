"""JSON-schema chat completions against the GPU host's local llama-swap endpoint (OpenAI-compatible).
Thinking output is discarded on receipt; only the final JSON is returned. Nothing is logged."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import aiohttp

BACKOFF = (5, 15, 30, 60, 120, 240)


@dataclass(slots=True)
class Usage:
    calls: int = 0
    retries: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {"calls": self.calls, "retries": self.retries, "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens, "llm_seconds": round(self.seconds, 1)}


@dataclass(slots=True)
class LLM:
    endpoint: str          # e.g. http://<llama-swap>/v1
    model: str
    concurrency: int = 4
    timeout: float = 900.0
    usage: Usage = field(default_factory=Usage)
    _sem: asyncio.Semaphore | None = None
    _session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> "LLM":
        self._sem = asyncio.Semaphore(self.concurrency)
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout))
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._session is not None
        await self._session.close()

    async def json(self, prompt: str, schema: dict, *, think: bool, max_tokens: int, temperature: float = 0.0) -> dict | None:
        """One call; returns the parsed object, or None when the output is not valid JSON. Rate limits and connection
        errors are retried with backoff, as in the spike."""
        assert self._session is not None and self._sem is not None
        body = {
            "model": self.model, "messages": [{"role": "user", "content": prompt}], "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}},
            "chat_template_kwargs": {"enable_thinking": think},
        }
        loop = asyncio.get_running_loop()
        for attempt, wait in enumerate((*BACKOFF, None)):
            try:
                async with self._sem:
                    started = loop.time()
                    async with self._session.post(f"{self.endpoint}/chat/completions", json=body) as r:
                        if r.status in (429, 502, 503) and wait is not None:
                            raise aiohttp.ClientResponseError(r.request_info, (), status=r.status)
                        r.raise_for_status()
                        data = await r.json()
                    self.usage.seconds += loop.time() - started
                break
            except (aiohttp.ClientConnectionError, aiohttp.ClientResponseError, asyncio.TimeoutError) as exc:
                if wait is None or (isinstance(exc, aiohttp.ClientResponseError) and exc.status not in (429, 502, 503)):
                    raise
                self.usage.retries += 1
                await asyncio.sleep(wait)
        self.usage.calls += 1
        usage = data.get("usage") or {}
        self.usage.prompt_tokens += int(usage.get("prompt_tokens", 0))
        self.usage.completion_tokens += int(usage.get("completion_tokens", 0))
        content = (data["choices"][0]["message"].get("content") or "").strip()  # reasoning_content is dropped
        try:
            out = json.loads(content)
        except json.JSONDecodeError:
            return None
        return out if isinstance(out, dict) else None
