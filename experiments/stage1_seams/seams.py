"""Stage 1 seams audit (bounded, read-only; prints counts only).

Stage 1 assigns history from 2026-10-01 in parallel lanes cut every LANE_DAYS from that date (UTC, as --from is
parsed). A lane starts without the conversations running before it, so a reply crossing a cut may land in a
different conversation from its parent until finish_lanes rebuilds the first SEAM_REBUILD messages after each cut,
which happens when every lane of the stage is done. This measures, before and after that reconciliation:

  splits       explicit replies (parent and reply assigned, same channel) in a different conversation from their
               parent, by whether they cross a cut and by the time between them
  resumed      conversations that continue after a silence of six hours or more, and how many straddle a cut
  corrections  admin and audit corrections by status, and whether the assignments they pinned are still in place
  references   conversation ids the Observer drafts, baselines, references and Chronicle snapshots point to:
               how many are retired now and how many of those have a successor in lineage

Writes OBSERVER_DIR/../stage1/seams-<date>.json and seams-<date>.html (private: the crossing replies with their
text and conversations). Env: ANALYSIS_ENV_FILE, OBSERVER_DIR, SERVER_TZ.
"""
from __future__ import annotations

import html
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
from dotenv import load_dotenv

load_dotenv(os.environ.get("ANALYSIS_ENV_FILE", ".env.analysis"))

from panoptibot.analysis.pipeline import LANE_DAYS      # noqa: E402

START = datetime(2026, 10, 1, tzinfo=UTC)
BUCKETS = ((0, 300, "under 5 min"), (300, 3600, "5 to 60 min"), (3600, 6 * 3600, "1 to 6 h"),
           (6 * 3600, 86400, "6 to 24 h"), (86400, 10 ** 9, "over a day"))
E = lambda s: html.escape(str(s))                      # noqa: E731


def _write(path: Path, data: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)


def referenced(root: Path) -> dict[str, set[int]]:
    """Conversation ids each private product points to."""
    out: dict[str, set[int]] = defaultdict(set)
    for p in root.rglob("issue.json"):
        where = "baselines and variants" if ("baselines" in p.parts or "variants" in p.parts) else "drafts"
        for c in json.loads(p.read_text()).get("candidates", []):
            if c.get("kind") == "incident":
                out[where].update(c.get("conversations") or [])
    if (root / "references.json").exists():
        for r in json.loads((root / "references.json").read_text()):
            if r["key"].startswith("conv:"):
                out["references"].add(int(r["key"].split(":")[1]))
    for p in (root / "chronicle").glob("*.json"):
        for e in json.loads(p.read_text()).get("events", []):
            if str(e.get("key", "")).startswith("conv:"):
                out["chronicle"].add(int(e["key"].split(":")[1]))
    return out


def main() -> None:
    root = Path(os.environ["OBSERVER_DIR"])
    cuts = [START + timedelta(days=LANE_DAYS * k) for k in range(1, 8)]
    crossing = lambda pt, at: next((x for x in cuts if pt < x <= at), None)  # noqa: E731
    with psycopg.connect(os.environ["ANALYSIS_DATABASE_URL"]) as c:
        rows = c.execute("""SELECT m.id, p.id, m.created_at, p.created_at, a.conversation_id, b.conversation_id,
                                   m.channel_id
            FROM v_messages m JOIN v_messages p ON p.id = m.reply_to_id AND p.channel_id = m.channel_id
            JOIN analysis.assignments a ON a.message_id = m.id JOIN analysis.assignments b ON b.message_id = p.id
            WHERE m.created_at >= %s""", (START,)).fetchall()
        table = defaultdict(lambda: [0, 0])
        cases = []
        for mid, pid, at, pt, ca, cb, ch in rows:
            gap = (at - pt).total_seconds()
            b = next(name for lo, hi, name in BUCKETS if lo <= gap < hi)
            x = crossing(pt, at)
            key = ("crossing a cut" if x else "elsewhere", b)
            table[key][0] += 1
            table[key][1] += ca != cb
            if x:
                cases.append((pid, mid, cb, ca, x))
        conv_times = defaultdict(list)
        for cid, at in c.execute("""SELECT a.conversation_id, m.created_at FROM analysis.assignments a
                JOIN v_messages m ON m.id = a.message_id WHERE m.created_at >= %s ORDER BY 2""", (START,)):
            conv_times[cid].append(at)
        resumed = straddle = 0
        for ts in conv_times.values():
            gaps = [(a, b) for a, b in zip(ts, ts[1:]) if b - a >= timedelta(hours=6)]
            if gaps:
                resumed += 1
                straddle += any(crossing(a, b) for a, b in gaps) or any(ts[0] < x <= ts[-1] for x in cuts)
        corr = Counter((op, status, origin) for op, status, origin in
                       c.execute("SELECT op, status, origin FROM analysis.corrections").fetchall())
        pinned = c.execute("""SELECT count(*), count(*) FILTER (WHERE k.status = 'active')
            FROM analysis.assignments a JOIN analysis.corrections r ON r.id = a.pinned_by
            JOIN analysis.conversations k ON k.id = a.conversation_id WHERE r.status = 'accepted'""").fetchone()
        status = dict(c.execute("SELECT id, status FROM analysis.conversations").fetchall())
        succ = {p for (p,) in c.execute("SELECT DISTINCT predecessor_id FROM analysis.lineage")}
        refs = {}
        for where, ids in referenced(root).items():
            retired = [i for i in ids if status.get(i) == "retired"]
            refs[where] = {"conversations": len(ids), "retired": len(retired),
                           "retired_with_successor": sum(1 for i in retired if i in succ),
                           "missing": sum(1 for i in ids if i not in status)}
        text = {}
        ids = sorted({i for p, m, *_ in cases for i in (p, m)})
        if ids:
            text = {i: (a, t) for i, a, t in c.execute(
                "SELECT m.id, u.display_name, m.content FROM v_messages m JOIN v_members u ON u.id = m.author_id"
                " WHERE m.id = ANY(%s)", (ids,)).fetchall()}
        runs = c.execute("SELECT max(id) FROM analysis.runs").fetchone()[0]
    result = {"asof": datetime.now(UTC).isoformat(timespec="minutes"), "latest_run": runs, "lane_days": LANE_DAYS,
              "splits": {f"{w} | {b}": {"replies": n, "split": s} for (w, b), (n, s) in sorted(table.items())},
              "crossing_total": [sum(v[0] for k, v in table.items() if k[0] == "crossing a cut"),
                                 sum(v[1] for k, v in table.items() if k[0] == "crossing a cut")],
              "resumed_conversations": resumed, "resumed_straddling_a_cut": straddle,
              "corrections": {"|".join(k): v for k, v in corr.items()},
              "pinned_assignments": {"total": pinned[0], "in_active_conversations": pinned[1]},
              "references": refs}
    out = root.parent / "stage1"
    out.mkdir(mode=0o700, exist_ok=True)
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    _write(out / f"seams-{day}.json", json.dumps(result, indent=1))
    rows_html = "".join(
        f"<tr><td>{x:%Y-%m-%d}</td><td>{'split' if cb != ca else 'joined'}</td><td>{cb} / {ca}</td>"
        f"<td><b>{E(text.get(p, ('?', ''))[0])}</b>: {E((text.get(p, ('', '')) [1] or '')[:200])}<br>"
        f"<b>{E(text.get(m, ('?', ''))[0])}</b>: {E((text.get(m, ('', ''))[1] or '')[:200])}</td></tr>"
        for p, m, cb, ca, x in cases)
    _write(out / f"seams-{day}.html", f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Stage 1 seams (private)</title>
<style>body{{font:15px/1.4 system-ui,sans-serif;max-width:1000px;margin:24px auto}}td{{border-bottom:1px solid #eee;padding:4px;vertical-align:top}}</style></head>
<body><h1>Replies crossing a lane cut <small>(private, {E(result['asof'])}, after run {runs})</small></h1>
<p>Parent and reply, with the conversation each is assigned to (parent / reply).</p><table>{rows_html}</table></body></html>""")
    print(json.dumps({k: v for k, v in result.items()}, default=str))


if __name__ == "__main__":
    sys.exit(main())
