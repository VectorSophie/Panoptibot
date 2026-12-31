"""Synthetic sample sheets for the individual Wrapped renderer: one invented member's week, month and year in all
ten themes, plus a quiet week. Everything here is made up; no server data is read.

usage: python experiments/wrapped_members/sample.py OUT_DIR
Writes OUT_DIR/<period>-<palette>-<mode>.png, OUT_DIR/quiet-week.png and OUT_DIR/sheet-<period>.png (all themes
side by side, scaled down).
"""
from __future__ import annotations

import random
import sys
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from panoptibot.wrapped import draw as D  # noqa: E402

NAMES = {1: "Member A", 2: "Member B", 3: "Member C 멤버"}
TEXTS = {
    10: "synthetic example: we said the <:synthA:900000000000000001> thing would be done by friday and <@2> "
        "laughed for a full minute 😂 because it was obviously never going to be done by friday",
    11: "blorptastic is the only correct word for it",
    12: "happy new year everyone, 새해 복 많이 받으세요, first message of the synthetic year",
    13: "a deliberately long synthetic message " * 12,
}


class FakeLook:
    def name(self, member_id):
        return NAMES.get(member_id, "someone")

    def text(self, message_id):
        return TEXTS.get(message_id)

    def emoji(self, emoji_id, animated):
        return _blob(emoji_id)

    def sticker(self, sticker_id):
        return _blob(sticker_id, 160)


def _blob(seed: int, size: int = 96) -> Image.Image:
    rnd = random.Random(seed)
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    col = tuple(rnd.randrange(80, 240) for _ in range(3))
    d.ellipse((4, 4, size - 4, size - 4), fill=col + (255,))
    d.ellipse((size * .3, size * .35, size * .42, size * .5), fill=(20, 20, 20, 255))
    d.ellipse((size * .58, size * .35, size * .7, size * .5), fill=(20, 20, 20, 255))
    return im


def row(period: str, quiet: bool = False) -> dict:
    rnd = random.Random(period)
    start = {"week": date(2026, 12, 21), "month": date(2026, 12, 1), "year": date(2026, 1, 1)}[period]
    end = {"week": date(2026, 12, 28), "month": date(2027, 1, 1), "year": date(2027, 1, 1)}[period]
    n = (end - start).days
    days = [0 if rnd.random() < 0.15 else int(rnd.expovariate(1 / 40)) for _ in range(n)]
    busiest = max(range(n), key=lambda i: days[i])
    hours = [int(30 * (1 + (h > 18) * 2 + (h < 2)) * rnd.random()) for h in range(24)]
    r = {"v": 1, "period": period, "start": start.isoformat(), "end": end.isoformat(), "tz": "Asia/Seoul",
         "member": 1, "quiet": quiet,
         "numbers": {"messages": sum(days), "active_days": sum(d > 0 for d in days), "days": n,
                     "busiest_day": (start + timedelta(days=busiest)).isoformat(),
                     "busiest_day_messages": days[busiest]},
         "usual": {"ratio": 1.8} if period != "year" else None, "hours": hours}
    if quiet:
        return r
    r |= {"days": days if period != "week" else None,
          "emoji": [{"id": 900000000000000001 + k, "animated": False, "count": 40 - 9 * k} for k in range(3)],
          "sticker": {"id": 7, "count": 12},
          "answered": {"member": 2, "count": 41}, "answered_by": {"member": 3, "count": 38},
          "top_message": {"message": 10, "people": 7}}
    if period != "week":
        r |= {"expressions": [{"message": 11, "start": 0, "end": 11, "uses": 52},
                              {"message": 13, "start": 2, "end": 27, "uses": 9}],
              "distinction": {"title": "Night watch", "caption": "31% of their messages arrived between midnight "
                              "and 5 a.m. KST (server: 12%). Synthetic example."}}
    if period == "year":
        r |= {"first_message": {"message": 12}, "longest_wait": {"minutes": 1567}}
    return r


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    look = FakeLook()
    for period in ("week", "month", "year"):
        imgs = []
        for p in D.PALETTES:
            for m in D.MODES:
                im = D.render(row(period), p, m, look)
                im.save(out / f"{period}-{p}-{m}.png")
                imgs.append(im)
        print(period, "height", imgs[0].height)
        scale = 0.25
        w, h = int(D.WIDTH * scale), int(max(i.height for i in imgs) * scale)
        sheet = Image.new("RGB", (w * 5, h * 2), "#808080")
        for k, im in enumerate(imgs):
            sheet.paste(im.resize((w, int(im.height * scale))), ((k // 2) * w, (k % 2) * h))
        sheet.save(out / f"sheet-{period}.png")
    q = D.render(row("week", quiet=True), "amber", "dark", look)
    q.save(out / "quiet-week.png")
    print("quiet week height", q.height)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
