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


# Captions: a fact card's text, filled in from the fact's values. Keyed on the fact's identity (the part of its key
# before the first colon), not its kind: one kind can hold different facts (kind "people" is a newcomer, a return
# or a surge), and a caption written for one of them states something false about the others. The W48 draft called
# a return after several months a first message ever for exactly that reason. A fact with no caption gets no card.


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n:,}{suffix}"


def _uses(n: float) -> str:
    return "fewer than one" if n < 0.5 else f"about {round(n)}"


def caption(c: dict, lines: list[dict], label=lambda name: name) -> dict | None:
    """(type, text, lines) for a fact candidate, or None when the fact gets no card. `lines` are the candidate's
    screened lines in card form ({id, author, label, text}); a caption shows only the ones that belong to its
    claim. Every number and name in the text comes from the values; no claim goes beyond the fact's method."""
    v, kind, ident = c["values"], c["kind"], c["key"].split(":")[0]
    L = label
    one = lines[:1]

    def out(type_, text, shown=()):
        return {"type": type_, "text": text, "lines": list(shown)}
    if ident == "volume":
        return out("chart", f"{v['messages']:,} messages from {v['people_active']} people. Lately a usual week is "
                            f"about {v['median_8_weeks']:,}.")
    if ident == "clock":
        return out("chart", f"Busiest hour: from {v['busiest_hour']}. Longest quiet stretch: "
                            f"{v['longest_silence_hours']:g} hours, {v['silence_from']} to {v['silence_to']}.")
    if ident == "channel_revived":
        return out("statistic", f"{v['messages']} messages in {v['channel']}, which had none in the "
                                f"{v['quiet_days_before']} days before.")
    if ident == "night_owl":
        return out("statistic", f"Most messages between 02:00 and 05:00: {L(v['person'])}, {v['messages_02_to_05']}.")
    if ident == "newcomer" and one:
        return out("statistic", f"First message from {L(v['person'])}.", one)
    if ident == "return" and one:
        return out("statistic", f"First message from {L(v['person'])} in {v['days_away']} days.", one)
    if ident == "surge":
        return out("statistic", f"{L(v['person'])}: {v['messages']} messages, against a usual "
                                f"{v['usual_weekly_median']} a week.")
    if ident == "reacted" and one:
        return out("resurfaced", f"{v['reactors']} people reacted to this.", one)
    if ident == "pair":
        a, b = v["people"][:2]
        return out("statistic", f"{L(a)} and {L(b)} replied to each other {v['replies_between_them']} times, the "
                                "most of any two people.")
    if ident == "first_reply" and one:
        a, b = v["people"][:2]
        return out("statistic", f"The first reply between {L(a)} and {L(b)}.", one)
    if ident == "milestone" and one:
        if "nth_message_of_theirs" in v:
            return out("statistic", f"{L(v['person'])}'s {ordinal(v['nth_message_of_theirs'])} message.", one)
        return out("statistic", f"The server's {ordinal(v['nth_message'])} message.", one)
    if ident == "term":
        t = v["term"]
        if kind == "lore_new":
            return out("development", f"New this week: \u201c{t}\u201d, {v['uses_this_week']} uses by "
                                      f"{v['people_this_week']} people.", one)
        if kind == "lore_revived":
            return out("development", f"\u201c{t}\u201d is back after {v['weeks_silent_before']} quiet weeks: "
                                      f"{v['uses_this_week']} uses.", one)
        return out("statistic", f"\u201c{t}\u201d came up {v['uses_this_week']} times, against "
                                f"{_uses(v['expected_uses'])} in a usual week.")
    if ident == "lore_age":
        return out("comparison", f"\u201c{v['term']}\u201d first turned up {v['weeks_since_first']} weeks ago, on "
                                 f"{v['first_observed']}. {v['uses_ever']:,} uses by {v['people_ever']} people since; "
                                 f"the busiest week was {v['peak_week']}, with {v['peak_week_uses']}.")
    if ident == "lore_people":
        return out("development", f"{v['people_ever']} people have now used \u201c{v['term']}\u201d. It first turned "
                                  f"up on {v['first_observed']}.")
    if ident == "year_ago":
        return out("resurfaced", f"A year ago this week: {v['messages_then']:,} messages from {v['people_then']} "
                                 "people.", one)
    if kind == "finding":
        return finding_caption(ident, v, lines, L, out)
    return None        # reaction_emoji: no caption yet; a custom emoji renders as its code in Discord


def finding_caption(fam: str, v: dict, lines: list[dict], L, out) -> dict | None:
    """Captions for the discovery families (findings.py). Drift and reaction habits have none: private only."""
    q = lambda t: f"\u201c{t}\u201d"
    pct = lambda x: f"{round(100 * x)}%"
    if fam == "callback" and len(lines) >= 2:
        whose = "their own message" if v["same_person"] else f"{L(v['original_person'])}'s message"
        return out("resurfaced", f"{L(v['person'])} replied to {whose} from {v['days']} days earlier.", lines[:2])
    if fam == "resurfaced" and len(lines) >= 2:
        return out("resurfaced", f"Back after {v['days']} days. Before that it was used {v['uses_before']} times by "
                                 f"{v['people_before']} {'person' if v['people_before'] == 1 else 'people'}.",
                   [lines[0], lines[-1]])
    if fam == "habit" and lines:
        return out("statistic", f"When {L(v['person'])} replies to {v['situation']}, {pct(v['share'])} of the replies "
                                f"include {q(v['expression'])} ({v['uses_in_situation']} of "
                                f"{v['replies_to_situation']}). In their other replies: "
                                f"{pct(v['share_other_replies'])}.", lines[-2:])
    if fam == "ritual":
        if v.get("annual"):
            return out("development", f"{q(v['expression'])} comes back in the same two weeks of the year: "
                                      f"{v['first_year']} and {v['second_year']}.", lines[-1:])
        return out("statistic", f"{pct(v['share'])} of the {v['uses']} uses of {q(v['expression'])} fell on a "
                                f"{v['weekday']}, across {v['weeks']} weeks and {v['people']} people.", lines[-1:])
    if fam == "record":
        prev = v["previous_record"]
        if v["record"] == "chain":
            return out("statistic", f"{v['value']} people sent the same message in a row: a new record (the "
                                    f"previous was {prev}).", lines[:1])
        if v["record"] == "jinx" and len(lines) >= 2:
            return out("statistic", f"Two people sent the same {v['value']} words {v['seconds']:g} seconds apart: "
                                    f"the longest jinx on record (the previous was {prev}).", lines[:2])
        if v["record"] == "rally":
            return out("statistic", f"{v['value']} messages back and forth between two people, each within two "
                                    f"minutes: a new record (the previous was {prev}).")
        return None
    if fam == "attempt":
        before = ", ".join(map(str, v["answered_before"]))
        return out("development", f"Call number {v['attempt_number']} for {q(v['activity_word'])}. The calls before "
                                  f"drew {before} other people; this one drew {v['answered_now']}.", lines[-1:])
    if fam == "repost" and len(lines) >= 2:
        return out("resurfaced", f"Posted again {v['days']} days after it was first shared"
                                 f"{' by the same person' if v['same_person'] else ''}.", lines[:2])
    if fam == "prediction" and len(lines) >= 2:
        return out("resurfaced", f"{L(v['person'])} called it, by their own account, {v['days']} days ahead.",
                   lines[:2])
    if fam == "spread":
        return out("development", f"{v['adopters']} people now use {q(v['expression'])}; {v['adopted_after_seeing']} "
                                  "of them took it up after seeing it in a channel they were in.", lines[:1])
    return None
