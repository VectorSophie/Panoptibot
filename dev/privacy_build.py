#!/usr/bin/env python3
"""Build the private lists that dev/privacy_check.py uses. Run on the GPU host, where the archive and the
private lab files are; copy the output directory to every machine that commits (mode 0700).

Reads the archive only through v_messages, v_members and v_channels, and the analysis tables' generated
titles and descriptions. Prints counts only. Writes:

  terms.tsv     category<TAB>term: member and channel names, server vocabulary, plus --extra lines
  phrases.u64   sorted 8-byte hashes of phrases (see privacy_check.phrase_hash)
  figures.txt   integers that appeared in draft facts about a person

Usage (env ANALYSIS_DATABASE_URL):
  python dev/privacy_build.py --out DIR --lab PRIVATE_LAB_DIR [--extra hosts.tsv] [--repo .]
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from array import array
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from privacy_check import PHRASE_MAX, PHRASE_MIN, phrase_hash, tokens  # noqa: E402

URL = re.compile(r"https?://\S+|<[@#:!&a-z0-9_]+>|\b\w+\.(com|net|org|io|gg|tv|be)\b\S*", re.I)
WINDOW = 8
TERM_MIN_USES, TERM_MIN_AUTHORS, TERM_MIN_LEN = 15, 3, 4
RARE = 20
DICT_FILES = (*filter(None, os.environ.get("PRIVACY_DICT", "").split(":")),
              "/usr/share/dict/american-english", "/usr/share/dict/british-english", "/usr/share/dict/words")


def dictionary() -> set[str]:
    words = set()
    for f in DICT_FILES:
        if os.path.exists(f):
            words |= {w.strip().lower().replace("'s", "") for w in open(f, encoding="utf-8", errors="ignore")}
    if not words:
        sys.exit("no word list found; install wamerican or set PRIVACY_DICT=path[:path]")
    return words


def code_identifiers(repo: Path) -> set[str]:
    """Names used in the repository's Python code (not comments, docstrings or strings): technical vocabulary."""
    names = set()
    for p in repo.rglob("*.py"):
        if ".venv" in p.parts or "node_modules" in p.parts:
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for n in ast.walk(tree):
            for s in (getattr(n, "id", None), getattr(n, "attr", None), getattr(n, "name", None), getattr(n, "arg", None)):
                if isinstance(s, str):
                    names.update(tokens(s.replace("_", " ")))
                    names.add(s.lower())
    return names


def repo_py_windows(repo: Path) -> dict[int, str]:
    """Phrase hashes present in tracked Python files: prompts and code text that lab files repeat."""
    seen = {}
    for p in repo.rglob("*.py"):
        if ".venv" in p.parts:
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            w = tokens(line)
            for n in range(PHRASE_MIN, min(PHRASE_MAX, len(w)) + 1):
                for i in range(len(w) - n + 1):
                    seen.setdefault(phrase_hash(w[i:i + n]), str(p.relative_to(repo)))
    return seen


def wordy(w: list[str], need: int) -> bool:
    """Enough real words that a match means text, not dates, ids or command lines."""
    return sum(1 for t in w if t.isalpha() and len(t) >= 3) >= need


def lab_strings(lab: Path):
    """Every string in the private lab files: drafts, observations, admin queries and notes, examples."""
    for p in lab.rglob("*"):
        if not p.is_file() or p.stat().st_size > 200_000_000:
            continue
        suf = p.suffix.lower()
        try:
            if suf == ".json":
                yield from (s for s in walk(json.loads(p.read_text(encoding="utf-8"))))
            elif suf == ".jsonl":
                for line in p.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        yield from walk(json.loads(line))
            elif suf in (".txt", ".csv", ".tsv"):
                yield from p.read_text(encoding="utf-8", errors="ignore").splitlines()
            # HTML pages are renderings of the JSON next to them plus repository templates: skipped.
        except (ValueError, UnicodeDecodeError):
            continue


def walk(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield from walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from walk(v)


def lab_figures(lab: Path) -> set[int]:
    figs = set()
    for p in lab.rglob("issue.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        for c in d.get("candidates", []) + d.get("facts", []):
            v = c.get("values") or {}
            if not (v.get("person") or v.get("people") or c.get("people")):
                continue
            for x in v.values():
                if isinstance(x, int) and not isinstance(x, bool) and x >= 25 and x % 5 and not 2000 <= x <= 2100:
                    figs.add(x)
    return figs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--lab", required=True)
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--extra", help="private file of category<TAB>term lines (hosts, user names)")
    a = ap.parse_args()
    import psycopg

    out, lab, repo = Path(a.out), Path(a.lab), Path(a.repo)
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    words = dictionary()
    idents = code_identifiers(repo)
    hashes: set[int] = set()

    def add_string(s: str, whole=True):
        w = tokens(URL.sub(" ", s))
        if whole and PHRASE_MIN <= len(w) <= PHRASE_MAX and wordy(w, 2):
            hashes.add(phrase_hash(w))
        for i in range(len(w) - WINDOW + 1):
            if wordy(w[i:i + WINDOW], 3):
                hashes.add(phrase_hash(w[i:i + WINDOW]))

    uses, authors, short = Counter(), defaultdict(set), []
    with psycopg.connect(os.environ["ANALYSIS_DATABASE_URL"]) as c:
        with c.cursor(name="privacy") as cur:
            cur.itersize = 5000
            cur.execute("SELECT author_id, content FROM v_messages WHERE content <> ''")
            n = 0
            for author, content in cur:
                n += 1
                w = tokens(URL.sub(" ", content))
                for t in set(w):
                    uses[t] += 1
                    if len(authors[t]) < TERM_MIN_AUTHORS:
                        authors[t].add(author)
                for i in range(len(w) - WINDOW + 1):
                    if wordy(w[i:i + WINDOW], 3):
                        hashes.add(phrase_hash(w[i:i + WINDOW]))
                if 4 <= len(w) < WINDOW and wordy(w, 2):
                    short.append(w)
        print("messages", n, "window hashes", len(hashes))
        for w in short:
            if any(uses[t] < RARE and t not in words and not t.isdigit() for t in w):
                hashes.add(phrase_hash(w))
        print("with rare short messages", len(hashes))
        for q in ("SELECT title FROM analysis.conversations WHERE title IS NOT NULL",
                  "SELECT description FROM analysis.conversations WHERE description IS NOT NULL",
                  "SELECT title FROM analysis.subtopics WHERE title IS NOT NULL"):
            for (s,) in c.execute(q):
                add_string(s)
        print("with generated titles and descriptions", len(hashes))
        members = [r[0] for r in c.execute("SELECT display_name FROM v_members WHERE display_name IS NOT NULL")]
        channels = [r[0] for r in c.execute("SELECT name FROM v_channels WHERE name IS NOT NULL")]

    lab_hashes: set[int] = set()
    for s in lab_strings(lab):
        w = tokens(URL.sub(" ", s))
        if PHRASE_MIN <= len(w) <= PHRASE_MAX and wordy(w, 2):
            lab_hashes.add(phrase_hash(w))
        for i in range(len(w) - WINDOW + 1):
            if wordy(w[i:i + WINDOW], 3):
                lab_hashes.add(phrase_hash(w[i:i + WINDOW]))
    code = repo_py_windows(repo)
    dropped = Counter(code[h] for h in lab_hashes if h in code and h not in hashes)
    lab_hashes = {h for h in lab_hashes if h not in code}
    print("lab phrase hashes", len(lab_hashes), "dropped as present in repo Python files:", sum(dropped.values()))
    for f, k in dropped.most_common(15):
        print(f"  {k:6d}  {f}")
    hashes |= lab_hashes

    terms = {}
    for name in members:
        full = " ".join(tokens(name))
        if len(full) >= TERM_MIN_LEN and full not in words and full not in idents:
            terms[full] = "member-name"
        for t in tokens(name):
            if len(t) >= 5 and t not in words and t not in idents and not t.isdigit():
                terms.setdefault(t, "member-name")
    for name in channels:
        toks = tokens(name.replace("-", " "))
        if any(t not in words and t not in idents and len(t) >= TERM_MIN_LEN and not t.isdigit() for t in toks):
            terms[" ".join(toks)] = "channel-name"
    server = 0
    for t, k in uses.items():
        if (k >= TERM_MIN_USES and len(authors[t]) >= TERM_MIN_AUTHORS and len(t) >= TERM_MIN_LEN
                and t not in words and t not in idents and not any(ch.isdigit() for ch in t) and "'" not in t):
            if t not in terms:
                terms[t] = "server-term"
                server += 1
    if a.extra:
        for line in Path(a.extra).read_text(encoding="utf-8").splitlines():
            if "\t" in line:
                kind, term = line.split("\t", 1)
                terms[" ".join(tokens(term))] = kind
    cats = Counter(terms.values())
    print("terms", dict(cats))

    (out / "terms.tsv").write_text("".join(f"{k}\t{t}\n" for t, k in sorted(terms.items())), encoding="utf-8")
    arr = array("Q", sorted(hashes))
    (out / "phrases.u64").write_bytes(arr.tobytes())
    figs = lab_figures(lab)
    (out / "figures.txt").write_text("\n".join(map(str, sorted(figs))) + "\n")
    print("phrases", len(arr), "figures", len(figs))
    for f in out.iterdir():
        os.chmod(f, 0o600)


if __name__ == "__main__":
    main()
