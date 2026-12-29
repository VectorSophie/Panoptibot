"""JSON-schema (and plain text) chat completions against the GPU host's local llama-swap endpoint (OpenAI-compatible).
Thinking output is discarded on receipt; only the final JSON is returned. Nothing is logged."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import aiohttp

BACKOFF = (5, 15, 30, 60, 120, 240)   # connection errors and 502/503, as in the spike
BUSY_PATIENCE = 3600.0                 # 429 (llama-swap at its per-model limit): keep waiting up to an hour
BUSY_MAX_WAIT = 60.0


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

    async def json(self, prompt: str, schema: dict, *, think: bool, max_tokens: int, temperature: float = 0.0,
                   info: dict | None = None) -> dict | None:
        """One call; returns the parsed object, or None when the output is not valid JSON. Connection errors and
        502/503 are retried with the spike's backoff; 429 (the endpoint busy with other work) is waited out for up to
        BUSY_PATIENCE seconds. `info`, when given, receives the finish reason and token counts (never text).

        Prose inside a JSON string is fragile under constrained decoding: a plain double quote the model meant as a
        quotation mark ends the string, and the rest of the text is silently lost. Ask for prose with `text`."""
        content = await self._call(prompt, think, max_tokens, temperature, info,
                                   {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}})
        try:
            out = json.loads(content)
        except json.JSONDecodeError:
            return None
        return out if isinstance(out, dict) else None

    async def text(self, prompt: str, *, think: bool, max_tokens: int, temperature: float = 0.0,
                   info: dict | None = None) -> str:
        """One unconstrained call; returns the reply text ('' when there is none). Retries as `json`."""
        return await self._call(prompt, think, max_tokens, temperature, info, None)

    async def _call(self, prompt: str, think: bool, max_tokens: int, temperature: float, info: dict | None,
                    response_format: dict | None) -> str:
        assert self._session is not None and self._sem is not None
        body = {
            "model": self.model, "messages": [{"role": "user", "content": prompt}], "temperature": temperature,
            "max_tokens": max_tokens, "chat_template_kwargs": {"enable_thinking": think},
        }
        if response_format:
            body["response_format"] = response_format
        loop = asyncio.get_running_loop()
        failures, busy_waited = 0, 0.0
        while True:
            try:
                async with self._sem:
                    started = loop.time()
                    async with self._session.post(f"{self.endpoint}/chat/completions", json=body) as r:
                        if r.status == 429 and busy_waited < BUSY_PATIENCE:
                            busy = True
                        else:
                            busy = False
                            r.raise_for_status()
                            data = await r.json()
                    self.usage.seconds += loop.time() - started
                if not busy:
                    break
                # the endpoint is at its concurrency limit (shared with other users): wait, without giving up early
                wait = min(BUSY_MAX_WAIT, 5 * 2 ** min(failures, 4))
                busy_waited += wait
            except (aiohttp.ClientConnectionError, asyncio.TimeoutError, aiohttp.ClientResponseError) as exc:
                transient = not isinstance(exc, aiohttp.ClientResponseError) or exc.status in (502, 503)
                if not transient or failures >= len(BACKOFF):
                    raise
                wait = BACKOFF[failures]
            failures += 1
            self.usage.retries += 1
            await asyncio.sleep(wait)
        self.usage.calls += 1
        usage = data.get("usage") or {}
        self.usage.prompt_tokens += int(usage.get("prompt_tokens", 0))
        self.usage.completion_tokens += int(usage.get("completion_tokens", 0))
        if info is not None:
            info.update(finish=data["choices"][0].get("finish_reason"),
                        completion_tokens=int(usage.get("completion_tokens", 0)))
        return (data["choices"][0]["message"].get("content") or "").strip()  # reasoning_content is dropped
