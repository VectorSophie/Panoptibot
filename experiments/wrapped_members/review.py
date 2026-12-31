"""Private review copies of individual Wrapped: every member's latest week, month and year, in every theme.

The first rollout step in docs/architecture.md ("Planned: individual Wrapped"): nothing is stored in the database
and nothing is posted. Runs on the GPU host; prints counts only.

  ANALYSIS_ENV_FILE=.env.analysis WRAPPED_MEMBERS_DIR=<private dir> python experiments/wrapped_members/review.py \
      [--now 2027-01-01T00:10+09:00] [--periods week,month,year] [--no-screen] [--themes all|amber-dark]

Writes, all 0600 in WRAPPED_MEMBERS_DIR: rows.json (the rows as the nightly step would store them: numbers and
ids), screens.json and known.json (model caches), img/<period>-<member>-<palette>-<mode>.png and index.html, the
review page (member names, quotes and images: private). Quotes pass the Observer's screen with their neighbours;
with --no-screen every quote is left out. The model is loaded through llama-swap only when something needs reading,
and unloaded afterwards if this run loaded it.
"""
from __future__ import annotations

import argparse
import asyncio
import html
import io
import json
import os
import sys
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from panoptibot.observer import facts as F          # noqa: E402
from panoptibot.observer import findings as FD      # noqa: E402
from panoptibot.wrapped import build as B           # noqa: E402

TZ = ZoneInfo(os.environ.get("SERVER_TZ", "Asia/Seoul"))


def write(path: Path, data: bytes | str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data.encode() if isinstance(data, str) else data)


def fetch(url: str, path: Path) -> bytes | None:
    if path.exists():
        return path.read_bytes() or None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "panoptibot-wrapped"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = r.read() if r.headers.get_content_type().startswith("image/") else b""
    except OSError:
        data = b""
    write(path, data)
    return data or None


class Look:
    """What the renderer reads live: names, message text (from v_messages, already loaded), emoji and stickers."""
    def __init__(self, h: F.History, assets: Path):
        self.h, self.assets = h, assets

    def name(self, member_id: int) -> str:
        return self.h.names.get(member_id) or "someone"

    def text(self, message_id: int) -> str | None:
        m = self.h.by_id.get(message_id)
        return m.text if m and m.text.strip() else None

    def _img(self, data: bytes | None):
        from PIL import Image
        try:
            return Image.open(io.BytesIO(data)).convert("RGBA") if data else None
        except OSError:
            return None

    def emoji(self, emoji_id: int, animated: bool = False):
        return self._img(fetch(f"https://cdn.discordapp.com/emojis/{emoji_id}.png?size=96", self.assets / f"e{emoji_id}.png"))

    def sticker(self, sticker_id: int):
        return self._img(fetch(f"https://media.discordapp.net/stickers/{sticker_id}.png?size=160",
                               self.assets / f"s{sticker_id}.png"))


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--now")
    ap.add_argument("--periods", default="week,month,year")
    ap.add_argument("--no-screen", action="store_true")
    ap.add_argument("--themes", default="all")
    a = ap.parse_args()
    import psycopg
    from dotenv import load_dotenv
    load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))
    out = Path(os.environ["WRAPPED_MEMBERS_DIR"]).expanduser()
    for d in (out, out / "img", out / "assets"):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    now = datetime.fromisoformat(a.now) if a.now else datetime.now(UTC)
    periods = {p: B.latest(p, now, TZ) for p in a.periods.split(",")}
    t0 = time.monotonic()
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn:
        h = await F.load(conn, TZ)
        since = min(s for s, _ in periods.values())
        stickers = {r[0]: list(r[1]) for r in await (await conn.execute(
            "SELECT id, sticker_ids FROM v_messages WHERE created_at >= %s AND cardinality(sticker_ids) > 0",
            (datetime(since.year, since.month, since.day, tzinfo=TZ) - timedelta(days=1),))).fetchall()}
    info = {"load_s": round(time.monotonic() - t0, 1), "periods": {p: [s.isoformat(), e.isoformat()] for p, (s, e) in periods.items()}}
    to = FD.responding_to(h)

    kpath, spath = out / "known.json", out / "screens.json"
    known = {}
    for seed in (Path(os.environ.get("OBSERVER_DIR", "/nonexistent")) / "lore_known.json", kpath):
        if seed.exists():
            known |= json.loads(seed.read_text())
    cache = json.loads(spath.read_text()) if spath.exists() else {}
    missing = sorted({t for p, (s, e) in periods.items() if p in B.EXPRESSION
                      for t in B.expression_candidates(h, p, s, e)} - set(known))
    built = {p: B.build(h, stickers, p, s, e, known, to) for p, (s, e) in periods.items()}
    cands = [c for _, cs in built.values() for c in cs]
    todo = [c for c in cands if B.fingerprint(c) not in cache]
    info |= {"terms_to_read": 0 if a.no_screen else len(missing), "candidates": len(cands), "cached": len(cands) - len(todo)}
    if not a.no_screen and (missing or todo):
        from panoptibot.analysis.llm import LLM
        from panoptibot.observer import lore_report as LR
        from scripts.analysis import model_loaded, unload
        name = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")
        before = model_loaded(name)
        llm = LLM(os.environ["LLM_ENDPOINT"], name, concurrency=int(os.environ.get("LLM_CONCURRENCY", "8")))
        try:
            async with llm:
                if missing:
                    known |= await LR.classify(llm, missing)
                    write(kpath, json.dumps(known))
                    built = {p: B.build(h, stickers, p, s, e, known, to) for p, (s, e) in periods.items()}
                    cands = [c for _, cs in built.values() for c in cs]
                info["screened"] = await B.screen(llm, h, cands, cache)
                write(spath, json.dumps(cache))
        finally:
            if not before and llm.usage.calls:
                unload(name)
        info |= {"model": name, "usage": llm.usage.as_dict()}
    for c in cands:
        c.screen = cache.get(B.fingerprint(c))
    rows = {p: B.apply(r, cs, h) for p, (r, cs) in built.items()}
    info["usable"] = sum(B.usable(c) for c in cands)
    info["rows"] = {p: len(r) for p, r in rows.items()}
    info["quiet"] = {p: sum(x["quiet"] for x in r) for p, r in rows.items()}
    write(out / "rows.json", json.dumps(rows))
    info["build_s"] = round(time.monotonic() - t0, 1)

    from panoptibot.wrapped import draw as D
    look = Look(h, out / "assets")
    themes = [(p, m) for p in D.PALETTES for m in D.MODES] if a.themes == "all" else [tuple(a.themes.split("-"))]
    sizes = []
    for p, rs in rows.items():
        for r in rs:
            for pal, mode in themes:
                buf = io.BytesIO()
                D.render(r, pal, mode, look).save(buf, "PNG", optimize=True)
                write(out / "img" / f"{p}-{r['member']}-{pal}-{mode}.png", buf.getvalue())
                sizes.append(len(buf.getvalue()))
    write(out / "index.html", page(rows, h, themes, info))
    info |= {"images": len(sizes), "image_mb": round(sum(sizes) / 1e6, 1), "total_s": round(time.monotonic() - t0, 1)}
    print(json.dumps(info))


def page(rows: dict, h: F.History, themes: list, info: dict) -> str:
    E = lambda x: html.escape(str(x))                                     # noqa: E731
    opts = "".join(f'<option value="{p}-{m}">{p} {m}</option>' for p, m in themes)
    body = []
    for p, rs in rows.items():
        s, e = info["periods"][p]
        body.append(f"<h2>{E(p)}: {E(s)} to {E(e)} (end exclusive), {len(rs)} members</h2><div class=grid>")
        for r in sorted(rs, key=lambda r: -r["numbers"]["messages"]):
            first = f"{themes[0][0]}-{themes[0][1]}"
            body.append(f'<figure><figcaption>{E(h.names.get(r["member"]) or r["member"])}'
                        f'{" (quiet)" if r["quiet"] else ""}</figcaption>'
                        f'<img loading=lazy data-base="img/{p}-{r["member"]}-" src="img/{p}-{r["member"]}-{first}.png"></figure>')
        body.append("</div>")
    return f"""<!DOCTYPE html><meta charset=utf-8><title>Individual Wrapped: private review</title>
<style>body{{background:#111214;color:#dbdee1;font:15px/1.4 Inter,sans-serif;margin:24px}}
.grid{{display:flex;flex-wrap:wrap;gap:16px}}figure{{margin:0;width:360px}}img{{width:360px;border-radius:8px}}
figcaption{{margin-bottom:6px}}header{{position:sticky;top:0;background:#111214;padding:8px 0}}</style>
<header>Private review copies, not posted anywhere. Theme <select id=t>{opts}</select>
Quotes shown passed the screen; every block without a passing quote is left out.</header>
{''.join(body)}
<h2>Run</h2><pre>{E(json.dumps(info, indent=1))}</pre>
<script>document.getElementById('t').onchange=e=>document.querySelectorAll('img[data-base]').forEach(i=>i.src=i.dataset.base+e.target.value+'.png')</script>"""


if __name__ == "__main__":
    asyncio.run(main())
