"""Review notes for the analytical reports (Lore Evolution, Chronicle, Culture Atlas, Discoveries) and the style comparison,
saved from their pages.

Notes are an admin's labels: kept beside the reports in OBSERVER_DIR/review_notes/<page>.json (private files),
never generated, and never inferred from silence. Each report run prunes notes whose item no longer exists in the
views (an expression no longer used, a conversation gone), since a note may describe withdrawn material. Draft
issues keep their notes inside issue.json (issue.notes). Nothing here prints text.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

PAGES = {"lore": ("lore",), "chronicle": ("chronicle",), "atlas": ("atlas",), "style": ("style",),   # page -> kinds
         "formats": ("formats",), "models": ("models",),                                    # of marks it has
         "discoveries": ("discovery",)}


def _path(root: Path, page: str) -> Path:
    d = root / "review_notes"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d / f"{page}.json"


def _save(path: Path, entries: list) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(entries, f, ensure_ascii=False, indent=1)


def load(root: Path, page: str) -> list[dict]:
    p = root / "review_notes" / f"{page}.json"
    return json.loads(p.read_text()) if p.exists() else []


def store(root: Path, data: dict, who: str) -> dict:
    page = data.get("page")
    if page not in PAGES:
        raise ValueError(f"not a report page: {page!r}")
    entry = {"by": who, "at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
             **{k: v for k, v in data.items() if k in PAGES[page] and isinstance(v, dict)}}
    entries = load(root, page) + [entry]
    _save(_path(root, page), entries)
    return {"page": page, "entries": len(entries), **{k: len(v) for k, v in entry.items() if isinstance(v, dict)}}


def prune(root: Path, page: str, keep: set[str]) -> int:
    """Remove notes about items not in `keep` (the report's current items, which exist only through the views)."""
    entries, gone = load(root, page), 0
    for e in entries:
        for kind in PAGES[page]:
            marks = e.get(kind, {})
            stale = [k for k in marks if k not in keep and k != "page"]
            gone += len(stale)
            for k in stale:
                del marks[k]
    if gone:
        _save(_path(root, page), entries)
    return gone
