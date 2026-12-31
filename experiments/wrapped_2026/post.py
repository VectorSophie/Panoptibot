"""Post a built Wrapped edition to the admin channel, as the bot, for review in Discord itself.

  python experiments/wrapped_2026/post.py <edition dir> [--env /opt/panoptibot/.env] [--dry-run]

Reads messages.json and charts/ from the edition directory (copied from the GPU host) and posts each message with
its charts to ADMIN_CHANNEL_ID, the only channel this script can address. Pings are switched off for every message
(allowed_mentions parse: []), and a first line says it is an admin preview. Prints counts only.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import aiohttp
from dotenv import dotenv_values

API = "https://discord.com/api/v10"
HEADER = "-# Admin preview of the 2026 Wrapped{state}. Not posted anywhere else."


async def send(session, url: str, text: str, files: list[Path]) -> None:
    payload = {"content": text, "allowed_mentions": {"parse": []},
               "attachments": [{"id": k, "filename": f.name} for k, f in enumerate(files)]}
    for _ in range(5):
        form = aiohttp.FormData()
        form.add_field("payload_json", json.dumps(payload), content_type="application/json")
        for k, f in enumerate(files):
            form.add_field(f"files[{k}]", f.read_bytes(), filename=f.name, content_type="image/png")
        async with session.post(url, data=form) as r:
            if r.status == 429:
                await asyncio.sleep(float((await r.json()).get("retry_after", 2)) + 0.5)
                continue
            if r.status >= 300:
                raise SystemExit(f"Discord answered {r.status}; stopped")
            return
    raise SystemExit("rate limited five times; stopped")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("edition", type=Path)
    ap.add_argument("--env", default="/opt/panoptibot/.env")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    env = dotenv_values(a.env)
    msgs = json.loads((a.edition / "messages.json").read_text())
    provisional = "Provisional" in msgs[0]["text"]
    msgs[0]["text"] = HEADER.format(state=" (provisional)" if provisional else "") + "\n" + msgs[0]["text"]
    files = [[a.edition / "charts" / n for n in m["attach"]] for m in msgs]
    missing = [f for fs in files for f in fs if not f.exists()]
    if missing or any(len(m["text"]) > 2000 for m in msgs):
        raise SystemExit(f"{len(missing)} charts missing or a message over 2000 characters; nothing posted")
    print(json.dumps({"messages": len(msgs), "charts": sum(map(len, files)), "provisional": provisional,
                      "dry_run": a.dry_run}))
    if a.dry_run:
        return
    url = f"{API}/channels/{int(env['ADMIN_CHANNEL_ID'])}/messages"
    headers = {"Authorization": f"Bot {env['DISCORD_TOKEN']}", "User-Agent": "DiscordBot (panoptibot, 2.0)"}
    async with aiohttp.ClientSession(headers=headers) as session:
        for m, fs in zip(msgs, files):
            await send(session, url, m["text"], fs)
            await asyncio.sleep(1.2)
    print(json.dumps({"posted": len(msgs)}))


if __name__ == "__main__":
    asyncio.run(main())
