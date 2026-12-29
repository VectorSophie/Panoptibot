"""Counts of generated-prose habits in Weekly Observer text. Approximate regular expressions, the same for every
version, so versions can be compared; they are not a quality score and they miss things a reader notices.
Prints and returns counts only, never text."""
from __future__ import annotations

import re

SENT = re.compile(r"(?<=[.!?])\s+(?=[\"'\u201c(]?[A-Z0-9])")
PATTERNS = {
    # "It's not X. It's Y." / "This isn't X, it's Y."
    "not_x_its_y": r"(?:\b(?:is|was|are|were)|'s)(?:n't| not)\b[^.!?]{0,80}[.,;]\s*(?:it|this|that|they)(?:'s|'re| is| was| are| were)\b",
    # "X didn't happen. Y did."
    "didnt_did": r"\b\w+n't\b[^.!?]{0,80}[.!?]\s+[^.!?]{1,60}\b(?:did|does|was|is)\.",
    "list_of_three": r",[^,.;:!?]{1,40},?\s+(?:and|or)\s",
    "no_one_nobody": r"\b(?:no one|nobody|everyone|everybody)\b",
    "personified": r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|the week|the weekend|the chart|"
                   r"the numbers?|the data|the statistics?|the graph|the server|the channel)\s+(?:decided|chose|refused|"
                   r"wanted|knew|insisted|demanded|watched|witnessed|saw|remembers?|forgot|tried|gave up|belonged)\b",
    "bureaucratic": r"\b(?:officially|for the record|on record|the record|documented|recorded|logged|filed|noted|"
                    r"registered|pursuant|committee|administration|archive[sd]?|archivist|warden|ledger|"
                    r"incident report|minutes|statistically|metrics?)\b",
    "self_reference": r"\b(?:the observer|this (?:publication|newsletter|column|issue|report)|your correspondent|"
                      r"we note|the editors?|this desk)\b",
    "stock_opener": r"^(?:this week|another week|last week|it was a week|in a week)\b",
    "em_dash": "\u2014|\u2013| -- ",
    "semicolon": ";",
    "colon": r":(?!\d)",
    "ellipsis": r"\.\.\.|\u2026",
    "exclamation": "!",
}
RX = {k: re.compile(p, re.I | re.M) for k, p in PATTERNS.items()}
DIGIT = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
QUOTE = re.compile(r"[\"\u201c][^\"\u201d]{3,}[\"\u201d]")


def profile(paragraphs: list[str], headline: str = "") -> dict:
    """Counts over the paragraphs of one version of one issue (headline counted separately)."""
    text = "\n\n".join(p for p in paragraphs if p)
    words = len(text.split())
    sents = [s for p in paragraphs if p for s in SENT.split(p.strip()) if s]
    out = {"words": words, "paragraphs": sum(1 for p in paragraphs if p), "sentences": len(sents)}
    for k, rx in RX.items():
        out[k] = len(rx.findall(text)) if k != "stock_opener" else sum(1 for p in paragraphs if p and rx.search(p))
    unquoted = QUOTE.sub(" ", text)
    out["numbers_in_prose"] = len(DIGIT.findall(unquoted))
    out["quotes"] = len(QUOTE.findall(text))
    out["quoted_words_share"] = round(sum(len(q.split()) for q in QUOTE.findall(text)) / words, 3) if words else 0
    out["fragments"] = sum(1 for s in sents if len(s.split()) <= 3)
    out["starts_the_this_it"] = sum(1 for s in sents if re.match(r"[\"'\u201c]?(?:the|this|it|that)\b", s, re.I))
    # a short last sentence after longer ones: the shape of a paragraph built to land a punchline
    closers = 0
    for p in paragraphs:
        ss = [s for s in SENT.split(p.strip()) if s] if p else []
        if len(ss) >= 3:
            mean = sum(len(s.split()) for s in ss[:-1]) / (len(ss) - 1)
            closers += len(ss[-1].split()) <= min(7, mean / 2)
    out["punchline_closers"] = closers
    out["headline_list"] = bool(re.search(r",[^,]+,?\s+and\b", headline or "", re.I))
    out["headline_words"] = len((headline or "").split())
    return out


def per_100(p: dict) -> dict:
    """Rates per 100 words for the habit counts (lengths stay absolute)."""
    keep = ("words", "paragraphs", "sentences", "headline_list", "headline_words", "quoted_words_share")
    w = max(p["words"], 1)
    return {k: (v if k in keep else round(100 * v / w, 2)) for k, v in p.items()}


if __name__ == "__main__":       # self-check on synthetic text
    t = profile(["It's not a bug. It's a feature. Monday decided otherwise.",
                 "The server sent 40 messages, 3 images, and a poll. Officially, nobody asked. Fine."], "A, B, and C")
    assert t["not_x_its_y"] == 1 and t["personified"] == 1 and t["list_of_three"] == 1, t
    assert t["bureaucratic"] == 1 and t["no_one_nobody"] == 1 and t["numbers_in_prose"] == 2 and t["headline_list"], t
    assert t["fragments"] == 4 and t["punchline_closers"] == 1, t
    assert profile(["X didn't happen. Y did."])["didnt_did"] == 1
    print("ok")
