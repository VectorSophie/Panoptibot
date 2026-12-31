"""Drawing an individual Wrapped: one row (numbers and ids, schema version 1) plus live text and images, in one of
five palettes and two modes, as a single image 1080 px wide. Pillow only, so the bot can draw on request.

The row holds no text or names. Names, quote text and emoji or sticker images come through a `Look`, so a deleted
or withdrawn message simply drops its block. Any block whose key is missing or null is skipped; a quiet row shows
numbers and hours only. Nothing negative is drawn: no ranks, no drops.
"""
from __future__ import annotations

import calendar as _cal
import re
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from PIL import Image, ImageDraw, ImageFont

PALETTES = ("amber", "blue", "green", "rose", "violet")
MODES = ("dark", "light")
WIDTH = 1080
MARGIN = 48                  # canvas edge to panel
PAD = 40                     # panel edge to content
GAP = 24                     # between panels
QUOTE_MAX = 280

BASE = {
    "dark": {"surface": "#16171a", "panel": "#1f2024", "text": "#ededed", "muted": "#a0a2a8", "grid": "#3a3c42",
             "empty": "#2a2b30"},
    "light": {"surface": "#f1f0ec", "panel": "#ffffff", "text": "#1b1b1d", "muted": "#5f6066", "grid": "#d6d5cf",
              "empty": "#ecebe6"},
}
# One hue per palette, stepped per mode to clear 3:1 against that mode's panel (validated with the dataviz
# validator; see experiments/wrapped_members/README.md for the results).
ACCENT = {
    "amber": {"dark": "#d4891a", "light": "#b36200"},
    "blue": {"dark": "#4f9cf0", "light": "#2167c4"},
    "green": {"dark": "#3cb963", "light": "#1d7f37"},
    "rose": {"dark": "#ec6a98", "light": "#c2306b"},
    "violet": {"dark": "#9886ef", "light": "#6a4ce2"},
}

MENTION = re.compile(r"<@!?(\d+)>")
CUSTOM = re.compile(r"<(a?):[\w~]{1,32}:(\d{15,22})>")
EMOJI_CP = ((0x1F000, 0x1FAFF), (0x2600, 0x27BF), (0x2B00, 0x2BFF), (0x1F3FB, 0x1F3FF), (0xFE00, 0xFE0F),
            (0x200D, 0x200D), (0x20E3, 0x20E3), (0xE0020, 0xE007F), (0x2300, 0x23FF))
CJK_CP = ((0x1100, 0x11FF), (0x2E80, 0x303F), (0x3040, 0x9FFF), (0xA960, 0xA97F), (0xAC00, 0xD7FF),
          (0xF900, 0xFAFF), (0xFF00, 0xFFEF), (0x3130, 0x318F))


class Look(Protocol):
    def name(self, member_id: int) -> str: ...
    def text(self, message_id: int) -> str | None: ...
    def emoji(self, emoji_id: int, animated: bool) -> Image.Image | None: ...
    def sticker(self, sticker_id: int) -> Image.Image | None: ...


class _Blank:
    def name(self, member_id: int) -> str:
        return "someone"

    def text(self, message_id: int) -> str | None:
        return None

    def emoji(self, emoji_id: int, animated: bool) -> Image.Image | None:
        return None

    def sticker(self, sticker_id: int) -> Image.Image | None:
        return None


# ---------------------------------------------------------------- colour

def _rgb(h: str) -> tuple[int, int, int]:
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _hex(c) -> str:
    return "#%02x%02x%02x" % tuple(round(x) for x in c)


def _mix(a: str, b: str, t: float) -> str:
    """t of the way from a to b."""
    return _hex(x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b)))


def theme(palette: str, mode: str) -> dict:
    if palette not in PALETTES or mode not in MODES:
        raise ValueError(f"unknown theme {palette}/{mode}")
    t = dict(BASE[mode])
    a = ACCENT[palette][mode]
    t["accent"] = a
    t["accent_soft"] = _mix(t["panel"], a, 0.35)
    t["ramp"] = [_mix(t["panel"], a, s) for s in (0.5, 0.66, 0.83, 1.0)]   # calendar steps, low to high
    return t


# ---------------------------------------------------------------- type

FONT_DIRS = (Path("/usr/share/fonts"),)
LATIN = {"regular": ("Inter-Regular.otf", "NotoSans-Regular.ttf", "DejaVuSans.ttf"),
         "bold": ("Inter-Bold.otf", "NotoSans-Bold.ttf", "DejaVuSans-Bold.ttf")}
HANGUL = {"regular": ("NanumGothic.ttf", "NotoSansCJK-Regular.ttc", "DejaVuSans.ttf"),
          "bold": ("NanumGothicBold.ttf", "NotoSansCJK-Bold.ttc", "DejaVuSans-Bold.ttf")}


@lru_cache(maxsize=None)
def _find(name: str) -> str | None:
    for d in FONT_DIRS:
        for p in d.rglob(name):
            return str(p)
    return None


@lru_cache(maxsize=None)
def _font(script: str, weight: str, size: int):
    for name in (HANGUL if script == "cjk" else LATIN)[weight]:
        if (p := _find(name)) is not None:
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def _in(cp: int, ranges) -> bool:
    return any(lo <= cp <= hi for lo, hi in ranges)


def _clean(s: str) -> str:
    """Unicode emoji dropped (no colour emoji font), whitespace runs collapsed."""
    s = "".join(ch for ch in s if not _in(ord(ch), EMOJI_CP))
    return re.sub(r"[ \t]+", " ", s)


def _runs(s: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for ch in s:
        k = "cjk" if _in(ord(ch), CJK_CP) else "latin"
        if out and out[-1][0] == k:
            out[-1] = (k, out[-1][1] + ch)
        else:
            out.append((k, ch))
    return out


def width(s: str, size: int, weight: str = "regular") -> float:
    return sum(_font(k, weight, size).getlength(t) for k, t in _runs(s))


def text(d: ImageDraw.ImageDraw, x: float, baseline: float, s: str, size: int, fill: str,
         weight: str = "regular") -> float:
    """Draws s with its baseline at `baseline`, switching to the Hangul font where needed; returns the end x."""
    for k, t in _runs(s):
        f = _font(k, weight, size)
        d.text((x, baseline), t, font=f, fill=fill, anchor="ls")
        x += f.getlength(t)
    return x


def fit(s: str, size: int, room: float, weight: str = "regular") -> str:
    """s, cut with an ellipsis to fit room."""
    if width(s, size, weight) <= room:
        return s
    while s and width(s + "…", size, weight) > room:
        s = s[:-1]
    return s.rstrip() + "…"


# ---------------------------------------------------------------- quotes

def quote_tokens(raw: str, look: Look) -> list:
    """Message text as a list of str and Image items: mentions as @name, custom emoji as their image (dropped when
    none), unicode emoji dropped, cut to QUOTE_MAX characters (an emoji counts as one)."""
    raw = MENTION.sub(lambda m: "@" + look.name(int(m.group(1))), raw)
    items, last = [], 0
    for m in CUSTOM.finditer(raw):
        items.append(raw[last:m.start()])
        img = look.emoji(int(m.group(2)), bool(m.group(1)))
        if img is not None:
            items.append(img)
        last = m.end()
    items.append(raw[last:])
    out, n = [], 0
    for it in items:
        if isinstance(it, str):
            it = _clean(it)
            if n + len(it) > QUOTE_MAX:
                out.append(it[:QUOTE_MAX - n].rstrip() + "…")
                return out
            n += len(it)
            out.append(it)
        else:
            if n + 1 > QUOTE_MAX:
                out.append("…")
                return out
            n += 1
            out.append(it)
    return [x for x in out if not (isinstance(x, str) and x == "")]


def _wrap(tokens: list, room: float, size: int) -> list[list]:
    """Greedy line breaking over words and inline images; a word longer than a line is broken by character."""
    em = size * 1.25
    pieces: list = []
    for t in tokens:
        if isinstance(t, str):
            for part in re.findall(r"\n|[^\S\n]+|[^\s]+", t):
                pieces.append(part)
        else:
            pieces.append(t)
    lines: list[list] = []
    cur: list = []
    w = 0.0

    def push():
        nonlocal cur, w
        while cur and isinstance(cur[-1], str) and cur[-1].isspace():
            cur.pop()
        lines.append(cur)
        cur, w = [], 0.0

    for p in pieces:
        if p == "\n":
            push()
            continue
        pw = em if not isinstance(p, str) else width(p, size)
        if isinstance(p, str) and p.isspace():
            if cur:
                cur.append(" ")
                w += width(" ", size)
            continue
        if w + pw <= room:
            cur.append(p)
            w += pw
            continue
        if cur:
            push()
        if isinstance(p, str) and pw > room:
            chunk = ""
            for ch in p:
                if width(chunk + ch, size) > room:
                    cur.append(chunk)
                    push()
                    chunk = ""
                chunk += ch
            p, pw = chunk, width(chunk, size)
        cur.append(p)
        w += pw
    if cur:
        push()
    return [ln for ln in lines if ln] or [[""]]


# ---------------------------------------------------------------- blocks

def _fmt(n: int | float) -> str:
    return f"{n:,}" if isinstance(n, int) else f"{n:,.1f}"


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{_fmt(n)} {one if n == 1 else (many or one + 's')}"


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _range(start: date, end: date) -> str:
    last = end - timedelta(days=1)
    if start.year != last.year:
        return f"{start.day} {start:%B %Y} to {last.day} {last:%B %Y}"
    if start.month != last.month:
        return f"{start.day} {start:%B} to {last.day} {last:%B %Y}"
    return f"{start.day} to {last.day} {last:%B %Y}"


def _title(row: dict) -> str:
    s = _d(row["start"])
    return {"week": "Your week", "month": f"Your {s:%B}", "year": f"Your {s.year}"}[row["period"]]


def _hours_label(h: int) -> str:
    return {0: "midnight", 6: "6 a.m.", 12: "noon", 18: "6 p.m."}.get(h, f"{h}:00")


def _minutes(m: int) -> str:
    d, rem = divmod(m, 1440)
    h, mi = divmod(rem, 60)
    parts = ([_plural(d, "day")] if d else []) + ([_plural(h, "hour")] if h else []) + \
        ([_plural(mi, "minute")] if mi and not d else [])
    return " ".join(parts) or "under a minute"


class Canvas:
    """Panels drawn one under another on a tall scratch image, cropped at the end."""

    def __init__(self, t: dict):
        self.t = t
        self.img = Image.new("RGB", (WIDTH, 6000), t["surface"])
        self.d = ImageDraw.Draw(self.img)
        self.y = MARGIN
        self.inner = WIDTH - 2 * MARGIN - 2 * PAD

    def panel(self, h: float) -> tuple[float, float]:
        """Reserves a panel of content height h; returns the content origin (x, y)."""
        top = self.y
        self.d.rounded_rectangle((MARGIN, top, WIDTH - MARGIN, top + h + 2 * PAD), radius=18, fill=self.t["panel"])
        self.y = top + h + 2 * PAD + GAP
        return MARGIN + PAD, top + PAD

    def heading(self, x: float, y: float, s: str) -> float:
        """A small section heading with an accent tick; returns the y below it."""
        self.d.rounded_rectangle((x, y + 4, x + 4, y + 24), radius=2, fill=self.t["accent"])
        text(self.d, x + 16, y + 22, s, 22, self.t["muted"], "bold")
        return y + 44

    def result(self) -> Image.Image:
        return self.img.crop((0, 0, WIDTH, int(self.y - GAP + MARGIN)))


def _header(c: Canvas, row: dict, look: Look) -> None:
    t, inner = c.t, c.inner
    x, y = c.panel(196)
    c.d.ellipse((x, y + 2, x + 14, y + 16), fill=t["accent"])
    text(c.d, x + 24, y + 16, "PANOPTIBOT · WRAPPED", 18, t["muted"], "bold")
    text(c.d, x, y + 92, fit(_title(row), 64, inner, "bold"), 64, t["text"], "bold")
    text(c.d, x, y + 140, fit(_range(_d(row["start"]), _d(row["end"])), 28, inner), 28, t["muted"])
    text(c.d, x, y + 188, fit(look.name(row["member"]), 34, inner, "bold"), 34, t["text"], "bold")


def _numbers(c: Canvas, row: dict) -> None:
    n, t = row.get("numbers"), c.t
    if not n:
        return
    usual = (row.get("usual") or {}).get("ratio")
    x, y = c.panel(136 + (64 if usual else 0))
    col = c.inner / 3
    busiest = _d(n["busiest_day"]) if n.get("busiest_day") else None
    cells = [(_fmt(n["messages"]), "messages"),
             (_fmt(n["active_days"]), f"active days of {n['days']}"),
             (f"{busiest:%a} {busiest.day} {busiest:%b}" if busiest else "-",
              f"busiest day, {_plural(n.get('busiest_day_messages', 0), 'message')}")]
    for i, (big, small) in enumerate(cells):
        cx = x + i * col
        text(c.d, cx, y + 64, fit(big, 56 if i < 2 else 40, col - 16, "bold"), 56 if i < 2 else 40, t["text"], "bold")
        lines = _wrap([small], col - 16, 22)
        for j, ln in enumerate(lines[:2]):
            text(c.d, cx, y + 104 + j * 28, "".join(p for p in ln if isinstance(p, str)), 22, t["muted"])
    if usual:
        word = {"week": "week", "month": "month", "year": "year"}[row["period"]]
        c.d.rounded_rectangle((x, y + 168, x + 4, y + 196), radius=2, fill=t["accent"])
        text(c.d, x + 16, y + 192, f"{usual:.1f} times your usual {word}", 26, t["text"], "bold")


def _hours(c: Canvas, row: dict) -> None:
    hours, t = row.get("hours"), c.t
    if not hours or len(hours) != 24:
        return
    chart_h = 200
    x, y = c.panel(44 + chart_h + 40)
    y0 = c.heading(x, y, "When you wrote")
    top = max(hours) or 1
    slot = c.inner / 24
    bar = slot - 6
    base = y0 + chart_h
    for h, v in enumerate(hours):
        bx = x + h * slot + 3
        if v <= 0:
            continue
        bh = max(4, chart_h * v / top)
        c.d.rounded_rectangle((bx, base - bh, bx + bar, base), radius=4, fill=t["accent"],
                              corners=(True, True, False, False))
    c.d.line((x, base + 1, x + c.inner, base + 1), fill=t["grid"], width=2)
    for h in (0, 6, 12, 18):
        text(c.d, x + h * slot + 3, base + 32, _hours_label(h), 20, t["muted"])
    peak = max(range(24), key=lambda h: hours[h])
    label = f"busiest hour {peak}:00"
    text(c.d, x + c.inner - width(label, 20, "bold"), y + 22, label, 20, t["text"], "bold")


def _levels(days: list[int]) -> list[int]:
    """0 for no messages, else 1 to 4 by quartile among the days with messages."""
    nz = sorted(v for v in days if v > 0)
    if not nz:
        return [0] * len(days)
    cuts = [nz[min(len(nz) - 1, len(nz) * q // 4)] for q in (1, 2, 3)]
    return [0 if v <= 0 else 1 + sum(v >= k for k in cuts) for v in days]


def _days(c: Canvas, row: dict) -> None:
    days, t = row.get("days"), c.t
    if not days or row["period"] == "week":
        return
    start, lv = _d(row["start"]), _levels(days)
    fill = lambda i: t["empty"] if lv[i] == 0 else t["ramp"][lv[i] - 1]                # noqa: E731
    busiest = max(range(len(days)), key=lambda i: days[i])
    if row["period"] == "month":
        first = start.weekday()
        weeks = (first + len(days) + 6) // 7
        cell = min(100, (c.inner - 6 * 10) / 7)
        step = cell + 10
        x, y = c.panel(44 + 34 + weeks * step + 44)
        y0 = c.heading(x, y, "Your days")
        gx = x + (c.inner - (7 * step - 10)) / 2
        for i, wd in enumerate("MTWTFSS"):
            text(c.d, gx + i * step + cell / 2 - width(wd, 20, "bold") / 2, y0 + 20, wd, 20, t["muted"], "bold")
        y0 += 34
        for i, v in enumerate(days):
            k = first + i
            bx, by = gx + (k % 7) * step, y0 + (k // 7) * step
            c.d.rounded_rectangle((bx, by, bx + cell, by + cell), radius=8, fill=fill(i))
            if i == busiest and v > 0:
                c.d.rounded_rectangle((bx - 3, by - 3, bx + cell + 3, by + cell + 3), radius=10, outline=t["text"],
                                      width=3)
            text(c.d, bx + 10, by + 28, str(i + 1), 18, t["muted"] if lv[i] < 3 else t["panel"])
        legend_y = y0 + weeks * step + 30
    else:
        label_w = 56
        cell = (c.inner - label_w) / 31 - 3
        step = cell + 3
        x, y = c.panel(44 + 12 * step + 44)
        y0 = c.heading(x, y, "Your days")
        for m in range(12):
            text(c.d, x, y0 + m * step + cell - 2, _cal.month_abbr[(start.month - 1 + m) % 12 + 1], 18, t["muted"])
        for i, v in enumerate(days):
            dd = start + timedelta(days=i)
            m = (dd.year - start.year) * 12 + dd.month - start.month
            if m >= 12:
                break
            bx, by = x + label_w + (dd.day - 1) * step, y0 + m * step
            c.d.rounded_rectangle((bx, by, bx + cell, by + cell), radius=3, fill=fill(i))
            if i == busiest and v > 0:
                c.d.rectangle((bx - 3, by - 3, bx + cell + 3, by + cell + 3), outline=t["text"], width=2)
        legend_y = y0 + 12 * step + 30
    lx = x + c.inner - 260
    text(c.d, lx, legend_y, "fewer", 18, t["muted"])
    lx += 56
    for col in [t["empty"]] + t["ramp"]:
        c.d.rounded_rectangle((lx, legend_y - 16, lx + 20, legend_y + 4), radius=4, fill=col)
        lx += 26
    text(c.d, lx + 6, legend_y, "more", 18, t["muted"])


def _paste(c: Canvas, img: Image.Image, x: float, y: float, size: int) -> None:
    im = img.convert("RGBA")
    im.thumbnail((size, size), Image.LANCZOS)
    c.img.paste(im, (int(x + (size - im.width) / 2), int(y + (size - im.height) / 2)), im)


def _emoji(c: Canvas, row: dict, look: Look) -> None:
    t = c.t
    em = [(e, look.emoji(e["id"], e.get("animated", False))) for e in (row.get("emoji") or [])[:3]]
    em = [(e, img) for e, img in em if img is not None]
    st = row.get("sticker")
    st_img = look.sticker(st["id"]) if st else None
    if not em and st_img is None:
        return
    x, y = c.panel(44 + 150)
    y0 = c.heading(x, y, "Your emoji" if em else "Your sticker")
    cx = x
    for e, img in em:
        _paste(c, img, cx, y0, 96)
        text(c.d, cx, y0 + 134, _plural(e["count"], "use"), 22, t["muted"])
        cx += 170
    if st_img is not None:
        sx = x + c.inner - 260 if em else x
        if em:
            text(c.d, sx, y0 - 22, "Your sticker", 22, t["muted"], "bold")
        _paste(c, st_img, sx, y0, 110)
        text(c.d, sx + 130, y0 + 64, f"sent {_plural(st['count'], 'time')}", 22, t["muted"])


def _people(c: Canvas, row: dict, look: Look) -> None:
    t, a, b = c.t, row.get("answered"), row.get("answered_by")
    lines = []
    if a:
        lines.append(("You answered", look.name(a["member"]), f"most, {_plural(a['count'], 'time')}"))
    if b:
        lines.append(("Most answers came from", look.name(b["member"]), _plural(b["count"], "reply", "replies")))
    if not lines:
        return
    x, y = c.panel(44 + 84 * len(lines) - 20)
    y0 = c.heading(x, y, "Your people")
    for i, (lead, name, tail) in enumerate(lines):
        by = y0 + i * 84
        text(c.d, x, by + 24, lead, 24, t["muted"])
        text(c.d, x, by + 60, fit("@" + name, 34, c.inner * 0.6, "bold"), 34, t["text"], "bold")
        tw = width(tail, 24)
        text(c.d, x + c.inner - tw, by + 60, tail, 24, t["muted"])


def _quote(c: Canvas, look: Look, heading: str, message_id: int, foot: str | None) -> None:
    raw = look.text(message_id)
    if raw is None:
        return
    tokens = quote_tokens(raw, look)
    if not any((isinstance(x, str) and x.strip()) or not isinstance(x, str) for x in tokens):
        return
    t, size = c.t, 30
    room = c.inner - 28
    lines = _wrap(tokens, room, size)
    lh = int(size * 1.45)
    h = 44 + len(lines) * lh + (48 if foot else 8)
    x, y = c.panel(h)
    y0 = c.heading(x, y, heading)
    c.d.rounded_rectangle((x, y0, x + 4, y0 + len(lines) * lh - 8), radius=2, fill=t["accent_soft"])
    for i, ln in enumerate(lines):
        bx, base = x + 28, y0 + i * lh + size
        for p in ln:
            if isinstance(p, str):
                bx = text(c.d, bx, base, p, size, t["text"])
            else:
                _paste(c, p, bx, base - size, int(size * 1.15))
                bx += size * 1.25
    if foot:
        text(c.d, x + 28, y0 + len(lines) * lh + 36, foot, 22, t["muted"])


def _expressions(c: Canvas, row: dict, look: Look) -> None:
    t, chips = c.t, []
    for e in row.get("expressions") or []:
        s = look.text(e["message"])
        term = _clean(s[e["start"]:e["end"]]).strip() if s else ""
        if term:
            chips.append((fit(term, 30, c.inner - 200, "bold"), _plural(e["uses"], "use")))
    if not chips:
        return
    x, y = c.panel(44 + 74 * len(chips) - 14)
    y0 = c.heading(x, y, "Your words")
    for i, (term, uses) in enumerate(chips):
        by = y0 + i * 74
        tw = width(term, 30, "bold")
        c.d.rounded_rectangle((x, by, x + tw + 40, by + 56), radius=28, outline=t["accent"], width=2)
        text(c.d, x + 20, by + 39, term, 30, t["text"], "bold")
        text(c.d, x + tw + 60, by + 38, s=uses, size=22, fill=t["muted"])


def _distinction(c: Canvas, row: dict) -> None:
    d, t = row.get("distinction"), c.t
    if not d:
        return
    lines = _wrap([d["caption"]], c.inner, 24)
    x, y = c.panel(44 + 56 + len(lines) * 34)
    y0 = c.heading(x, y, "Your distinction")
    text(c.d, x, y0 + 42, fit(d["title"], 44, c.inner, "bold"), 44, t["text"], "bold")
    for i, ln in enumerate(lines):
        text(c.d, x, y0 + 88 + i * 34, "".join(p for p in ln if isinstance(p, str)), 24, t["muted"])


def _wait(c: Canvas, row: dict) -> None:
    w, t = row.get("longest_wait"), c.t
    if not w:
        return
    x, y = c.panel(44 + 50)
    y0 = c.heading(x, y, "Longest wait for a reply")
    text(c.d, x, y0 + 40, _minutes(int(w["minutes"])), 40, t["text"], "bold")


def _footer(c: Canvas) -> None:
    t = c.t
    s = "panoptibot"
    text(c.d, WIDTH - MARGIN - width(s, 18, "bold"), c.y + 6, s, 18, t["muted"], "bold")
    c.y += 30


def render(row: dict, palette: str = "amber", mode: str = "dark", look: Look | None = None) -> Image.Image:
    look = look or _Blank()
    c = Canvas(theme(palette, mode))
    _header(c, row, look)
    _numbers(c, row)
    _hours(c, row)
    if row.get("quiet"):
        _footer(c)
        return c.result()
    _days(c, row)
    _emoji(c, row, look)
    _people(c, row, look)
    if tm := row.get("top_message"):
        _quote(c, look, "Your most reacted message", tm["message"],
               f"{_plural(tm['people'], 'person', 'people')} reacted")
    _expressions(c, row, look)
    _distinction(c, row)
    if fm := row.get("first_message"):
        _quote(c, look, f"Your first message of {_d(row['start']).year}", fm["message"], None)
    _wait(c, row)
    _footer(c)
    return c.result()
