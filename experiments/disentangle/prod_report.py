"""Private report of what the production pipeline understands (spec 2, stages 2 and 3): its conversations with
titles, descriptions, members and subtopics; explicit reply edges between conversations; judged relations with their
cited evidence; the spike's run and production side by side on sample1; and examples of large, fragmented and
ambiguous cases. It shows actual production output from the analysis store, not a reconstruction.

Reads the store as the GPU-host role (ANALYSIS_DATABASE_URL from ~/panoptibot/.env.analysis unless set) and the
pinned samples from private/. Writes private/production.html (0600). Prints counts only.

  PYTHONPATH=~/panoptibot python prod_report.py [--sample sample1] [--prod-run private/prod.sample1.<rev>.json]
"""
from __future__ import annotations

import argparse
import html
import json
import os
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from data import PRIVATE_DIR, load_dataset

E = html.escape
SPIKE_RUN = "llm.Qwen4-35B-A3B.discord.prev40.subs5.think.json"
CSS = """body{font:14px/1.45 system-ui,sans-serif;max-width:1180px;margin:2em auto;padding:0 1em;color:#222}
h2{margin-top:2.2em;border-bottom:1px solid #ccc}h3{margin:1.4em 0 .3em}.muted{color:#777}.small{font-size:12px}
table{border-collapse:collapse;margin:.5em 0}td,th{border:1px solid #ddd;padding:3px 7px;text-align:left;vertical-align:top}
.card{border:1px solid #ddd;border-radius:6px;padding:.6em .9em;margin:.7em 0}.m{margin:1px 0;padding:1px 4px;border-left:4px solid #ccc}
.hit{background:#fff6d5}.diff{background:#ffe3e0}.tag{display:inline-block;padding:0 5px;border-radius:3px;font-size:11px;background:#eee;margin-right:3px}
details>summary{cursor:pointer}.lane{display:grid;grid-template-columns:70px 70px 1fr;gap:0 8px}"""


def color(key) -> str:
    return f"hsl({(hash(str(key)) * 47) % 360},55%,62%)"


def when(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%d %H:%M")


def url() -> str:
    if os.environ.get("ANALYSIS_DATABASE_URL"):
        return os.environ["ANALYSIS_DATABASE_URL"]
    for line in open(Path.home() / "panoptibot" / ".env.analysis"):
        if line.startswith("ANALYSIS_DATABASE_URL="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("ANALYSIS_DATABASE_URL is not set")


class Store:
    """Everything the report needs from the store, loaded once."""

    def __init__(self, conn: psycopg.Connection) -> None:
        q = lambda sql, *a: conn.execute(sql, a).fetchall()  # noqa: E731
        self.containers = [r[0] for r in q(
            "SELECT m.channel_id FROM analysis.assignments a JOIN v_messages m ON m.id = a.message_id"
            " GROUP BY 1 ORDER BY count(*) DESC")]
        self.label = {c: chr(ord("A") + k) if k < 26 else str(k) for k, c in enumerate(self.containers)}
        rows = q("SELECT m.id, m.channel_id, u.display_name, m.created_at, COALESCE(m.content, ''), m.reply_to_id,"
                 " a.conversation_id, a.decision, a.flags, a.reason, a.evidence->>'historical', a.pinned_by"
                 " FROM analysis.assignments a JOIN v_messages m ON m.id = a.message_id"
                 " JOIN v_members u ON u.id = m.author_id ORDER BY m.id")
        self.msg = {r[0]: dict(zip(("id", "container", "author", "at", "text", "reply_to", "conv", "decision",
                                    "flags", "reason", "historical", "pinned"), r)) for r in rows}
        self.members: dict[int, list[int]] = defaultdict(list)
        for m in self.msg.values():
            self.members[m["conv"]].append(m["id"])
        self.conv = {r[0]: dict(zip(("id", "container", "status", "title", "description", "sources", "stale",
                                     "coherent_by"), r))
                     for r in q("SELECT id, container_id, status, title, description, text_source_ids, text_stale,"
                                " coherent_by FROM analysis.conversations")}
        self.subtopics: dict[int, list[dict]] = defaultdict(list)
        for sid, conv, level, parent, title, ms in q(
                "SELECT s.id, s.conversation_id, s.level, s.parent_id, s.title, array_agg(sm.message_id ORDER BY"
                " sm.message_id) FROM analysis.subtopics s JOIN analysis.subtopic_members sm ON sm.subtopic_id = s.id"
                " GROUP BY s.id ORDER BY s.level, min(sm.message_id)"):
            self.subtopics[conv].append({"id": sid, "level": level, "parent": parent, "title": title, "members": ms})
        self.relations = [dict(zip(("a", "b", "kind", "score", "evidence", "origin"), r)) for r in q(
            "SELECT a_id, b_id, kind, score, evidence, origin FROM analysis.relations ORDER BY kind, score DESC")]
        self.cross = [r for r in q("SELECT message_id, parent_id, conversation_id, parent_conversation_id"
                                   " FROM analysis.reply_links WHERE conversation_id <> parent_conversation_id"
                                   " ORDER BY message_id")]
        self.replies_total = q("SELECT count(*) FROM analysis.reply_links")[0][0]
        self.audits = q("SELECT conversation_id, other_id, kind, verdict, split_points, reason, model FROM analysis.audits")
        self.corrections = q("SELECT id, op, args, status, origin FROM analysis.corrections ORDER BY id")
        self.runs = q("SELECT id, kind, status, started_at, finished_at, code_version, counts, resources"
                      " FROM analysis.runs ORDER BY id")

    def title(self, conv: int) -> str:
        c = self.conv.get(conv, {})
        return c.get("title") or f"untitled #{conv}"

    def line(self, mid: int, cls: str = "", note: str = "") -> str:
        m = self.msg.get(mid)
        if m is None:
            return f"<div class='m muted'>message {mid} (not assigned or no longer visible)</div>"
        tags = "".join(f"<span class=tag>{E(f)}</span>" for f in m["flags"])
        if m["decision"] != "join":
            tags += f"<span class=tag>{E(m['decision'])}</span>"
        if m["historical"] == "true":
            tags += "<span class=tag>joined an earlier dialogue</span>"
        if m["pinned"]:
            tags += f"<span class=tag>pinned by correction {m['pinned']}</span>"
        reply = ""
        if m["reply_to"]:
            p = self.msg.get(m["reply_to"])
            where = "same conversation" if p and p["conv"] == m["conv"] else \
                f"in {E(self.title(p['conv']))}" if p else "parent not assigned"
            reply = f" <span class=small>↩ {m['reply_to']} ({where})</span>"
        reason = f"<div class='small muted'>reason: {E(m['reason'])}</div>" if m["reason"] and cls else ""
        return (f"<div class='m {cls}' style='border-left-color:{color(m['conv'])}'><span class='small muted'>"
                f"{when(m['at'])} [{mid}]</span> <b>{E(m['author'])}</b>: {E(m['text'][:600])}{reply} {tags}"
                f"{E(note)}{reason}</div>")

    def span(self, conv: int) -> tuple[datetime, datetime]:
        ids = self.members[conv]
        return self.msg[ids[0]]["at"], self.msg[ids[-1]]["at"]


def conversation_card(s: Store, conv: int, full: bool = False) -> str:
    ids = s.members[conv]
    c = s.conv[conv]
    start, end = s.span(conv)
    authors = Counter(s.msg[i]["author"] for i in ids)
    decisions = Counter(s.msg[i]["decision"] for i in ids)
    flags = Counter(f for i in ids for f in s.msg[i]["flags"])
    cited = set(c["sources"] or [])
    rels = [r for r in s.relations if conv in (r["a"], r["b"]) and r["kind"] != "candidate"]
    out = [f"<div class=card><b style='color:{color(conv)}'>■</b> <b>{E(s.title(conv))}</b> "
           f"<span class=muted>#{conv} · container {s.label.get(c['container'], '?')} · {len(ids)} messages · "
           f"{len(authors)} people · {when(start)} to {when(end)}</span>"]
    if c["description"]:
        out.append(f"<div>{E(c['description'])}</div>")
    if c["stale"]:
        out.append("<div class='small muted'>text stale (regenerated next run)</div>")
    out.append(f"<div class=small>decisions {dict(decisions)} · flags {dict(flags) or 'none'} · "
               f"top speakers {', '.join(f'{E(a)} {n}' for a, n in authors.most_common(4))}</div>")
    for r in rels:
        other = r["b"] if r["a"] == conv else r["a"]
        ev = r["evidence"] or {}
        out.append(f"<div class=small>relation: {E(r['kind'])} {'→' if r['a'] == conv else '←'} "
                   f"{E(s.title(other))} (#{other}; confidence {E(str(ev.get('confidence')))}, via "
                   f"{E(', '.join(ev.get('via', [])))})</div>")
    subs = s.subtopics.get(conv, [])
    if subs:
        tree = []
        for st in subs:
            tree.append(f"<div class=small style='margin-left:{st['level'] * 18}px'>level {st['level']}: "
                        f"{E(st['title'] or 'untitled')} ({len(st['members'])})</div>")
        out.append(f"<details><summary class=small>{len(subs)} subtopics</summary>{''.join(tree)}</details>")
    level1 = {m: k for k, st in enumerate(x for x in subs if x["level"] == 1) for m in st["members"]}
    lines = []
    for i in ids:
        note = f" [subtopic {level1[i] + 1}]" if i in level1 else ""
        lines.append(s.line(i, "hit" if i in cited else "", note))
    shown = lines if full or len(lines) <= 40 else lines[:20] + [f"<div class=muted>… {len(lines) - 40} more …</div>"] + lines[-20:]
    out.append(f"<details{' open' if full else ''}><summary class=small>members (highlighted: the messages the "
               f"title was written from)</summary>{''.join(shown)}</details></div>")
    return "".join(out)


def overview(s: Store) -> str:
    rows = []
    for c in s.containers:
        convs = [k for k, v in s.conv.items() if v["container"] == c and v["status"] == "active" and s.members.get(k)]
        sizes = [len(s.members[k]) for k in convs]
        msgs = sum(sizes)
        rel = Counter(r["kind"] for r in s.relations if s.conv[r["a"]]["container"] == c or s.conv[r["b"]]["container"] == c)
        cross = sum(1 for m, *_ in s.cross if s.msg.get(m, {}).get("container") == c)
        rows.append(f"<tr><td>{s.label[c]}</td><td>{msgs}</td><td>{len(convs)}</td><td>{max(sizes, default=0)}</td>"
                    f"<td>{sum(1 for x in sizes if x == 1)}</td><td>{sum(1 for k in convs if s.conv[k]['title'])}</td>"
                    f"<td>{sum(len(s.subtopics.get(k, [])) for k in convs)}</td><td>{cross}</td>"
                    f"<td>{', '.join(f'{k} {v}' for k, v in sorted(rel.items()))}</td></tr>")
    runs = "".join(f"<tr><td>{r[0]}</td><td>{r[1]}</td><td>{r[2]}</td><td>{when(r[3])}</td><td>{r[5][:8]}</td>"
                   f"<td class=small>{E(json.dumps({k: v for k, v in (r[6] or {}).items() if not isinstance(v, dict)})[:400])}</td></tr>"
                   for r in s.runs)
    return ("<p>Containers are labelled by size (A is the largest); channel names stay out of this page as well. "
            "Everything below is read from the production analysis store at the time this page was built.</p>"
            "<table><tr><th>container</th><th>messages</th><th>conversations</th><th>largest</th><th>singletons</th>"
            "<th>titled</th><th>subtopics</th><th>cross-conversation replies</th><th>relations</th></tr>"
            + "".join(rows) + "</table><details><summary>runs</summary><table><tr><th>run</th><th>kind</th>"
            "<th>status</th><th>started</th><th>code</th><th>counts</th></tr>" + runs + "</table></details>")


def reply_edges(s: Store) -> str:
    if not s.cross:
        return (f"<p>None: all {s.replies_total} explicit replies with both ends assigned sit in their parent's "
                "conversation.</p>")
    out = [f"<p>{len(s.cross)} of {s.replies_total} explicit replies (both ends assigned) connect two different "
           "conversations. These are observations, never copied into relations; the assigner chose a different "
           "conversation than the parent's (flag reply_elsewhere) or the parent's conversation changed later.</p>"]
    for child, parent, cc, pc in s.cross:
        out.append(f"<div class=card><div class=small>parent in <b>{E(s.title(pc))}</b> (#{pc}), reply in "
                   f"<b>{E(s.title(cc))}</b> (#{cc})</div>{s.line(parent)}{s.line(child, 'hit')}</div>")
    return "".join(out)


def relations(s: Store) -> str:
    by = defaultdict(list)
    for r in s.relations:
        by[r["kind"]].append(r)
    active = [k for k, v in s.conv.items() if v["status"] == "active" and len(s.members.get(k, [])) >= 3]
    related = {x for r in s.relations if r["kind"] not in ("candidate", "similar") for x in (r["a"], r["b"])}
    out = [f"<p>{', '.join(f'{k}: {len(v)}' for k, v in sorted(by.items()))}. {len(active) - len(related & set(active))} "
           f"of {len(active)} conversations of 3+ messages have no typed relation. Shared participants and time only "
           "nominate candidates; the judge must cite messages on both sides (highlighted) for a typed relation, "
           "otherwise a similar pair stays <i>similar</i> and anything else is dropped.</p>"]
    for kind in ("continues", "references", "recurring_topic", "similar", "candidate"):
        items = by.get(kind, [])
        if not items:
            continue
        cards = []
        for r in items:
            ev = r["evidence"] or {}
            cited_a, cited_b = set(ev.get("evidence_a", [])), set(ev.get("evidence_b", []))
            gap = ev.get("gap_s", 0)
            head = (f"<div class=small><b>{E(s.title(r['a']))}</b> (#{r['a']}) → <b>{E(s.title(r['b']))}</b> "
                    f"(#{r['b']}) · gap {gap / 3600:.1f} h · {ev.get('shared_participants', 0)} shared people · "
                    f"similarity {r['score']} · via {E(', '.join(ev.get('via', [])))} · confidence "
                    f"{E(str(ev.get('confidence')))}{' · ungrounded' if ev.get('ungrounded') else ''} · {r['origin']}</div>")
            a = "".join(s.line(i, "hit" if i in cited_a else "") for i in ev.get("shown_a", [])[-8:])
            b = "".join(s.line(i, "hit" if i in cited_b else "") for i in ev.get("shown_b", [])[:8])
            cards.append(f"<div class=card>{head}<details><summary class=small>excerpts the judge saw (A, then B)"
                         f"</summary>{a}<hr>{b}</details></div>")
        out.append(f"<h3>{E(kind)} ({len(items)})</h3>" + "".join(cards))
    return "".join(out)


def sample_compare(sample: str, prod_path: Path | None) -> str:
    f = next(x for x in load_dataset("discord") if x["name"] == sample)
    msgs = f["messages"]
    spike = {int(i): v for i, v in json.loads((PRIVATE_DIR / SPIKE_RUN).read_text())["decisions"][sample].items()}
    if prod_path is None:
        found = sorted(PRIVATE_DIR.glob(f"prod.{sample}.*.json"), key=lambda p: p.stat().st_mtime)
        if not found:
            return "<p>No production run on this sample yet (prod_check.py discord-" + E(sample) + ").</p>"
        prod_path = found[-1]
    run = json.loads(prod_path.read_text())
    prod = {int(i): v for i, v in run["decisions"].items()}
    ids = sorted(set(prod) & set(spike))
    sp = {i: spike[i]["dialogue"] for i in ids}
    pr = {i: prod[i]["conversation"] for i in ids}
    # match each production conversation to the spike conversation it overlaps most (greedy, one-to-one)
    overlap = Counter((pr[i], sp[i]) for i in ids)
    match, used = {}, set()
    for (p, q), n in overlap.most_common():
        if p not in match and q not in used:
            match[p] = q
            used.add(q)
    differ = [i for i in ids if match.get(pr[i]) != sp[i]]
    sizes_p, sizes_s = Counter(pr.values()), Counter(sp.values())
    # where they differ: which production conversations absorb or split spike conversations
    rows = []
    for p, n in sizes_p.most_common(12):
        parts = Counter(sp[i] for i in ids if pr[i] == p)
        rows.append(f"<tr><td style='color:{color(('p', p))}'>■ P{p}</td><td>{n}</td><td>"
                    + ", ".join(f"S{q}: {k}" for q, k in parts.most_common(5)) + "</td></tr>")
    lane = []
    for i in ids:
        m = msgs[i]
        cls = "diff" if i in differ else ""
        why = ""
        if i in differ:
            why = (f"<div class='small muted'>spike: {E(spike[i].get('reason', '') or '')} · production: "
                   f"{E(prod[i].get('reason', '') or '')}</div>")
        reply = f" <span class=small>↩ {m['reply_to']}</span>" if m.get("reply_to") is not None else ""
        lane.append(f"<div class='lane {cls}'><span style='color:{color(('s', sp[i]))}'>■ S{sp[i]}</span>"
                    f"<span style='color:{color(('p', pr[i]))}'>■ P{pr[i]}</span><div><span class='small muted'>[{i}]"
                    f"</span> <b>{E(m['name'])}</b>: {E((m['text'] or '[attachment]')[:400])}{reply}{why}</div></div>")
    return (f"<p>{len(ids)} messages. Spike (Qwen4 DLA+SC, plain 40-message window): {len(sizes_s)} conversations, "
            f"largest {max(sizes_s.values())}. Production ({E(run.get('code_version', '?')[:8])}, with conversation "
            f"memory): {len(sizes_p)} conversations, largest {max(sizes_p.values())}. ARI {run.get('ari_vs_spike_qwen4', 0):.1f}. "
            f"{len(differ)} messages sit outside the spike conversation that their production conversation matches "
            "best (highlighted below, with both runs' reasons).</p>"
            "<table><tr><th>production conversation</th><th>size</th><th>spike conversations it draws on</th></tr>"
            + "".join(rows) + "</table><details><summary>every message, spike lane then production lane</summary>"
            + "".join(lane) + "</details>")


def examples(s: Store) -> str:
    active = [k for k, v in s.conv.items() if v["status"] == "active" and s.members.get(k)]
    out = ["<h3>Large conversations</h3>"]
    for conv in sorted(active, key=lambda k: -len(s.members[k]))[:3]:
        out.append(conversation_card(s, conv))
    # fragmentation: consecutive conversations of one container that share people and start within 30 minutes of
    # the other's last message (or overlap), smallest gap first
    out.append("<h3>Possible fragmentation</h3><p class=muted>Pairs in one container sharing participants where "
               "the later starts within 30 minutes of the earlier one's last message. Some are genuinely separate "
               "conversations; the audit's fragment check and admins decide.</p>")
    pairs = []
    by_container = defaultdict(list)
    for k in active:
        by_container[s.conv[k]["container"]].append(k)
    for ks in by_container.values():
        ks.sort(key=lambda k: s.members[k][0])
        for x, a in enumerate(ks):
            ea = s.span(a)[1]
            people_a = {s.msg[i]["author"] for i in s.members[a]}
            for b in ks[x + 1:x + 6]:
                sb = s.span(b)[0]
                gap = (sb - ea).total_seconds()
                if gap < 1800 and people_a & {s.msg[i]["author"] for i in s.members[b]}:
                    pairs.append((gap, a, b))
    for gap, a, b in sorted(pairs)[:8]:
        out.append(f"<div class=card><div class=small>{E(s.title(a))} (#{a}, {len(s.members[a])}) then "
                   f"{E(s.title(b))} (#{b}, {len(s.members[b])}), gap {gap / 60:.0f} min</div>"
                   + "".join(s.line(i) for i in s.members[a][-4:]) + "<hr>"
                   + "".join(s.line(i, "hit") for i in s.members[b][:4]) + "</div>")
    out.append(f"<p class=muted>{len(pairs)} such pairs in total; {sum(1 for k in active if len(s.members[k]) == 1)} "
               "singleton conversations.</p>")
    out.append("<h3>Ambiguous assignments</h3><p class=muted>Messages the pipeline flagged, joined to an earlier "
               "dialogue from memory, or placed outside their reply parent's conversation; each with the three "
               "messages before it in its channel and the model's reason (kept 30 days).</p>")
    order = sorted(s.msg)
    pos = {m: k for k, m in enumerate(order)}
    flagged = [m for m in order if s.msg[m]["flags"] or s.msg[m]["historical"] == "true"
               or s.msg[m]["decision"] == "ambient"]
    for mid in flagged[:25]:
        m = s.msg[mid]
        before = [x for x in order[max(0, pos[mid] - 12):pos[mid]] if s.msg[x]["container"] == m["container"]][-3:]
        out.append(f"<div class=card><div class=small>chose <b>{E(s.title(m['conv']))}</b> (#{m['conv']})</div>"
                   + "".join(s.line(x) for x in before) + s.line(mid, "hit") + "</div>")
    out.append(f"<p class=muted>{len(flagged)} flagged or memory-joined assignments in total.</p>")
    return "".join(out)


def corrections(s: Store) -> str:
    if not s.audits and not s.corrections:
        return "<p>No audits or corrections yet.</p>"
    rows = "".join(f"<tr><td>{a[2]}</td><td>{E(s.title(a[0]))} (#{a[0]})</td><td>{a[3]}</td><td>{len(a[4])}</td>"
                   f"<td>{E(a[5] or '')}</td><td>{E(a[6])}</td></tr>" for a in s.audits)
    corr = "".join(f"<tr><td>{c[0]}</td><td>{c[1]}</td><td>{c[3]}</td><td>{c[4]}</td><td class=small>"
                   f"{E(json.dumps(c[2])[:200])}</td></tr>" for c in s.corrections)
    return (f"<table><tr><th>kind</th><th>conversation</th><th>verdict</th><th>split points</th><th>reason</th>"
            f"<th>model</th></tr>{rows}</table><table><tr><th>correction</th><th>op</th><th>status</th><th>origin</th>"
            f"<th>args</th></tr>{corr}</table>")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", default="sample1")
    ap.add_argument("--prod-run", type=Path)
    args = ap.parse_args()
    with psycopg.connect(url()) as conn:
        s = Store(conn)
    parts = [f"<!doctype html><meta charset=utf-8><title>Panoptibot production graph (private)</title><style>{CSS}</style>",
             "<h1>What the production pipeline understands</h1>",
             f"<p class=muted>Built {when(datetime.now(UTC))} UTC from the production analysis store. Private: real "
             "messages. The pipeline is validated on IRC only until the blind labels are scored; nothing here is an "
             "accuracy claim for this server.</p>",
             "<h2>1. Overview</h2>", overview(s),
             "<h2>2. Conversations, by container</h2>"]
    for c in s.containers:
        convs = sorted((k for k, v in s.conv.items() if v["container"] == c and v["status"] == "active"
                        and s.members.get(k)), key=lambda k: s.members[k][0])
        parts.append(f"<details><summary><b>container {s.label[c]}</b>: {len(convs)} conversations</summary>"
                     + "".join(conversation_card(s, k) for k in convs) + "</details>")
    parts += ["<h2>3. Explicit reply edges between conversations</h2>", reply_edges(s),
              "<h2>4. Inferred relations</h2>", relations(s),
              f"<h2>5. Spike and production side by side ({E(args.sample)})</h2>", sample_compare(args.sample, args.prod_run),
              "<h2>6. Examples</h2>", examples(s),
              "<h2>7. Audits and corrections</h2>", corrections(s)]
    out = PRIVATE_DIR / "production.html"
    out.write_text("".join(parts))
    out.chmod(0o600)
    print(json.dumps({"containers": len(s.containers), "messages": len(s.msg),
                      "conversations": sum(1 for k in s.members if s.conv.get(k, {}).get("status") == "active"),
                      "cross_conversation_replies": len(s.cross),
                      "relations": dict(Counter(r["kind"] for r in s.relations)), "audits": len(s.audits)}))


if __name__ == "__main__":
    main()
