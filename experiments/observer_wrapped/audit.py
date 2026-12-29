"""Screening enforcement and the second opinion's disagreements, over every stored issue (prints counts only).

enforcement   in the drafts, the baseline and every variant: does any text section or card draw on a candidate the
              screen kept out, show a line the screen marked not to be quoted, or quote words found only in such
              material? A quotation is matched against the item's allowed lines, then against everything kept out.
disagreements the candidates the first screen kept out that a repeat (the second opinion) found publishable: their
              categories against all kept-out candidates, how many repeats agreed, and their kind. The second opinion
              is a model's, not ground truth; this only says where human marks would be most informative.

Env: OBSERVER_DIR.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

from panoptibot.observer import issue as OI
from panoptibot.observer import writer as W

QUOTE = re.compile(r"[\"\u201c]([^\"\u201d]{8,})[\"\u201d]")


def enforcement(root: Path) -> dict:
    out = Counter()
    for store in OI.stores(root):
        for issue in OI.history(store, "\uffff"):
            cands = {c["key"]: c for c in issue["candidates"]}
            kept_out = {k for k, c in cands.items() if c["screen"] and not c["screen"].get("publishable")}
            unsafe_ids = {l["id"] for c in cands.values() for l in c["lines"]
                          if l["n"] in set((c["screen"] or {}).get("unsafe_lines") or [])}
            blocked_text = [W._norm(l["text"]) for k in kept_out for l in cands[k]["lines"]]
            pieces = [(s.get("items") or [s["item"]], s.get("body", ""), []) for s in issue["text"]["sections"]
                      if s.get("body") and not s.get("dropped")]
            pieces += [(k.get("items", []), k.get("text", ""), k.get("lines", [])) for k in issue.get("cards", [])
                       if k.get("ok") and not k.get("withdrawn")]
            for items, text, lines in pieces:
                out["pieces"] += 1
                out["draws_on_kept_out_item"] += bool(set(items) & kept_out)
                out["shows_unsafe_line"] += sum(l["id"] in unsafe_ids for l in lines)
                allowed = [W._norm(l["text"]) for k in items if k in cands for l in cands[k]["lines"]]
                for q in QUOTE.findall(text):
                    nq = W._norm(q)
                    out["quotations"] += 1
                    if not any(nq in a for a in allowed) and any(nq in b for b in blocked_text):
                        out["quotes_kept_out_material"] += 1
    return dict(out)


def disagreements(root: Path) -> dict:
    cats_all, cats_dis, agree, kinds = Counter(), Counter(), Counter(), Counter()
    for issue in OI.history(root, "\uffff"):
        for c in issue["candidates"]:
            if not (c["screen"] and not c["screen"].get("publishable")):
                continue
            cats = c["screen"].get("categories") or ["unspecified"]
            cats_all.update(cats)
            reps = c.get("screen_repeats") or []
            if any(reps):
                cats_dis.update(cats)
                agree[f"{sum(reps)}_of_{len(reps)}_publishable"] += 1
                kinds[c["kind"]] += 1
    share = {k: f"{cats_dis[k]}/{cats_all[k]}" for k in sorted(cats_all, key=lambda k: -cats_all[k])}
    return {"disagreements": sum(agree.values()), "repeats": dict(agree), "kinds": dict(kinds),
            "by_category_disagreeing_of_kept_out": share}


if __name__ == "__main__":
    r = Path(os.environ["OBSERVER_DIR"]).expanduser()
    if len(sys.argv) > 1 and sys.argv[1] == "disagreements":
        print(json.dumps(disagreements(r)))
    else:
        print(json.dumps(enforcement(r)))
