"""Choose extra evaluation windows in the main sample channel. Prints counts only; writes a private samples file.

  python pick_windows.py sessions  OUT NAME         one 4-day window, as many activity sessions as possible (sample3)
  python pick_windows.py longrange OUT NAME1 NAME2 ...   1,500-message windows from the last 120 days with the most
                                                    explicit replies to a parent more than 40 messages back

Windows never overlap the existing samples. Selecting windows for long-range replies gives the masked-reply test
statistical power; it is a test-set choice, not tuning (no parameter is fitted on Discord).
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta

import psycopg

from data import PRIVATE_DIR, _ml_url

SIZE = 1500


def existing():
    spans = []
    for p in PRIVATE_DIR.glob("samples*.txt"):
        for line in p.read_text().split("\n"):
            if line.strip():
                _, _, a, b, _ = line.split()
                spans.append((datetime.fromisoformat(a) - timedelta(hours=2), datetime.fromisoformat(b)))
    return spans


def main(mode, out, names):
    channel = int((PRIVATE_DIR / "samples.txt").read_text().split()[1])
    with psycopg.connect(_ml_url()) as c:
        rows = c.execute("SELECT id, created_at, reply_to_id FROM v_messages WHERE channel_id=%s AND created_at > now() - interval '120 days' "
                         "ORDER BY created_at, id", (channel,)).fetchall()
    pos = {r[0]: k for k, r in enumerate(rows)}
    ts = [r[1] for r in rows]
    taken = existing()
    free = lambda i, j: not any(ts[i] <= b and a <= ts[j] for a, b in taken)  # noqa: E731
    lines = []
    for name in names:
        best = None
        for i in range(0, len(rows) - SIZE, 25):
            j = i + SIZE - 1
            if not free(i, j):
                continue
            if mode == "sessions":
                if ts[j] - ts[i] > timedelta(days=4):
                    continue
                key = sum((ts[k + 1] - ts[k]).total_seconds() > 1800 for k in range(i, j))
            else:
                key = sum(1 for k in range(i, j + 1) if rows[k][2] in pos and i <= pos[rows[k][2]] < k - 40)
            if best is None or key > best[0]:
                best = (key, i, j)
        key, i, j = best
        taken.append((ts[i] - timedelta(hours=2), ts[j]))
        lines.append(f"{name} {channel} {ts[i].isoformat()} {ts[j].isoformat()} {SIZE}")
        print(f"{name}: {SIZE} messages over {(ts[j] - ts[i]).total_seconds() / 86400:.1f} d, score {key}")
    p = PRIVATE_DIR / out
    p.write_text("\n".join(lines) + "\n")
    os.chmod(p, 0o600)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3:])
