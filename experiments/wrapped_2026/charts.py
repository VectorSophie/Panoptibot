"""Charts for the 2026 Wrapped: one dark card style, one amber accent, sized for Discord on a phone.

Every figure is 6 x 6 inches (or 6 x 7.5) at 180 dpi, about 1080 pixels wide, so 13-point text lands near 32 pixels
and stays readable when Discord shrinks the image to a phone's width. Nothing here prints text.
"""
from __future__ import annotations

import io

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt                                    # noqa: E402
import numpy as np                                                 # noqa: E402
from matplotlib.colors import LinearSegmentedColormap              # noqa: E402
from matplotlib.offsetbox import AnnotationBbox, OffsetImage       # noqa: E402

SURFACE, INK, MUTED, GRID = "#18191c", "#ecebe8", "#9b9b9b", "#2e2f34"
ACCENT, ACCENT_DIM = "#f2a93b", "#6b5330"
RAMP = LinearSegmentedColormap.from_list("searchlight", ["#222327", "#4a3a22", "#a4721f", ACCENT, "#ffe2a8"])
DPI = 180
MARK = "PANOPTIBOT · 2026 WRAPPED"
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
DAYS = "Mon Tue Wed Thu Fri Sat Sun".split()

plt.rcParams.update({
    "font.family": ["Inter", "NanumGothic", "DejaVu Sans"], "font.size": 13, "text.color": INK,
    "axes.facecolor": SURFACE, "figure.facecolor": SURFACE, "axes.edgecolor": GRID, "axes.labelcolor": MUTED,
    "xtick.color": MUTED, "ytick.color": MUTED, "xtick.labelsize": 12, "ytick.labelsize": 12,
    "axes.spines.top": False, "axes.spines.right": False, "axes.spines.left": False,
    "axes.grid": False, "grid.color": GRID, "grid.linewidth": 1.0,
})


def _frame(title: str, sub: str = "", h: float = 6.0):
    fig = plt.figure(figsize=(6, h), dpi=DPI)
    fig.text(0.06, 1 - 0.07 * 6 / h, title, fontsize=20, fontweight="bold", va="top")
    if sub:
        fig.text(0.06, 1 - 0.135 * 6 / h, sub, fontsize=12.5, color=MUTED, va="top")
    fig.text(0.06, 0.025 * 6 / h, MARK, fontsize=9.5, color=MUTED, va="bottom")
    return fig


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=DPI, facecolor=SURFACE)
    plt.close(fig)
    return buf.getvalue()


def monthly(counts: list[int], partial_last: bool, sub: str) -> bytes:
    fig = _frame("Messages per month", sub)
    ax = fig.add_axes([0.08, 0.13, 0.88, 0.66])
    n = len(counts)
    top = int(np.argmax(counts))
    colors = [ACCENT if k == top else ACCENT_DIM for k in range(n)]
    bars = ax.bar(range(n), counts, width=0.72, color=colors, edgecolor=SURFACE, linewidth=2)
    if partial_last:
        bars[-1].set_hatch("///")
        bars[-1].set_edgecolor(SURFACE)
    ax.set_xticks(range(n), [m[0] for m in MONTHS[:n]], fontsize=13)
    ax.yaxis.grid(True)
    ax.set_axisbelow(True)
    ax.tick_params(axis="y", length=0)
    ax.tick_params(axis="x", length=0, pad=6)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v / 1000:.0f}k" if v else "0"))
    ax.annotate(f"{counts[top]:,}", (top, counts[top]), xytext=(0, 6), textcoords="offset points",
                ha="center", fontsize=13, fontweight="bold")
    return _png(fig)


def calendar(day_counts: dict, year: int, mark: tuple | None, sub: str) -> bytes:
    """Months as rows, days as columns: a portrait calendar that survives a phone screen."""
    import datetime as dt
    grid = np.full((12, 31), np.nan)
    for d, v in day_counts.items():
        grid[d.month - 1, d.day - 1] = v
    fig = _frame("Every day of the year", sub, h=6.6)
    ax = fig.add_axes([0.12, 0.1, 0.85, 0.7])
    vmax = np.nanpercentile(grid, 99) if np.isfinite(grid).any() else 1
    masked = np.ma.masked_invalid(grid)
    ax.imshow(masked, cmap=RAMP, vmin=0, vmax=vmax, aspect="auto", interpolation="nearest")
    for m in range(12):                                         # days that do not exist, or have not happened yet
        for d in range(31):
            try:
                dt.date(year, m + 1, d + 1)
            except ValueError:
                ax.add_patch(plt.Rectangle((d - 0.5, m - 0.5), 1, 1, color=SURFACE))
    for x in np.arange(-0.5, 31, 1):
        ax.axvline(x, color=SURFACE, lw=1.6)
    for y in np.arange(-0.5, 12, 1):
        ax.axhline(y, color=SURFACE, lw=1.6)
    if mark:
        ax.add_patch(plt.Rectangle((mark[1] - 1.5, mark[0] - 1.5), 1, 1, fill=False, ec=SURFACE, lw=5, zorder=4))
        ax.add_patch(plt.Rectangle((mark[1] - 1.5, mark[0] - 1.5), 1, 1, fill=False, ec=INK, lw=2.4, zorder=5))
    ax.set_yticks(range(12), MONTHS, fontsize=11.5)
    ax.set_xticks([0, 9, 19, 29], ["1", "10", "20", "30"], fontsize=11.5)
    ax.tick_params(length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    return _png(fig)


def clock(grid: np.ndarray, sub: str) -> bytes:
    """grid[weekday][hour] of message counts."""
    fig = _frame("When the server talks", sub)
    ax = fig.add_axes([0.13, 0.17, 0.84, 0.6])
    ax.imshow(grid, cmap=RAMP, aspect="auto", interpolation="nearest", vmin=0)
    for x in np.arange(-0.5, 24, 1):
        ax.axvline(x, color=SURFACE, lw=1.4)
    for y in np.arange(-0.5, 7, 1):
        ax.axhline(y, color=SURFACE, lw=2.4)
    ax.set_yticks(range(7), DAYS, fontsize=12)
    ax.set_xticks([0, 6, 12, 18, 23], ["0h", "6h", "12h", "18h", "23h"], fontsize=12)
    ax.tick_params(length=0)
    ax.set_xlabel("hour, KST", fontsize=11.5)
    for s in ax.spines.values():
        s.set_visible(False)
    return _png(fig)


def _img(data: bytes | None, zoom: float):
    if not data:
        return None
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception:                                           # noqa: BLE001  (lottie stickers are not images)
        return None
    im.thumbnail((128, 128))
    return OffsetImage(np.asarray(im), zoom=zoom)


def emoji_bars(rows: list[tuple[bytes | None, int]], sub: str) -> bytes:
    """rows: (image, uses), most used first. Images stand in for names."""
    fig = _frame("Custom emoji of the year", sub, h=6.6)
    ax = fig.add_axes([0.2, 0.08, 0.72, 0.72])
    n = len(rows)
    y = np.arange(n)[::-1]
    vals = [v for _, v in rows]
    ax.barh(y, vals, height=0.62, color=[ACCENT] + [ACCENT_DIM] * (n - 1), edgecolor=SURFACE, linewidth=2)
    ax.set_yticks([])
    ax.set_xticks([])
    ax.spines["bottom"].set_visible(False)
    for k, (img, v) in enumerate(rows):
        ax.annotate(f"{v:,}", (v, y[k]), xytext=(6, 0), textcoords="offset points", va="center", fontsize=12.5,
                    fontweight="bold" if k == 0 else "normal")
        oi = _img(img, 0.3)
        if oi is not None:
            ax.add_artist(AnnotationBbox(oi, (0, y[k]), xybox=(-34, 0), xycoords="data", boxcoords="offset points",
                                         frameon=False))
        else:
            ax.annotate("?", (0, y[k]), xytext=(-34, 0), textcoords="offset points", ha="center", va="center",
                        color=MUTED, fontsize=14)
    ax.set_xlim(0, max(vals) * 1.18)
    return _png(fig)


def sticker_grid(rows: list[tuple[bytes | None, int, int]], sub: str) -> bytes:
    """rows: (image, sends, people), up to six."""
    fig = _frame("Most sent stickers", sub, h=6.6)
    for k, (img, n, p) in enumerate(rows[:6]):
        r, c = divmod(k, 3)
        x0, y0 = 0.06 + c * 0.31, 0.47 - r * 0.38
        ax = fig.add_axes([x0, y0 + 0.09, 0.26, 0.24])
        ax.set_axis_off()
        oi = _img(img, 0.85)
        if oi is not None:
            ax.add_artist(AnnotationBbox(oi, (0.5, 0.5), frameon=False))
        else:
            ax.text(0.5, 0.5, "no image", ha="center", va="center", color=MUTED, fontsize=11)
        fig.text(x0 + 0.13, y0 + 0.055, f"{n:,}", ha="center", fontsize=17, fontweight="bold",
                 color=ACCENT if k == 0 else INK)
        fig.text(x0 + 0.13, y0 + 0.02, f"by {p} {'person' if p == 1 else 'people'}", ha="center", fontsize=10.5, color=MUTED)
    return _png(fig)


def words(new: list[tuple[str, list[float]]], gone: list[tuple[str, list[float]]], sub: str) -> bytes:
    """Two columns of monthly sparklines (uses per 10,000 words): arrived in 2026, and went quiet."""
    rows = max(len(new), len(gone), 3)
    fig = _frame("Arrived and went quiet", sub, h=6.6)
    fig.text(0.06, 0.78, "New in 2026", fontsize=13, color=ACCENT, fontweight="bold")
    fig.text(0.54, 0.78, "Went quiet", fontsize=13, color=MUTED, fontweight="bold")
    for col, items in ((0, new), (1, gone)):
        for k, (term, series) in enumerate(items):
            top = 0.74 - k * (0.66 / rows)
            ax = fig.add_axes([0.06 + col * 0.48, top - 0.66 / rows + 0.035, 0.42, 0.66 / rows - 0.085])
            x = np.arange(len(series))
            ax.fill_between(x, series, color=ACCENT if col == 0 else ACCENT_DIM, alpha=0.9, lw=0)
            ax.plot(x, series, color=ACCENT if col == 0 else "#c9a46a", lw=2)
            ax.set_xlim(0, 11)
            ax.set_ylim(0, max(max(series), 1e-9) * 1.15)
            ax.set_axis_off()
            ax.text(0, 1.04, term, transform=ax.transAxes, fontsize=13, va="bottom")
    fig.text(0.06, 0.07, "monthly, Jan to Dec", fontsize=10.5, color=MUTED)
    return _png(fig)


def network(names: list[str], sizes: list[int], edges: list[tuple[int, int, int]], highlight: set, sub: str) -> bytes:
    """Members on a circle, ordered to keep strong pairs close; line width is how often two answered each other."""
    n = len(names)
    fig = _frame("Who answers whom", sub, h=6.6)
    ax = fig.add_axes([0.05, 0.06, 0.9, 0.76])
    ang = np.pi / 2 - 2 * np.pi * np.arange(n) / max(n, 1)
    xy = np.c_[np.cos(ang), np.sin(ang)]
    wmax = max((w for _, _, w in edges), default=1)
    for a, b, w in sorted(edges, key=lambda e: e[2]):
        hot = (a, b) in highlight or (b, a) in highlight
        ax.plot(*zip(xy[a], xy[b]), color=ACCENT if hot else "#5b4c37", lw=0.6 + 7 * (w / wmax),
                alpha=0.95 if hot else 0.55, solid_capstyle="round", zorder=2 if hot else 1)
    smax = max(sizes, default=1)
    ax.scatter(xy[:, 0], xy[:, 1], s=[120 + 900 * (s / smax) for s in sizes], color=INK, edgecolor=SURFACE,
               linewidth=2.5, zorder=3)
    for k, name in enumerate(names):
        x, y = xy[k] * 1.16
        ax.text(x, y, name, ha="left" if x > 0.35 else "right" if x < -0.35 else "center",
                va="bottom" if y > 0.35 else "top" if y < -0.35 else "center", fontsize=12)
    ax.set_xlim(-1.75, 1.75)
    ax.set_ylim(-1.4, 1.4)
    ax.set_aspect("equal")
    ax.set_axis_off()
    return _png(fig)
