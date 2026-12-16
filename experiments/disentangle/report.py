"""Private interactive report: benchmark tables, recovered Discord conversations per method, downstream payloads.

  python report.py      -> private/report.html (0600). Contains real messages: never commit or publish it.
"""
from __future__ import annotations

import html
import json
from collections import Counter
from datetime import datetime, timezone

import numpy as np

from data import PRIVATE_DIR, load_dataset
from encode import CACHE
from linkmodel import RESULTS
import features
from titles import PROBES
from metrics import all_metrics, ari

E = html.escape
PRIMARY_ORDER = ["ensemble", "llm", "ranker", "explicit", "silence"]


def t(m):
    return datetime.fromtimestamp(m["t"], timezone.utc).strftime("%m-%d %H:%M")


def md_table(path):
    if not path.exists():
        return "<p class=muted>not run yet</p>"
    lines = [ln for ln in path.read_text().splitlines() if ln.startswith("|") and not set(ln) <= set("|-")]
    rows = [[c.strip() for c in ln.strip("|").split("|")] for ln in lines]
    head = "".join(f"<th>{E(c)}</th>" for c in rows[0])
    body = "".join("<tr>" + "".join(f"<td>{E(c)}</td>" for c in r) + "</tr>" for r in rows[1:])
    return f"<table><tr>{head}</tr>{body}</table>"


def llm_table():
    rows = []
    for p in sorted((RESULTS / "llm").glob("*.irc-test.*.json")):
        d = json.loads(p.read_text())
        m, s = d["metrics"], d["stats"]
        rows.append(f"<tr><td>{E(p.stem)}</td><td>{m['scaled_vi']:.1f}</td><td>{m['vi_merge']:.3f}</td><td>{m['vi_split']:.3f}</td>"
                    f"<td>{m['one_to_one']:.1f}</td><td>{m['ari']:.1f}</td><td>{m['em_p']:.1f}</td><td>{m['em_r']:.1f}</td>"
                    f"<td>{m['em_f']:.1f}</td><td>{m['interrupted_kept']:.1f}</td><td>{s['calls']}</td>"
                    f"<td>{s['wall_secs'] / 60:.0f} min</td><td>{s['prompt_tokens'] / s['calls']:.0f}</td></tr>")
    ens = json.loads((RESULTS / "ensemble.json").read_text()) if (RESULTS / "ensemble.json").exists() else []
    for e in ens:
        m = e["test"]
        rows.append(f"<tr><td>ensemble: explicit &gt; ranker p&ge;{e['hi']} &gt; {E(e['llm'])} (threshold tuned on dev)</td>"
                    f"<td>{m['scaled_vi']:.1f}</td><td>{m['vi_merge']:.3f}</td><td>{m['vi_split']:.3f}</td><td>{m['one_to_one']:.1f}</td>"
                    f"<td>{m['ari']:.1f}</td><td>{m['em_p']:.1f}</td><td>{m['em_r']:.1f}</td><td>{m['em_f']:.1f}</td>"
                    f"<td>{m['interrupted_kept']:.1f}</td><td>-</td><td>-</td><td>-</td></tr>")
    if not rows:
        return "<p class=muted>not run yet</p>"
    return ("<table><tr><th>run</th><th>VI</th><th>merge H(G|P)</th><th>split H(P|G)</th><th>1-1</th><th>ARI</th><th>EM P</th>"
            "<th>EM R</th><th>EM F1</th><th>interrupted kept</th><th>calls</th><th>wall</th><th>prompt tok/call</th></tr>"
            + "".join(rows) + "</table>")


def json_table(path, cols, title_col="run"):
    if not path.exists():
        return "<p class=muted>not run yet</p>"
    d = json.loads(path.read_text())
    head = f"<th>{E(title_col)}</th>" + "".join(f"<th>{E(c)}</th>" for c in cols)
    body = "".join(f"<tr><td>{E(k)}</td>" + "".join(f"<td>{v.get(c, float('nan')):.1f}</td>" for c in cols) + "</tr>" for k, v in d.items())
    return f"<table><tr>{head}</tr>{body}</table>"


def labels(rep, ids):
    lab = {i: f"s{i}" for i in ids}
    for c in rep["conversations"]:
        for m in c["members"]:
            lab[m] = c["id"]
    return lab


def msg_line(msgs, i, assoc_by_child, conv_of):
    m = msgs[i]
    a = assoc_by_child.get(i, [])
    tags = []
    for x in a:
        cls = "unc" if x["type"] == "uncertain" else ""
        far = "" if conv_of.get(x["parent"]) == conv_of.get(i) else " (other conversation)"
        tags.append(f"<span class='tag {cls}'>{E(x['type'])} &rarr; #{x['parent']} {x['confidence']:.2f} {E(x['source'])}{far}</span>")
    text = E(m["text"]) if m["text"] else "<i>[attachment]</i>"
    return f"<div class=msg><span class=mid>#{i}</span> <span class=time>{t(m)}</span> <b>{E(m['name'])}</b> {text} {''.join(tags)}</div>"


def timeline(rep, ids):
    convs = [c for c in rep["conversations"] if c["size"] >= 2]
    lo, hi = ids[0], ids[-1]
    w, rowh = 1000, 14
    pos = lambda i: 10 + (i - lo) / max(1, hi - lo) * (w - 20)  # noqa: E731
    parts = []
    for r, c in enumerate(convs):
        y = 10 + r * rowh
        parts.append(f"<line x1={pos(c['members'][0]):.1f} x2={pos(c['members'][-1]):.1f} y1={y} y2={y} class=span />")
        parts += [f"<circle cx={pos(i):.1f} cy={y} r=2.6 class=dot><title>#{i}</title></circle>" for i in c["members"]]
        parts += [f"<circle cx={pos(i):.1f} cy={y} r=3.2 class=bridge><title>bridge #{i}</title></circle>" for i in c["bridge_members"]]
        parts.append(f"<text x=2 y={y + 4} class=lab>{E(c['id'])}</text>")
    y = 10 + len(convs) * rowh
    parts += [f"<circle cx={pos(i):.1f} cy={y} r=2 class=amb><title>#{i} {k}</title></circle>"
              for k, lst in (("standalone", rep["standalone"]), ("ambient", rep["ambient"])) for i in lst]
    return f"<svg viewBox='0 0 {w} {y + 12}' class=tl>{''.join(parts)}</svg>"


def conv_card(msgs, c, rep, assoc_by_child, conv_of):
    s = c.get("summary") or {}
    title = E(s.get("title", "(untitled: fewer than 3 messages)"))
    flags = [k for k, v in (s.get("probes") or {}).items() if v]
    quotes = "".join(f"<blockquote>#{i} {E(msgs[i]['name'])}: {E(msgs[i]['text'][:300])}</blockquote>" for i in s.get("evidence", []))
    subs = ""
    for lv in c["subtopics"]:
        names = {g["group"]: g["title"] for g in s.get("subtopics", [])} if lv["resolution"] == 0.08 else {}
        pr = {g["group"]: g.get("probes", []) for g in s.get("subtopics", [])} if lv["resolution"] == 0.08 else {}
        items = "".join(f"<li>{E(names.get(k, ''))} {''.join(f'<span class=\'tag probe\'>{E(x)}</span>' for x in pr.get(k, []))} "
                        f"<span class=muted>#{g[0]}..#{g[-1]}, {len(g)} msgs</span></li>"
                        for k, g in enumerate(lv["groups"]))
        subs += f"<div class=muted>resolution {lv['resolution']}: {len(lv['groups'])} groups</div><ul>{items}</ul>"
    flagtxt = "".join(f"<span class='tag probe'>{E(f)}</span>" for f in flags)
    grounded = "" if s.get("grounded", True) else "<span class='tag unc'>ungrounded description</span>"
    meta = (f"{c['size']} messages, {len(c['participants'])} people ({E(', '.join(c['participants']))}), {E(str(c['start'])[5:16])} to "
            f"{E(str(c['end'])[5:16])}; {'contiguous' if c['contiguous'] else f'non-contiguous ({c['interleaved_messages_in_span']} other messages inside its span)'}"
            f"{'; interrupted and resumed across sessions ' + str(c['sessions']) if c['interrupted_and_resumed'] else ''}"
            f"{'; overlap: ' + str(len(c['bridge_members'])) + ' bridge messages' if c['bridge_members'] else ''}")
    members = "".join(msg_line(msgs, i, assoc_by_child, conv_of) for i in sorted(set(c["members"]) | set(c["bridge_members"])))
    judge = ""
    for name, j in c.get("_judge", {}).items():   # coherence judges (validated on IRC): candidate split points, never applied
        if not j:
            continue
        rows = "".join(f"<li><span class='tag{' unc' if b['relation'] == 'separate' else ''}'>{E(b['relation'])}</span> "
                       f"#{b['a'][0]}..#{b['a'][-1]} vs #{b['b'][0]}..#{b['b'][-1]}: {E(b.get('reason', ''))}</li>" for b in j["boundaries"])
        judge += f"<details><summary>{E(name)} judge: {E(j['class'])}</summary><ul>{rows}</ul></details>"
        title += f" <span class='tag{' unc' if j['class'] == 'suspected merge' else ''}'>{E(name)}: {E(j['class'])}</span>"
    return (f"<details class=conv data-flags='{' '.join(flags)}'><summary><b>{E(c['id'])}</b> {title} {flagtxt} {grounded}"
            f"<div class=muted>{meta}</div></summary><p>{E(s.get('description', ''))}</p>{quotes}{subs}{judge}"
            f"<details><summary>members</summary>{members}</details></details>")


def rep_section(msgs, rep, ids):
    by_child = {}
    for a in rep["associations"]:
        by_child.setdefault(a["child"], []).append(a)
    conv_of = {m: c["id"] for c in rep["conversations"] for m in c["members"]}
    convs = sorted(rep["conversations"], key=lambda c: -c["size"])
    nonc = sum(not c["contiguous"] for c in convs)
    unc = sum(a["type"] == "uncertain" for a in rep["associations"])
    resumed = sum(c["interrupted_and_resumed"] for c in convs)
    bridges = sum(len(c["bridge_members"]) for c in convs)
    head = (f"<p>{len(convs)} conversations ({nonc} non-contiguous, {resumed} resumed after a silence), "
            f"{len(rep['standalone'])} standalone messages, {len(rep['ambient'])} ambient, {len(rep['sessions'])} activity sessions, "
            f"{unc} uncertain associations, {bridges} bridge (overlap) memberships, {len(rep['episodes'])} episodes.</p>")
    rel = "".join(f"<li>{E(r['type'])}: {E(r.get('from', r.get('a')))} &rarr; {E(r.get('to', r.get('b')))} (cos {r['cos']})</li>"
                  for r in rep["relations"][:40])
    alone = "".join(msg_line(msgs, i, by_child, conv_of) for i in rep["standalone"])
    amb = "".join(msg_line(msgs, i, by_child, conv_of) for i in rep["ambient"])
    uncs = "".join(msg_line(msgs, a["child"], by_child, conv_of) for a in rep["associations"] if a["type"] == "uncertain")
    return (head + timeline(rep, ids) + "".join(conv_card(msgs, c, rep, by_child, conv_of) for c in convs) +
            f"<details><summary>standalone (excluded from conversations, kept as meaningful)</summary>{alone}</details>"
            f"<details><summary>ambient (excluded)</summary>{amb}</details>"
            f"<details><summary>uncertain associations</summary>{uncs}</details>"
            f"<details><summary>relations between conversations</summary><ul>{rel}</ul></details>")


def cross_sample(reps, primary):
    em = np.load(CACHE / "emb" / "Qwen__Qwen3-Embedding-4B" / "discord.npz")
    mu = np.concatenate([em[s].astype(np.float32) for s in reps]).mean(0)
    items = []
    for s, by in reps.items():
        for c in by.get(primary, {}).get("conversations", []):
            if c.get("summary"):
                v = em[s][c["members"]].astype(np.float32).mean(0) - mu
                items.append((s, c, v / (np.linalg.norm(v) + 1e-9)))
    rows = []
    for a in range(len(items)):
        for b in range(a + 1, len(items)):
            if items[a][0] != items[b][0]:
                cos = float(items[a][2] @ items[b][2])
                if cos >= 0.35:
                    rows.append((cos, items[a], items[b]))
    rows.sort(key=lambda r: -r[0])
    li = "".join(f"<li>{cos:.2f}: {E(x[0])}/{E(x[1]['id'])} {E(x[1]['summary']['title'])} &harr; {E(y[0])}/{E(y[1]['id'])} "
                 f"{E(y[1]['summary']['title'])}</li>" for cos, x, y in rows[:15])
    return f"<ul>{li or '<li>none above 0.35 (centred)</li>'}</ul>"


def label_links(lab):
    return {(int(i), p) for i, v in lab.items() if not i.startswith("_") for p in (v["parents"] or [int(i)])}


def human_eval(reps):
    """Metrics against blind human labels only; assisted labels are never used as a test set. IAA when 2+ annotators."""
    files = sorted(PRIVATE_DIR.glob("labels.*.json"))
    if not files:
        return "<p class=muted>No labels yet. Start the annotation UI (see README) and this section fills in.</p>"
    ann = {p.stem.split(".", 1)[1]: json.loads(p.read_text()) for p in files}
    out = []
    for s, by in reps.items():
        for who, store in ann.items():
            lab = {i: v for i, v in store.get(s, {}).items() if v.get("mode") == "blind"}
            if len(lab) < 20:
                continue
            ids = sorted(int(i) for i in lab)
            gold = label_links(lab)
            rows = []
            for m, rep in by.items():
                pred = {(a["child"], a["parent"]) for a in rep["associations"] if a["type"] != "uncertain" and a["child"] in ids}
                pred |= {(i, i) for i in ids if not any(c == i for c, _ in pred)}
                r = all_metrics(gold, pred, ids, ids)
                rows.append(f"<tr><td>{E(m)}</td><td>{r['link_f']:.1f}</td><td>{r['scaled_vi']:.1f}</td><td>{r['vi_merge']:.3f}</td>"
                            f"<td>{r['vi_split']:.3f}</td><td>{r['one_to_one']:.1f}</td><td>{r['em_f']:.1f}</td>"
                            f"<td>{r['interrupted_kept']:.1f}</td><td>{r['single_p']:.0f}/{r['single_r']:.0f}</td></tr>")
            out.append(f"<h3>{E(s)}: {len(ids)} blind labels by {E(who)}</h3><table><tr><th>method</th><th>link F</th><th>VI</th>"
                       f"<th>merge</th><th>split</th><th>1-1</th><th>EM F1</th><th>interrupted kept</th><th>singleton P/R</th></tr>"
                       + "".join(rows) + "</table>")
        names = list(ann)
        for x in range(len(names)):
            for y in range(x + 1, len(names)):
                a, b = ann[names[x]].get(s, {}), ann[names[y]].get(s, {})
                both = sorted(int(i) for i in set(a) & set(b) if not i.startswith("_"))
                if len(both) >= 20:
                    r = all_metrics(label_links({str(i): a[str(i)] for i in both}), label_links({str(i): b[str(i)] for i in both}), both, both)
                    out.append(f"<p>{E(s)} inter-annotator agreement ({E(names[x])} vs {E(names[y])}, {len(both)} messages): link F "
                               f"{r['link_f']:.1f}, VI {r['scaled_vi']:.1f}, 1-1 {r['one_to_one']:.1f}, EM F1 {r['em_f']:.1f}</p>")
    return "".join(out) or "<p class=muted>Fewer than 20 blind labels so far.</p>"


CSS = """body{font:14px/1.45 system-ui,sans-serif;margin:24px auto;max-width:1150px;color:#1d2430;background:#fafaf8}
h1{font-size:22px}h2{margin-top:36px;border-bottom:1px solid #ccc}table{border-collapse:collapse;font-size:12px;margin:8px 0}
td,th{border:1px solid #ddd;padding:3px 6px;text-align:right}td:first-child,th:first-child{text-align:left}
.muted{color:#6b7280;font-size:12px}.msg{padding:2px 0;border-bottom:1px dotted #e5e5e5}.mid{color:#888;font-size:11px}
.time{color:#888;font-size:11px}.tag{font-size:11px;background:#eef2f7;border-radius:3px;padding:0 4px;margin-left:4px}
.tag.unc{background:#fde8d8}.tag.probe{background:#dff3e4}details.conv{background:#fff;border:1px solid #e3e3e3;border-radius:6px;
padding:6px 10px;margin:6px 0}blockquote{margin:4px 0 4px 10px;border-left:3px solid #c9d3e0;padding-left:8px;color:#333}
svg.tl{width:100%;background:#fff;border:1px solid #e3e3e3;margin:8px 0}.span{stroke:#c9d3e0;stroke-width:1}.dot{fill:#3b6ea8}
.bridge{fill:none;stroke:#d9480f;stroke-width:1.2}.amb{fill:#aaa}.lab{font-size:8px;fill:#999}
.tabs button{margin:2px;padding:3px 8px;border:1px solid #bbb;background:#fff;border-radius:4px;cursor:pointer}
.tabs button.on{background:#1d2430;color:#fff}pre{font-size:11px;background:#fff;border:1px solid #eee;padding:6px;overflow:auto}"""

JS = """function show(s,m){document.querySelectorAll('[data-sample="'+s+'"]').forEach(e=>e.style.display=e.dataset.method==m?'':'none');
document.querySelectorAll('[data-tabs="'+s+'"] button').forEach(b=>b.classList.toggle('on',b.dataset.m==m));}"""


def oracle_failures(samples):
    """Why hidden long-range Discord replies are not reassigned even with the correct conversation supplied."""
    from graph import llm_decisions
    q = PRIVATE_DIR / "oracle-diagnose.discord.Qwen4-35B-A3B.json"
    if not q.exists():
        return "<p class=muted>Run oracle.py diagnose first.</p>"
    rows = json.loads(q.read_text())
    gp = PRIVATE_DIR / "oracle-diagnose.discord.GLM-5.3-Flash.nothink.json"
    glm = {(r["file"], r["target"]): r for r in json.loads(gp.read_text())} if gp.exists() else {}
    dec = llm_decisions(PRIVATE_DIR / "llm.Qwen4-35B-A3B.discord-masked.prev40.subs5.think.json")
    counts = []
    for tag in ("irc.Qwen4-35B-A3B", "discord.Qwen4-35B-A3B", "discord.GLM-5.3-Flash.nothink"):
        rp = RESULTS / f"oracle-diagnose-{tag}.json"
        if rp.exists():
            R = json.loads(rp.read_text())
            for g in ("irc", "challenge", "natural"):
                if g in R:
                    r = R[g]
                    cell = lambda v, r=r: str(r[v].get("correct", 0))  # noqa: E731
                    counts.append(f"<tr><td>{E(tag)}</td><td>{g}</td><td>{r['targets']}</td><td>{r['target_words_median']}</td>"
                                  f"<td>{r['names_parent_author']}</td><td>{r['same_author_as_parent']}</td>"
                                  f"<td>{cell('as_run')}</td><td>{cell('full')}</td><td>{cell('forced')}</td></tr>")
    out = ["<p>Targets: hidden replies whose parent's conversation is no longer among the recent dialogues. The model is "
           "given the correct conversation plus two retrieved distractors as earlier dialogues, under three prompts: "
           "<b>as_run</b> (the parent and the conversation's two latest lines, cautious wording), <b>full</b> (the earlier "
           "conversation rendered like a recent one, up to 30 lines, neutral wording) and <b>forced</b> (full, and told the "
           "target continues one of the earlier dialogues). Counts are correct choices.</p>"
           "<table><tr><th>model</th><th>set</th><th>targets</th><th>median words in target</th><th>target names parent's "
           "author</th><th>same author as parent</th><th>as_run</th><th>full</th><th>forced</th></tr>" + "".join(counts) + "</table>"]
    by_kind = {}
    for r in rows:
        by_kind.setdefault((r["group"], r["forced"]["kind"]), []).append(r)
    picks = (by_kind.get(("challenge", "recent dialogue"), [])[:3] + by_kind.get(("challenge", "new"), [])[:3]
             + by_kind.get(("challenge", "correct"), [])[:1] + by_kind.get(("natural", "recent dialogue"), [])[:1])
    for r in picks:
        msgs = samples[r["file"].removesuffix(".masked")]
        d = dec[r["file"]]
        c, p = r["target"], r["parent"]
        mem = lambda dd: [k for k in sorted(d) if k < c and d[k]["dialogue"] == dd]  # noqa: E731
        gold = mem(int(r["gold_dialogue"]))
        shown = sorted(set(gold[-3:]) | {p})
        line = lambda i: msg_line(msgs, i, {}, {})  # noqa: E731
        verdicts = ""
        for name, rr in (("Qwen4", r), ("GLM", glm.get((r["file"], c)))):
            if not rr:
                continue
            for v in ("as_run", "full", "forced"):
                x = rr[v]
                verdicts += (f"<li>{name} {v}: <span class='tag{'' if x['kind'] == 'correct' else ' unc'}'>{E(x['kind'])}"
                             f"{' #' + E(str(x['choice'])) if x['choice'] not in (None, 'error') else ''}</span> {E(x['reason'])}</li>")
        chosen = r["forced"]["choice"] if r["forced"]["kind"] == "recent dialogue" else None
        chosen_html = ("<p class=muted>Recent dialogue Qwen4 chose under forced (latest lines):</p>"
                       + "".join(line(i) for i in mem(int(chosen))[-3:])) if chosen else ""
        out.append(f"<details class=conv><summary><b>{E(r['file'])} #{c}</b> {r['group']}: {r['gap_messages']} messages and "
                   f"{r['gap_hours']} h after its parent; Qwen4 forced: {E(r['forced']['kind'])}</summary>"
                   f"<p class=muted>Correct earlier conversation (its parent and latest lines before the target):</p>"
                   + "".join(line(i) for i in shown)
                   + "<p class=muted>Target (reply hidden from the model) and the lines after it:</p>"
                   + "".join(line(i) for i in range(c, min(len(msgs), c + 4)))
                   + chosen_html + f"<ul>{verdicts}</ul></details>")
    return "".join(out)


def main():
    reps = json.loads((PRIVATE_DIR / "representations.json").read_text())
    samples = {f["name"]: f["messages"] for f in load_dataset("discord")}
    ids_by = {f["name"]: f["eval_ids"] for f in load_dataset("discord")}
    primary = features.primary_of(reps)
    methods = sorted({m for by in reps.values() for m in by},
                     key=lambda m: (m != primary, PRIMARY_ORDER.index(m.split(":")[0]), "+think" not in m, m))
    for name, model in (("Qwen4", "Qwen4-35B-A3B"), ("GLM", "GLM-5.3-Flash")):
        jp = PRIVATE_DIR / f"judge.discord.{model}.json"
        if jp.exists():
            J = json.loads(jp.read_text())
            for s_, by in reps.items():
                for c in by.get(J["method"], {}).get("conversations", []):
                    c.setdefault("_judge", {})[name] = J["conversations"].get(f"{s_}/{c['id']}")
    parts = [f"<h1>Panoptibot conversation recovery spike</h1><p class=muted>Private report generated "
             f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC on the GPU host. Contains real server messages: do not share, "
             f"commit or upload. Discord samples are scored by models calibrated only on the IRC benchmark.</p>",
             "<h2>1. Benchmark: Ubuntu IRC test set (Kummerfeld et al. 2019), 5,000 annotated messages</h2>",
             "<h3>Structural controls, topical similarity and learned rankers</h3>", md_table(RESULTS / "stage1.md"),
             "<h3>Contextual cross-encoder (Qwen3-Reranker-8B) on the ranker's top-8 candidates</h3>", md_table(RESULTS / "stage2.md"),
             "<h3>Local LLM disentanglement (DLA+SC) and the ensemble</h3>", llm_table(),
             "<h3>Same 500-message dev subset as Takada &amp; Mori's open-model ablation</h3>"
             "<p class=muted>Their best open model, qwen3-32b DLA+SC (sub=5): VI 94.6, ARI 82.9, 1-1 86.2, EM F1 46.9.</p>",
             json_table(RESULTS / "takada_subset.json", ["scaled_vi", "ari", "one_to_one", "em_p", "em_r", "em_f"]),
             "<h3>Retrieval context quality (what Recall and Catch-up would show around a hit)</h3>"
             "<p class=muted>For every test message in a gold conversation of 2+ messages: precision and recall of the unit "
             "returned around it against its gold conversation.</p>",
             json_table(RESULTS / "retrieval.json", ["context_precision", "context_recall", "context_f1", "n"], "unit"),
             "<p class=muted>Published references on the same test set: Kummerfeld FF x10 vote VI 91.5, 1-1 76.0, EM F1 38.0; "
             "Struct (Ma et al.) VI 94.6, 1-1 84.2, EM F1 51.7; DiHRL VI 94.2, 1-1 84.2, EM F1 48.9; DLA+SC with Gemini 2.5 Pro "
             "VI 97.2, 1-1 90.8, EM F1 61.3; GPT-4.1 VI 95.4, 1-1 86.3, EM F1 47.5.</p>"]
    parts.append("<h2>2. Method agreement on the Discord samples (no gold yet: agreement, not accuracy)</h2>")
    for s, by in reps.items():
        ms = [m for m in methods if m in by]
        labs = {m: labels(by[m], ids_by[s]) for m in ms}
        head = "".join(f"<th>{E(m)}</th>" for m in ms)
        body = "".join(f"<tr><td>{E(a)}</td>" + "".join(f"<td>{ari(labs[a], labs[b]):.0f}</td>" for b in ms) + "</tr>" for a in ms)
        counts = "".join(f"<tr><td>{E(m)}</td><td>{len(by[m]['conversations'])}</td><td>{sum(not c['contiguous'] for c in by[m]['conversations'])}</td>"
                         f"<td>{len(by[m]['standalone'])}</td><td>{len(by[m]['ambient'])}</td>"
                         f"<td>{max((c['size'] for c in by[m]['conversations']), default=0)}</td></tr>" for m in ms)
        parts.append(f"<h3>{E(s)} ({len(ids_by[s])} messages)</h3><table><tr><th>ARI</th>{head}</tr>{body}</table>"
                     f"<table><tr><th>method</th><th>conversations</th><th>non-contiguous</th><th>standalone</th><th>ambient</th>"
                     f"<th>largest</th></tr>{counts}</table>")
    parts.append("<h2>2b. Accuracy against human labels (blind)</h2>" + human_eval(reps))
    raw = "".join(f"<details><summary>{E(n)}</summary><pre>{E((RESULTS / n).read_text()[:20000])}</pre></details>"
                  for n in ("analysis-irc-split.json", "analysis-masked.json", "oracle-irc.json", "oracle-discord.json",
                            "convmem.json", "judge-irc.Qwen4-35B-A3B.json", "judge-irc.GLM-5.3-Flash.json")
                  if (RESULTS / n).exists())
    parts.append("<h2>2c. Implicit links, long-range recovery, conversational memory (counts; tables in the README)</h2>" + raw)
    parts.append("<h2>2d. Why hidden long-range replies are not reassigned (oracle diagnosis)</h2>" + oracle_failures(samples))
    parts.append("<h2>3. Recovered conversations</h2><p class=muted>Each lane is one conversation, dots are its messages in stream "
                 "order, orange rings are bridge (overlapping) members, grey dots on the last lane are standalone or ambient messages. "
                 "Green tags mark conversations and subtopics matching the private topic probes.</p>")
    for s, by in reps.items():
        ms = [m for m in methods if m in by]
        tabs = "".join(f"<button data-m='{E(m)}' onclick=\"show('{E(s)}','{E(m)}')\">{E(m)}</button>" for m in ms)
        parts.append(f"<h3>{E(s)}</h3><div class=tabs data-tabs='{E(s)}'>{tabs}</div>")
        for m in ms:
            parts.append(f"<div data-sample='{E(s)}' data-method='{E(m)}'>{rep_section(samples[s], by[m], ids_by[s])}</div>")
    parts.append(f"<h2>4. The Panoptibot experience: six features from one graph</h2>" + features.section(samples, reps))
    parts.append(f"<h2>5. Recurring topics across samples ({E(primary)})</h2>" + cross_sample(reps, primary))
    init = "".join(f"show('{E(s)}','{E(next(m for m in methods if m in by))}');" for s, by in reps.items())
    doc = f"<!DOCTYPE html><meta charset=utf-8><title>conversation spike (private)</title><style>{CSS}{features.CSS}</style>{''.join(parts)}<script>{JS}{init}</script>"
    p = PRIVATE_DIR / "report.html"
    p.write_text(doc)
    p.chmod(0o600)
    print(f"wrote {p} ({len(doc) // 1024} KiB), primary={primary}, methods={methods}")


if __name__ == "__main__":
    main()
