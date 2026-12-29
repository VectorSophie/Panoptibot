"""Cards: a Weekly Observer issue made of independent pieces instead of one section per item.

A card is one of: an observation (a sentence), an exchange (members' lines shown as they were written, with at
most a line of setup), a chart with a caption, a statistic, a historical comparison, a resurfaced message, a
cultural development, a distinction, or a short narrative. Any part may be empty: an exchange card can have no
text at all, and a chart card needs only its caption.

    {"type": ..., "items": [candidate keys], "title": "", "text": "", "generated": bool,
     "lines": [{"id", "author", "label", "text"}], "chart": "days.png" | "", "ok": bool, "problems": [...]}

`generated` says whether `text` is model prose (as opposed to a caption filled in from the facts). Lines keep the
author's full name for the evidence; readers see `label`, a short unambiguous form of it. Privacy follows the
source as everywhere else: `refresh` (in issue.py) drops lines whose message left the views and withdraws a card
whose item was withdrawn. Nothing here prints text.
"""
from __future__ import annotations

import base64
import re
from collections import Counter
from html import escape as E

DISCORD_LIMIT = 2000


def labels(names: list[str]) -> dict[str, str]:
    """Display name -> short label: the first word of the name when no other member's name starts with the same
    word (case ignored) and it has at least 3 characters; otherwise the full name."""
    first = {n: (re.findall(r"[^\W_]+", n) or [n])[0] for n in names}
    taken = Counter(f.lower() for f in first.values())
    return {n: f if taken[f.lower()] == 1 and len(f) >= 3 else n for n, f in first.items()}


def visible(cards: list[dict]) -> list[dict]:
    return [c for c in cards if c.get("ok") and not c.get("withdrawn") and (c.get("text") or c.get("lines")
                                                                            or c.get("chart"))]


def generated_words(cards: list[dict]) -> int:
    return sum(len(c["text"].split()) + len(c.get("title", "").split()) for c in visible(cards) if c.get("generated"))


def words(cards: list[dict]) -> int:
    """Everything a reader reads: text, titles and the members' lines."""
    return sum(len(c.get("text", "").split()) + len(c.get("title", "").split())
               + sum(len(l["text"].split()) for l in c.get("lines", [])) for c in visible(cards))


def card_html(c: dict, png: dict[str, bytes], review: bool = True) -> str:
    kicker = f"<div class='kicker'>{E(c['type'])}{' · generated' if c.get('generated') else ''}</div>" if review else ""
    title = f"<h4>{E(c['title'])}</h4>" if c.get("title") else ""
    text = f"<p class='body'>{E(c['text'])}</p>" if c.get("text") else ""
    chart = (f'<img class="chart" alt="{E(c["chart"])}" src="data:image/png;base64,'
             f'{base64.b64encode(png[c["chart"]]).decode()}">' if c.get("chart") in png else "")
    lines = "".join(f"<div class='exl'><strong>{E(l['label'])}</strong> {E(l['text'])}</div>" for l in c.get("lines", []))
    return f"<div class='card'>{kicker}{title}{text}{chart}{f'<div class=ex>{lines}</div>' if lines else ''}</div>"


def card_md(c: dict) -> str:
    parts = [f"**{c['title']}**"] if c.get("title") else []
    if c.get("text"):
        parts.append(c["text"])
    parts += [f"> **{l['label']}:** {l['text']}" for l in c.get("lines", [])]
    if c.get("chart"):
        parts.append(f"-# chart attached: {c['chart']}")
    return "\n".join(parts)


def discord_messages(headline: str, cards: list[dict]) -> list[str]:
    """The cards as Discord messages of at most 2000 characters each, one card never split across two."""
    parts = ([f"# {headline}"] if headline else []) + [card_md(c) for c in visible(cards)]
    out, cur = [], ""
    for p in parts:
        if cur and len(cur) + len(p) + 2 > DISCORD_LIMIT:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{p}" if cur else p[:DISCORD_LIMIT]
    return out + ([cur] if cur else [])


def discord_preview_html(headline: str, cards: list[dict]) -> str:
    """How the messages would read in Discord, roughly: quote bars, bold labels, small chart notes."""
    def one(msg: str) -> str:
        out = []
        for line in msg.split("\n"):
            s = E(line)
            s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
            if line.startswith("# "):
                s = f"<div style='font-size:20px;font-weight:700'>{s[2:]}</div>"
            elif line.startswith("&gt; ") or line.startswith("> "):
                s = f"<div style='border-left:4px solid #4e5058;padding-left:8px'>{s[5:]}</div>"
            elif line.startswith("-# "):
                s = f"<div style='font-size:12px;color:#949ba4'>{s[3:]}</div>"
            else:
                s = f"<div>{s or '&nbsp;'}</div>"
            out.append(s)
        return "".join(out)
    msgs = discord_messages(headline, cards)
    return ("<div style='background:#313338;color:#dbdee1;font:15px/1.4 -apple-system,Segoe UI,sans-serif;"
            "padding:12px;border-radius:6px'>"
            + "<hr style='border:0;border-top:1px solid #3f4147'>".join(one(m) for m in msgs) + "</div>")


CSS = """.card{border-top:1px solid var(--rule);padding:10px 0}.card h4{margin:2px 0}
.ex{margin:6px 0 2px;padding:6px 10px;border-left:3px solid var(--rule);background:#fff}
.exl{margin:2px 0}.exl strong{font-family:-apple-system,'Segoe UI',Roboto,sans-serif;font-size:14px}"""
