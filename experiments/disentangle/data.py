"""Loaders that turn benchmark files and Discord views into one message format.

Message = dict(idx, id, author, name, t, text, reply_to, mentions, media, annotated)
  idx       position in the stream (int); links use idx
  t         seconds (float); IRC has minute resolution
  reply_to  idx of an explicitly replied-to message, or None
  mentions  author keys addressed or @mentioned
  annotated True when the message is evaluated (IRC: has gold links; Discord: inside the pinned sample)

Discord content is private: loaders write it only under PRIVATE_DIR and never print it.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

LAB = Path(os.environ.get("PB_LAB", Path(__file__).resolve().parent.parent))  # lab root; code lives in <lab>/code
PRIVATE_DIR = LAB / "private"
IRC_DIR = LAB / "benchmarks/irc-disentanglement/data"

_IRC_LINE = re.compile(r"^\[(\d\d):(\d\d)\] <([^>]+)> ?(.*)$")
_IRC_SYS = re.compile(r"^\[(\d\d):(\d\d)\] (.*)$")


def load_irc(split: str = "test") -> list[dict]:
    """One entry per annotated file: messages (context + annotated), gold links, evaluated idxs."""
    out = []
    for ann in sorted((IRC_DIR / split).glob("*.annotation.txt")):
        stem = ann.name.replace(".annotation.txt", "")
        lines = (IRC_DIR / split / f"{stem}.ascii.txt").read_text(errors="replace").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        nicks, msgs, day_offset, last_min = set(), [], 0, -1
        for k, line in enumerate(lines):
            m = _IRC_LINE.match(line)
            if m:
                hh, mm, nick, text = m.groups()
                nicks.add(nick)
            else:
                s = _IRC_SYS.match(line)
                hh, mm, nick, text = (s.group(1), s.group(2), "=SYSTEM=", s.group(3)) if s else ("00", "00", "=SYSTEM=", line)
            minute = int(hh) * 60 + int(mm)
            if minute < last_min:
                day_offset += 24 * 60
            last_min = minute
            msgs.append({"idx": k, "id": f"{stem}:{k}", "author": nick, "name": nick, "t": 60.0 * (minute + day_offset),
                         "text": text, "reply_to": None, "mentions": [], "media": False, "annotated": False})
        for m in msgs:  # IRC addressing: "nick: ..." or "nick, ..." at the start of the message
            first = re.split(r"[:,\s]", m["text"].strip(), maxsplit=1)[0] if m["text"].strip() else ""
            if first in nicks and first != m["author"]:
                m["mentions"] = [first]
        gold = set()
        for row in ann.read_text().split("\n"):
            parts = row.split()
            if len(parts) >= 2:
                parent, child = int(parts[0]), int(parts[1])
                gold.add((child, parent))
                msgs[child]["annotated"] = True
        out.append({"name": stem, "messages": msgs, "gold": gold,
                    "eval_ids": sorted({c for c, _ in gold})})
    return out


SAMPLES_SQL = """
SELECT m.id, m.author_id, m.created_at, m.content, m.reply_to_id, m.mention_ids,
       COALESCE(jsonb_array_length(m.attachment_meta), 0) + COALESCE(cardinality(m.sticker_ids), 0) AS media
FROM v_messages m
WHERE m.channel_id = %s AND m.created_at BETWEEN %s::timestamptz - make_interval(mins => %s) AND %s
ORDER BY m.created_at, m.id
"""


def _ml_url() -> str:
    env = Path.home() / "panoptibot/.env.watchdog"
    for line in env.read_text().splitlines():
        if line.startswith("WATCHDOG_DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("ML role URL not found")


def fetch_discord_samples(samples_file: Path, context_minutes: int = 120) -> None:
    """Pull the pinned samples (plus preceding context) through the ML role and write private JSONL."""
    import psycopg

    PRIVATE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(PRIVATE_DIR, 0o700)
    with psycopg.connect(_ml_url()) as conn:
        members = {}
        cols = [d.name for d in conn.execute("SELECT * FROM v_members LIMIT 0").description]
        name_col = next((c for c in ("display_name", "global_name", "nick", "username", "name") if c in cols), None)
        id_col = "id" if "id" in cols else ("user_id" if "user_id" in cols else cols[0])
        if name_col:
            for uid, name in conn.execute(f"SELECT {id_col}, {name_col} FROM v_members"):
                members[uid] = name
        for line in samples_file.read_text().split("\n"):
            if not line.strip():
                continue
            name, channel, start, end, _n = line.split()
            rows = conn.execute(SAMPLES_SQL, (int(channel), start, context_minutes, end)).fetchall()
            t_start = datetime.fromisoformat(start)
            msgs, by_id = [], {}
            for k, (mid, author, created, content, reply_to, mentions, media) in enumerate(rows):
                by_id[mid] = k
                msgs.append({"idx": k, "id": str(mid), "author": str(author), "name": members.get(author, f"user{len(msgs)}"),
                             "t": created.timestamp(), "text": content or "", "reply_to": by_id.get(reply_to),
                             "reply_to_id": str(reply_to) if reply_to else None,
                             # opted-out users are absent from v_members: drop their ids from mentions
                             "mentions": [str(u) for u in (mentions or []) if u in members],
                             "media": bool(media), "annotated": created >= t_start, "ts": created.isoformat()})
            path = PRIVATE_DIR / f"{name}.jsonl"
            with open(path, "w") as f:
                for m in msgs:
                    f.write(json.dumps(m, ensure_ascii=False) + "\n")
            os.chmod(path, 0o600)
            n_ann = sum(m["annotated"] for m in msgs)
            n_reply = sum(m["reply_to"] is not None for m in msgs if m["annotated"])
            print(f"{name}: {len(msgs)} messages ({n_ann} in sample, {len(msgs) - n_ann} context), "
                  f"{n_reply} explicit replies, {len({m['author'] for m in msgs})} authors")


def load_discord(name: str, masked: bool = False) -> dict:
    """masked: hide explicit reply metadata so replies become held-out evidence of implicit linking. The reply
    target moves to `gold_reply`, and the reply ping (the parent author in `mentions`) is removed too."""
    msgs = [json.loads(line) for line in open(PRIVATE_DIR / f"{name}.jsonl")]
    if masked:
        for m in msgs:
            if m["reply_to"] is not None:
                m["gold_reply"] = m["reply_to"]
                m["mentions"] = [a for a in m["mentions"] if a != msgs[m["reply_to"]]["author"]]
            m["reply_to"] = None
        name += ".masked"
    return {"name": name, "messages": msgs, "gold": None, "eval_ids": [m["idx"] for m in msgs if m["annotated"]]}


def load_dataset(name: str) -> list[dict]:
    """irc-train / irc-dev / irc-test, discord (all pinned samples) or discord-masked (reply metadata hidden)."""
    if name.startswith("irc-"):
        return load_irc(name[4:])
    if name in ("discord", "discord-masked"):
        return [load_discord(p.stem, name == "discord-masked") for p in sorted(PRIVATE_DIR.glob("sample*.jsonl"))]
    raise ValueError(name)


if __name__ == "__main__":
    import sys

    if sys.argv[1:2] == ["fetch"]:
        fetch_discord_samples(Path(sys.argv[2]))
    else:
        files = load_irc("test")
        n = sum(len(f["eval_ids"]) for f in files)
        multi = sum(1 for f in files for c in f["eval_ids"] if sum(1 for x, _ in f["gold"] if x == c) > 1)
        print(f"IRC test: {len(files)} files, {n} annotated messages, {multi} with multiple parents")
