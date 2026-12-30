#!/usr/bin/env python3
"""Privacy check for this public repository. Standard library only.

It reads text that is about to become public (staged changes, commits about to
be pushed, the tracked tree, or the whole reachable history) and reports
`where  category` for anything that looks private. It never prints the matched
text, so running it does not copy private material into a terminal or a log.

Two kinds of rule:

- Generic rules, defined here: Discord ids, message links and webhooks, tokens,
  private keys, IP addresses, home directories, email addresses, Tailscale
  names, private files such as .env.
- Private lists, built outside the repository by dev/privacy_build.py from the
  archive and the private lab files: member and channel names, host and user
  names, server-specific vocabulary, hashed phrases (titles, headlines,
  observations, admin queries and notes, and every 8-word window of every
  message), and figures that appeared in draft facts. Only hashes of phrases
  are stored, so the lists themselves cannot be read back as text.

Usage:
  dev/privacy_check.py --staged            staged changes (pre-commit)
  dev/privacy_check.py --range A..B        every commit in a range, and its message (pre-push)
  dev/privacy_check.py --history [REF...]  every commit reachable from REFs (default --all)
  dev/privacy_check.py --tree              all tracked files at HEAD
  dev/privacy_check.py --emit A..B         a range as one diff, for dev/privacy_review.py

Private lists come from $PANOPTIBOT_PRIVACY_DIR, else `git config
panoptibot.privacydir`, else ~/.config/panoptibot-privacy. Without them the
check fails unless PRIVACY_LISTS_OPTIONAL=1 (for machines that never see
server data; the generic rules still run).

A false positive is cleared by adding a line to allow.tsv in the private
directory: `term<TAB>the term` or `line<TAB>sha256 of the stripped line`
(print the hash with --hash-line on the file:line), or `id<TAB>hex` for the
id a term or phrase finding shows after `#` (the hash of the matched words).
--masked shows each flagged line with the matched words blanked, so a finding
can be judged without reading what matched. Exit status 1 when anything is found.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import ipaddress
import os
import re
import subprocess
import sys
import unicodedata
from array import array
from pathlib import Path

WORD = re.compile(r"\w+(?:['’]\w+)*", re.UNICODE)
MAX_TERM_WORDS = 4
PHRASE_MIN, PHRASE_MAX = 3, 12
FIGURE_UNITS = r"days?|weeks?|months?|messages?|reactions?|replies|posts?|people|members?|uses|times|streak"

GENERIC = [
    ("discord-webhook", re.compile(r"discord(?:app)?\.com/api/webhooks/", re.I)),
    ("discord-token", re.compile(r"\b[MNO][A-Za-z\d_-]{23,27}\.[\w-]{6}\.[\w-]{27,}")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("secret", re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\b\s*[=:]\s*['\"]?"
                          r"(?![<$]|\{|changeme|example|placeholder|dummy|test|x{4,})[A-Za-z0-9/+_\-]{16,}")),
    ("tailscale-name", re.compile(r"\b[\w-]+\.[\w-]+\.ts\.net\b", re.I)),
    ("home-path", re.compile(r"/(?:home|Users)/(?!<)[A-Za-z0-9._-]+")),
]
DISCORD_LINK = re.compile(r"discord(?:app)?\.com/channels/[\d/@me]+", re.I)
SNOWFLAKE = re.compile(r"(?<![\w.])\d{17,20}(?![\w])")
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
EMAIL = re.compile(r"\b[\w.+-]+@([\w-]+\.)+[A-Za-z]{2,}\b")
OK_EMAIL = re.compile(r"@(example\.(com|org|net)|anthropic\.com|users\.noreply\.github\.com)$", re.I)
PRIVATE_FILES = re.compile(r"(^|/)(\.env(\..+)?|scope\.local\.toml|.*\.pw|.*\.pem|id_[a-z0-9]+)$")
ALLOWED_FILES = re.compile(r"(^|/)\.env\.example$")


def synthetic_snowflake(s: str) -> bool:
    """Ids in tests are obviously made up: few distinct digits, a counting run, or trailing zeros."""
    return len(set(s)) <= 3 or s in "123456789012345678901234567890" or s.rstrip("0") != s and len(s) - len(s.rstrip("0")) >= 9


def ok_ip(s: str) -> bool:
    try:
        ip = ipaddress.ip_address(s)
    except ValueError:
        return True  # version numbers like 1.2.3.400
    if ip.is_loopback or ip.is_unspecified:
        return True
    return any(ip in ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24"))


def tokens(text: str) -> list[str]:
    return WORD.findall(unicodedata.normalize("NFKC", text).lower().replace("\u2019", "'"))


def phrase_hash(words) -> int:
    return int.from_bytes(hashlib.blake2b(" ".join(words).encode(), digest_size=8).digest(), "little")


def line_hash(line: str) -> str:
    return hashlib.sha256(line.strip().encode()).hexdigest()


class Lists:
    def __init__(self, root: Path | None):
        self.terms: dict[str, str] = {}
        self.phrases = array("Q")
        self.figures: set[int] = set()
        self.allow_terms: set[str] = set()
        self.allow_lines: set[str] = set()
        self.allow_ids: set[str] = set()
        self.loaded = False
        if root is None or not root.is_dir():
            return
        for name, target in (("terms.tsv", "terms"), ("allow.tsv", "allow")):
            p = root / name
            if not p.exists():
                continue
            for raw in p.read_text(encoding="utf-8").splitlines():
                if "\t" not in raw:
                    continue
                kind, value = raw.split("\t", 1)
                if target == "allow":
                    value = value.split("\t")[0]  # anything after a second tab is the reason
                if target == "terms":
                    self.terms[" ".join(tokens(value))] = kind
                elif kind == "term":
                    self.allow_terms.add(" ".join(tokens(value)))
                elif kind == "line":
                    self.allow_lines.add(value.strip())
                elif kind == "id":
                    self.allow_ids.add(value.strip())
        p = root / "phrases.u64"
        if p.exists():
            self.phrases.frombytes(p.read_bytes())
        p = root / "figures.txt"
        if p.exists():
            self.figures = {int(x) for x in p.read_text().split() if x.isdigit()}
        for t in self.allow_terms:
            self.terms.pop(t, None)
        self.loaded = bool(self.terms or len(self.phrases))

    def has_phrase(self, h: int) -> bool:
        i = bisect.bisect_left(self.phrases, h)
        return i < len(self.phrases) and self.phrases[i] == h


def short_id(text: str) -> str:
    return hashlib.blake2b(text.encode(), digest_size=4).hexdigest()


def check_line(line: str, lists: Lists, spans: list | None = None) -> list[str]:
    """Categories found in one line. Term and phrase findings carry an id (a hash of the matched words)
    that allow.tsv can clear; `spans` collects the matched word ranges for --masked."""
    if lists.allow_lines and line_hash(line) in lists.allow_lines:
        return []
    found = [name for name, rx in GENERIC if rx.search(line)]
    for m in DISCORD_LINK.findall(line):
        if any(len(x) >= 15 and not synthetic_snowflake(x) for x in re.findall(r"\d+", m)):
            found.append("discord-link")
            break
    if any(not synthetic_snowflake(m) for m in SNOWFLAKE.findall(line)):
        found.append("discord-id")
    if any(not ok_ip(m) for m in IPV4.findall(line)):
        found.append("ip-address")
    for m in EMAIL.finditer(line):
        if not OK_EMAIL.search(m.group(0)):
            found.append("email")
            break
    words = tokens(line)
    if lists.terms:
        for n in range(1, MAX_TERM_WORDS + 1):
            for i in range(len(words) - n + 1):
                term = " ".join(words[i:i + n])
                kind = lists.terms.get(term)
                if kind and short_id(term) not in lists.allow_ids:
                    found.append(f"{kind}#{short_id(term)}")
                    if spans is not None:
                        spans.append((i, i + n))
    if len(lists.phrases):
        for n in range(PHRASE_MAX, PHRASE_MIN - 1, -1):
            hits = [i for i in range(len(words) - n + 1) if lists.has_phrase(phrase_hash(words[i:i + n]))
                    and short_id(" ".join(words[i:i + n])) not in lists.allow_ids]
            if hits:
                found.append(f"private-phrase#{short_id(' '.join(words[hits[0]:hits[0] + n]))}")
                if spans is not None:
                    spans.extend((i, i + n) for i in hits)
                break
    if lists.figures:
        for m in re.finditer(r"\b(\d[\d,]*)\s+(?:" + FIGURE_UNITS + r")\b", line, re.I):
            if int(m.group(1).replace(",", "")) in lists.figures:
                found.append("member-figure")
                break
    return found


def masked(line: str, spans) -> str:
    """The line with matched words replaced, for reviewing a finding without reading what matched."""
    cut, out, k = {j for a, b in spans for j in range(a, b)}, [], 0
    last = 0
    for m in WORD.finditer(unicodedata.normalize("NFKC", line)):
        out.append(line[last:m.start()] if last <= len(line) else "")
        out.append("###" if k in cut else m.group(0))
        last, k = m.end(), k + 1
    out.append(line[last:])
    text = re.sub(r"###(\W*###)+", "###", "".join(out))
    return text.strip()[:240]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout


def added_lines(diff: str, label: str = ""):
    """Yield (where, line) for every added line of a unified diff; binary additions as their own finding."""
    path, num = None, 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else None
        elif raw.startswith("Binary files ") and " and b/" in raw:
            yield f"{label}{raw.rsplit(' and b/', 1)[1].rsplit(' differ', 1)[0]}:0", None
        elif raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            num = int(m.group(1)) if m else 0
        elif raw.startswith("+") and path:
            yield f"{label}{path}:{num}", raw[1:]
            num += 1
        elif raw.startswith(" "):
            num += 1


SKIP_PATHS = re.compile(r"(^|/)(uv\.lock|package-lock\.json|poetry\.lock)$")
MASK = False


def scan(items, lists: Lists, binary_ok=re.compile(r"\.(png|jpe?g|gif|ico|svg|woff2?)$")):
    results = []
    for where, line in items:
        path = where.split(" ", 1)[-1].rsplit(":", 1)[0]
        if SKIP_PATHS.search(path):
            continue
        if line is None:
            if not binary_ok.search(path):
                results.append((where, ["binary-file"]))
            continue
        spans = []
        found = check_line(line, lists, spans)
        if found:
            results.append((where + ("\n    " + masked(line, spans) if MASK else ""), found))
    return results


def path_findings(paths, label=""):
    return [(f"{label}{p}:0", ["private-file"]) for p in paths if PRIVATE_FILES.search(p) and not ALLOWED_FILES.search(p)]


def commits(rev_args: list[str]):
    out = git("rev-list", "--reverse", *rev_args)
    for sha in out.split():
        msg = git("log", "-1", "--format=%B", sha)
        items = [(f"{sha[:7]} <message>:{i}", l) for i, l in enumerate(msg.splitlines(), 1)]
        diff = git("show", "--format=", "-U0", "--no-color", "--no-renames", sha)
        items += list(added_lines(diff, f"{sha[:7]} "))
        names = git("show", "--format=", "--name-only", "--diff-filter=A", sha).split()
        yield sha, items, names


def private_root() -> Path | None:
    env = os.environ.get("PANOPTIBOT_PRIVACY_DIR")
    if not env:
        try:
            env = git("config", "--get", "panoptibot.privacydir").strip()
        except subprocess.CalledProcessError:
            env = ""
    return Path(os.path.expanduser(env or "~/.config/panoptibot-privacy"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--staged", action="store_true")
    g.add_argument("--range")
    g.add_argument("--history", nargs="*")
    g.add_argument("--tree", action="store_true")
    g.add_argument("--hash-line", metavar="FILE:LINE", help="print the allow.tsv hash of one line")
    g.add_argument("--emit", metavar="RANGE", help="print a range's messages and diffs as one diff (for privacy_review.py)")
    ap.add_argument("--summary", action="store_true", help="counts per category and commit only")
    ap.add_argument("--masked", action="store_true",
                    help="also print each line with the matched words replaced by ### (for triage)")
    a = ap.parse_args(argv)
    global MASK
    MASK = a.masked

    if a.emit:
        for sha, items, _names in commits(a.emit.split()):
            cur = None
            for where, line in items:
                if line is None:
                    continue
                path = where.split(" ", 1)[1].rsplit(":", 1)[0]
                if path != cur:
                    print(f"+++ b/{sha[:7]} {path}\n@@ -0,0 +1 @@")
                    cur = path
                print("+" + line)
        return 0

    if a.hash_line:
        f, n = a.hash_line.rsplit(":", 1)
        print("line\t" + line_hash(Path(f).read_text(encoding="utf-8").splitlines()[int(n) - 1]))
        return 0

    lists = Lists(private_root())
    if not lists.loaded and os.environ.get("PRIVACY_LISTS_OPTIONAL") != "1":
        print("privacy check: private lists not found; build them with dev/privacy_build.py "
              "or set PRIVACY_LISTS_OPTIONAL=1 on a machine that never sees server data", file=sys.stderr)
        return 2

    results = []
    if a.staged:
        results += scan(added_lines(git("diff", "--cached", "-U0", "--no-color", "--no-renames")), lists)
        results += path_findings(git("diff", "--cached", "--name-only", "--diff-filter=A").split())
    elif a.tree:
        files = git("ls-files").splitlines()
        results += path_findings(files)
        for f in files:
            p = Path(f)
            if not p.is_file():
                continue
            data = p.read_bytes()
            if b"\0" in data[:8000]:
                results += scan([(f"{f}:0", None)], lists)
                continue
            results += scan(((f"{f}:{i}", l) for i, l in enumerate(data.decode("utf-8", "replace").splitlines(), 1)), lists)
    else:
        revs = a.range.split() if a.range else (a.history or ["--all"])
        for sha, items, names in commits(revs):
            results += scan(items, lists)
            results += path_findings(names, f"{sha[:7]} ")

    if a.summary:
        from collections import Counter
        cats, where = Counter(), Counter()
        for w, found in results:
            cats.update(f.split("#")[0] for f in found)
            where[w.split(" ", 1)[0] if " " in w else w.rsplit(":", 1)[0]] += 1
        print("categories:", dict(cats.most_common()))
        for w, n in where.most_common():
            print(f"  {w}  {n}")
    else:
        for w, found in results:
            print(f"{w}  {', '.join(found)}")
    if results:
        print(f"privacy check: {len(results)} finding(s); matched text is not shown. "
              "Fix the text, or clear a false positive in allow.tsv (see --help).", file=sys.stderr)
        return 1
    print("privacy check: clean" + ("" if lists.loaded else " (generic rules only)"), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
