"""Panoptibot features rendered from one conversation graph: Recall, Catch-up, Chronicle, Lore Evolution, Culture
Atlas, Weekly Observer. Every view reads the same representation (conversations, subtopics, associations,
relations); only the selection and presentation differ.

  python features.py prep      GPU + local LLM: probe/summary embeddings, recall hits, Chronicle captions, Weekly
                               Observer issues -> private/features.json (0600). Run under gpuq -G 1.
  report.py calls section() to render the views into the private report. Nothing here prints content.

The primary representation is PB_PRIMARY, else the retrieval-augmented ensemble if it exists, else the ensemble.
"""
from __future__ import annotations

import asyncio
import html
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone

import numpy as np

from data import PRIVATE_DIR, load_dataset
from encode import CACHE

E = html.escape
STYLE = ("Write plainly and specifically. No slogans, no hype, no em dashes, no emoji. Never use the patterns "
         "'it's not X, it's Y' or 'X was this. You didn't.'. Only state what the supplied material shows.")
RECALL_TASK = "Given a question about what a group chat discussed, retrieve messages from conversations about it"
TOKEN = re.compile(r"[^\W\d_][\w'-]{2,}", re.U)
FEATURES = PRIVATE_DIR / "features.json"


def primary_of(reps):
    names = {m for by in reps.values() for m in by}
    want = os.environ.get("PB_PRIMARY")
    for cand in [want, "ensemble:Qwen4-35B-A3B+think+ra", "ensemble:Qwen4-35B-A3B+think"]:
        if cand and cand in names:
            return cand
    return sorted(names)[0]


def when(m, fmt="%Y-%m-%d %H:%M"):
    return datetime.fromtimestamp(m["t"], timezone.utc).strftime(fmt)


def convs_of(reps, primary):
    """(sample, conversation) for every described conversation of the primary method, oldest first."""
    out = [(s, c) for s, by in reps.items() for c in by.get(primary, {}).get("conversations", []) if c.get("summary")]
    return out


# ---------------- prep (GPU / LLM) ----------------
async def _llm(client, body, max_tokens=1200):
    from llm_dla import complete
    r = await complete(client, model="Qwen4-35B-A3B", temperature=0.4, max_tokens=max_tokens,
                       messages=[{"role": "user", "content": body}], extra_body={"chat_template_kwargs": {"enable_thinking": False}})
    return (r.choices[0].message.content or "").strip()


def quote(msgs, i, n=220):
    return f"{msgs[i]['name']}: {(msgs[i]['text'] or '[attachment]')[:n]}"


def prep():
    from openai import AsyncOpenAI
    from encode import embed_texts
    from llm_dla import ENDPOINT
    from titles import PROBES
    reps = json.loads((PRIVATE_DIR / "representations.json").read_text())
    samples = {f["name"]: f["messages"] for f in load_dataset("discord")}
    primary = primary_of(reps)
    items = convs_of(reps, primary)
    em = np.load(CACHE / "emb" / "Qwen__Qwen3-Embedding-4B" / "discord.npz")
    summ = embed_texts([f"{c['summary']['title']}. {c['summary']['description']}" for _, c in items])
    qv = embed_texts(list(PROBES.values()), RECALL_TASK)
    recall = {}
    for (key, _), q in zip(PROBES.items(), qv):
        scored = []
        for k, (s, c) in enumerate(items):
            mv = em[s][c["members"]].astype(np.float32) @ q
            best = int(np.argmax(mv))
            scored.append((0.5 * float(summ[k] @ q) + 0.5 * float(mv[best]), s, c["id"], c["members"][best]))
        recall[key] = [{"score": round(sc, 3), "sample": s, "conv": cid, "hit": hit} for sc, s, cid, hit in sorted(scored, reverse=True)[:3]]

    async def texts():
        client = AsyncOpenAI(base_url=ENDPOINT, api_key="local", timeout=900)
        jobs = {}
        for s, by in reps.items():
            rep = by.get(primary)
            if not rep:
                continue
            msgs = samples[s]
            for c in rep["conversations"]:
                if c["id"] in rep["significant"] and c.get("summary"):
                    sm = c["summary"]
                    ev = "\n".join(quote(msgs, i) for i in sm["evidence"][:4])
                    jobs[("caption", s, c["id"])] = _llm(client, (
                        f"You write one-line captions for a friend group's chronicle of its own chat history.\n"
                        f"Conversation: {sm['title']}\nWhat happened: {sm['description']}\nQuoted messages:\n{ev}\n\n"
                        f"Write a single caption of at most 20 words. It may be wry or affectionate, but it must be accurate to the "
                        f"quotes and must not invent events. {STYLE} Return only the caption."), 200)
            span = (msgs[rep["sessions"][-1][-1]]["t"] - msgs[rep["sessions"][0][0]]["t"]) / 86400
            if span >= 1:
                top = sorted((c for c in rep["conversations"] if c.get("summary")), key=lambda c: -c["size"])[:8]
                facts = "\n".join(f"- {c['summary']['title']} ({c['size']} messages, {len(c['participants'])} people, "
                                  f"{len(c['sessions'])} sittings): {c['summary']['description']}" for c in top)
                lore = ", ".join(t for t, _ in lore_terms(samples).get(s, [])[:8])
                jobs[("weekly", s, "")] = _llm(client, (
                    f"You are The Weekly Observer, the bot that writes a short digest of a friend group's Discord for its members.\n"
                    f"Period: {when(msgs[rep['sessions'][0][0]], '%Y-%m-%d')} to {when(msgs[rep['sessions'][-1][-1]], '%Y-%m-%d')}, "
                    f"{rep['n_messages']} messages in {len(rep['conversations'])} conversations.\nLargest conversations:\n{facts}\n"
                    f"Words that were unusually frequent this period: {lore}\n\n"
                    f"Write the digest: a headline line, then three to five short paragraphs, each about one conversation, naming who "
                    f"carried it. Under 220 words. Warm and observant, never sarcastic about a person. {STYLE}"), 900)
        out = dict(zip(jobs, await asyncio.gather(*jobs.values())))
        return out
    gen = asyncio.run(texts())
    res = {"primary": primary, "recall": recall,
           "captions": {f"{s}/{cid}": v for (kind, s, cid), v in gen.items() if kind == "caption"},
           "weekly": {s: v for (kind, s, _), v in gen.items() if kind == "weekly"}}
    FEATURES.write_text(json.dumps(res, ensure_ascii=False))
    FEATURES.chmod(0o600)
    print(f"features: primary {primary}, recall probes {len(recall)}, captions {len(res['captions'])}, weekly issues {len(res['weekly'])}")


# ---------------- lore: weighted log-odds with an informative Dirichlet prior (Monroe et al. 2008) ----------------
def lore_terms(samples, k=15):
    """Per period: terms over-represented against the server's other periods. Monroe et al. (2008) weighted log-odds
    with an informative Dirichlet prior; the prior is the server's own pooled counts (alpha_w = pooled count of w)."""
    counts = {s: Counter(w.lower() for m in msgs if m.get("annotated") for w in TOKEN.findall(m["text"] or "")) for s, msgs in samples.items()}
    total = sum(counts.values(), Counter())
    a0 = sum(total.values())
    out = {}
    for s, c in counts.items():
        rest = total - c
        n1, n2 = sum(c.values()), sum(rest.values())
        scores = []
        for w, y1 in c.items():
            if y1 < 5:
                continue
            aw, y2 = total[w], rest[w]
            delta = math.log((y1 + aw) / (n1 + a0 - y1 - aw)) - math.log((y2 + aw) / (n2 + a0 - y2 - aw))
            scores.append((delta / math.sqrt(1 / (y1 + aw) + 1 / (y2 + aw)), w))
        out[s] = [(w, round(z, 1)) for z, w in sorted(scores, reverse=True)[:k]]
    return out


# ---------------- render ----------------
def card(title, body, meta=""):
    return f"<div class=fcard><div class=ftitle>{title}</div><div class=fmeta>{meta}</div>{body}</div>"


def msg_html(msgs, i, hl=False):
    m = msgs[i]
    return (f"<div class='fmsg{' hl' if hl else ''}'><span class=muted>{E(when(m, '%m-%d %H:%M'))}</span> <b>{E(m['name'])}</b> "
            f"{E((m['text'] or '[attachment]')[:300])}</div>")


def local_context(rep, i):
    """The hit's reply neighbourhood from the graph: up to two ancestors and two replies."""
    parent = {a["child"]: a["parent"] for a in rep["associations"] if a["type"] in ("responds_to", "same_author_continuation")}
    kids = defaultdict(list)
    for c, p in parent.items():
        kids[p].append(c)
    up, x = [], i
    for _ in range(2):
        if x in parent and parent[x] != x:
            x = parent[x]
            up.append(x)
    return sorted(up) + [i] + sorted(kids.get(i, []))[:2]


def subtopic_list(c):
    titles = c["summary"].get("subtopics", [])
    groups = next((lv["groups"] for lv in c["subtopics"] if lv["resolution"] == 0.08), [])
    li = "".join(f"<li>{E(g.get('title', ''))} <span class=muted>({len(groups[g['group']]) if g.get('group') is not None and g['group'] < len(groups) else '?'} messages)</span></li>"
                 for g in titles if g.get("title"))
    return f"<ul class=sub>{li}</ul>" if li else ""


def related(rep, c, by_id):
    out = []
    for r in rep["relations"]:
        ends = (r.get("from"), r.get("to")) if r["type"] == "continues" else (r.get("a"), r.get("b"))
        if c["id"] in ends:
            other = by_id.get(ends[1] if ends[0] == c["id"] else ends[0])
            if other and other.get("summary"):
                label = "possible continuation (same people, similar topic, after a pause)" if r["type"] == "continues" else "related topic"
                out.append(f"<li>{E(label)}: {E(other['summary']['title'])}</li>")
    return f"<ul class=sub>{''.join(out)}</ul>" if out else ""


def section(samples, reps, primary=None):
    feats = json.loads(FEATURES.read_text()) if FEATURES.exists() else {}
    primary = primary or feats.get("primary") or primary_of(reps)
    items = convs_of(reps, primary)
    by_key = {(s, c["id"]): c for s, c in items}
    parts = [f"<p class=muted>All six views below are generated from the same representation ({E(primary)}): conversations, "
             f"their subtopics, reply associations and relations. Real messages; private.</p>"]

    # Recall
    rec = []
    for probe, hits in feats.get("recall", {}).items():
        cards = []
        for h in hits:
            c, rep, msgs = by_key.get((h["sample"], h["conv"])), reps[h["sample"]][primary], samples[h["sample"]]
            if not c:
                continue
            ctx = "".join(msg_html(msgs, i, i == h["hit"]) for i in local_context(rep, h["hit"]))
            ev = "".join(msg_html(msgs, i) for i in c["summary"]["evidence"][:2] if i not in local_context(rep, h["hit"]))
            body = (f"<p>{E(c['summary']['description'])}</p>{subtopic_list(c)}<div class=flabel>matching message in its thread</div>{ctx}"
                    + (f"<div class=flabel>supporting evidence</div>{ev}" if ev else "") + related(rep, c, {x['id']: x for x in rep['conversations']}))
            cards.append(card(E(c["summary"]["title"]), body, f"{E(h['sample'])} &middot; {E(when(msgs[c['members'][0]], '%Y-%m-%d'))} &middot; "
                              f"{c['size']} messages &middot; {E(', '.join(c['participants'][:6]))} &middot; score {h['score']}"))
        rec.append(f"<h4>/recall probe <code>{E(probe)}</code></h4>{''.join(cards)}")
    parts.append("<h3>Recall</h3><p class=muted>A query returns whole conversations ranked by summary and message similarity, "
                 "with the matching message shown inside its reply thread, the subtopic it belongs to and related conversations. "
                 "Queries are the private topic probes.</p>" + ("".join(rec) or "<p class=muted>run features.py prep</p>"))

    # Catch-up
    cu = []
    for s, by in reps.items():
        rep, msgs = by.get(primary), samples[s]
        if not rep or (msgs[rep["sessions"][-1][-1]]["t"] - msgs[rep["sessions"][0][0]]["t"]) < 86400:
            continue
        ids = [i for ss in rep["sessions"] for i in ss]
        best = None
        for person in {msgs[i]["name"] for i in ids}:
            own = [i for i in ids if msgs[i]["name"] == person]
            for a, b in zip(own, own[1:]):
                missed = sum(1 for i in ids if a < i < b)
                if msgs[b]["t"] - msgs[a]["t"] > 8 * 3600 and missed >= 40 and (best is None or missed > best[0]):
                    best = (missed, person, a, b)
        if not best:
            continue
        missed, person, a, b = best
        active = []
        for c in rep["conversations"]:
            inside = [i for i in c["members"] if a < i < b]
            if len(inside) >= 3 and c.get("summary"):
                mine = any(msgs[i]["name"] == person for i in c["members"] if i <= a)
                pinged = sum(1 for i in inside if msgs[i].get("reply_to") is not None and msgs[msgs[i]["reply_to"]]["name"] == person)
                active.append((mine, len(inside), pinged, c, inside))
        active.sort(key=lambda x: (-x[0], -x[1]))
        rows = "".join(
            card(E(c["summary"]["title"]),
                 f"<p>{E(c['summary']['description'])}</p>"
                 + "".join(msg_html(msgs, i) for i in [k for k in c["summary"]["evidence"] if a < k < b][:2]),
                 f"{n} new messages" + (" &middot; you were part of this before you left" if mine else "")
                 + (f" &middot; {p} replies to you" if p else "") + f" &middot; {E(', '.join(sorted({msgs[i]['name'] for i in inside})))}")
            for mine, n, p, c, inside in active[:5])
        cu.append(f"<h4>{E(person)}, away {E(when(msgs[a]))} to {E(when(msgs[b]))} ({s})</h4><p>{missed} messages in "
                  f"{len(active)} conversations while you were away. Conversations you were already in come first.</p>{rows}")
    parts.append("<h3>Catch-up</h3><p class=muted>For the member with the longest absence in each multi-day sample: what happened, "
                 "in conversation units, ordered by whether they were part of it.</p>" + ("".join(cu) or "<p class=muted>no multi-day sample</p>"))

    # Chronicle
    entries = []
    for s, c in items:
        rep, msgs = reps[s][primary], samples[s]
        if c["id"] not in rep["significant"]:
            continue
        cap = feats.get("captions", {}).get(f"{s}/{c['id']}", "")
        entries.append((msgs[c["members"][0]]["t"], card(
            E(c["summary"]["title"]),
            (f"<p class=caption>{E(cap)}</p>" if cap else "") + f"<p>{E(c['summary']['description'])}</p>{subtopic_list(c)}"
            + "".join(msg_html(msgs, i) for i in c["summary"]["evidence"][:2]),
            f"{E(when(msgs[c['members'][0]], '%Y-%m-%d'))} &middot; {c['size']} messages over {len(c['sessions'])} sittings &middot; "
            f"{E(', '.join(c['participants'][:6]))}")))
    parts.append("<h3>Chronicle</h3><p class=muted>Significant conversations (size times participants) in date order, each with its "
                 "grounded description, evidence quotes and a caption written under the style guide.</p>"
                 + "".join(x for _, x in sorted(entries)))

    # Lore Evolution
    order = sorted(samples, key=lambda s: samples[s][0]["t"])
    lt = lore_terms(samples)
    counts = {s: Counter(w.lower() for m in samples[s] if m.get("annotated") for w in TOKEN.findall(m["text"] or "")) for s in order}
    sizes = {s: max(1, sum(counts[s].values())) for s in order}
    rows = []
    for s in order:
        for w, z in lt.get(s, [])[:4]:
            per = [1000 * counts[x][w] / sizes[x] for x in order]
            spark = "".join(f"<span class=bar style='height:{4 + 36 * v / max(per)}px' title='{x}: {v:.1f} per 1k words'></span>" for x, v in zip(order, per))
            rep, msgs = reps[s].get(primary), samples[s]
            where = Counter()
            for c in (rep or {}).get("conversations", []):
                if c.get("summary"):
                    where[c["summary"]["title"]] += sum(w in (msgs[i]["text"] or "").lower() for i in c["members"])
            first = next((i for i in sorted(m["idx"] for m in msgs if m.get("annotated")) if w in (msgs[i]["text"] or "").lower()), None)
            rows.append(f"<tr><td><b>{E(w)}</b></td><td>{E(s)}</td><td>{z}</td><td class=spark>{spark}</td>"
                        f"<td>{E('; '.join(t for t, n in where.most_common(2) if n))}</td><td>{msg_html(msgs, first) if first is not None else ''}</td></tr>")
    parts.append("<h3>Lore Evolution</h3><p class=muted>Terms each period over-uses relative to the server's other periods (weighted "
                 "log-odds, informative Dirichlet prior from the server's own history), their rate across all sampled periods in date "
                 f"order ({E(', '.join(order))}), the conversations that carried them and the first use in the period.</p>"
                 "<table><tr><th>term</th><th>period</th><th>z</th><th>rate over time</th><th>carried by</th><th>first use</th></tr>"
                 + "".join(rows) + "</table>")

    # Culture Atlas
    em = np.load(CACHE / "emb" / "Qwen__Qwen3-Embedding-4B" / "discord.npz")
    big = [(s, c) for s, c in items if c["size"] >= 8]
    if big:
        mu = np.concatenate([em[s].astype(np.float32) for s in samples]).mean(0)
        V = np.stack([em[s][c["members"]].astype(np.float32).mean(0) - mu for s, c in big])
        V /= np.linalg.norm(V, axis=1, keepdims=True) + 1e-9
        S = V @ V.T
        cut = max(0.4, float(np.percentile(S[np.triu_indices(len(big), 1)], 97)))
        parent = list(range(len(big)))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for x in range(len(big)):
            for y in range(x + 1, len(big)):
                if S[x, y] >= cut and big[x][0] != big[y][0]:
                    parent[find(x)] = find(y)
        groups = defaultdict(list)
        for k in range(len(big)):
            groups[find(k)].append(k)
        topics = [g for g in groups.values() if len({big[k][0] for k in g}) >= 2]
        topics.sort(key=lambda g: -sum(big[k][1]["size"] for k in g))
        people = Counter()
        cells = defaultdict(Counter)
        names = []
        for t_i, g in enumerate(topics[:8]):
            central = max(g, key=lambda k: sum(S[k, j] for j in g))
            names.append(big[central][1]["summary"]["title"])
            for k in g:
                s, c = big[k]
                for i in c["members"]:
                    cells[samples[s][i]["name"]][t_i] += 1
                    people[samples[s][i]["name"]] += 1
        head = "".join(f"<th title='{E(n)}'>{E(n[:28])}</th>" for n in names)
        body = ""
        for p, _ in people.most_common(10):
            tot = sum(cells[p].values())
            body += f"<tr><td>{E(p)}</td>" + "".join(
                f"<td style='background:rgba(31,119,180,{min(1, cells[p][t] / max(1, tot) * 2):.2f})'>{cells[p][t] or ''}</td>" for t in range(len(names))) + "</tr>"
        spans = "".join(f"<li>{E(n)}: {E(', '.join(sorted({big[k][0] for k in topics[t]})))} "
                        f"({sum(big[k][1]['size'] for k in topics[t])} messages)</li>" for t, n in enumerate(names))
        starters = Counter(samples[s][c["members"][0]]["name"] for s, c in items)
        parts.append("<h3>Culture Atlas</h3><p class=muted>Recurring topics are clusters of conversations from different periods "
                     "(mean-centred conversation centroids, top 3% similarity). Cells: messages each person contributed to each recurring "
                     "topic; shading is the share of that person's topic messages.</p>"
                     f"<ul class=sub>{spans}</ul><table><tr><th>person</th>{head}</tr>{body}</table>"
                     f"<p>Who starts conversations: {E(', '.join(f'{p} {n}' for p, n in starters.most_common(8)))}</p>")

    # Weekly Observer
    wk = []
    for s, text in feats.get("weekly", {}).items():
        rep, msgs = reps[s][primary], samples[s]
        stats = (f"{rep['n_messages']} messages &middot; {len(rep['conversations'])} conversations &middot; {len(rep['sessions'])} sittings "
                 f"&middot; {len({msgs[i]['name'] for ss in rep['sessions'] for i in ss})} people")
        wk.append(card(f"The Weekly Observer &middot; {E(when(msgs[rep['sessions'][0][0]], '%b %d'))} to "
                       f"{E(when(msgs[rep['sessions'][-1][-1]], '%b %d'))}", f"<div class=digest>{E(text)}</div>", stats))
    parts.append("<h3>Weekly Observer</h3><p class=muted>The digest written by the local LLM from the period's conversation "
                 "titles, grounded descriptions and lore terms (no raw messages), under the style guide.</p>"
                 + ("".join(wk) or "<p class=muted>run features.py prep</p>"))

    # one conversation, six views
    if items:
        s, c = max(items, key=lambda x: x[1]["size"] * len(x[1]["participants"]))
        rep, msgs = reps[s][primary], samples[s]
        in_recall = [p for p, hs in feats.get("recall", {}).items() if any(h["sample"] == s and h["conv"] == c["id"] for h in hs)]
        terms = [w for w, _ in lt.get(s, []) if sum(w in (msgs[i]["text"] or "").lower() for i in c["members"]) >= 3][:6]
        who = Counter(msgs[i]["name"] for i in c["members"]).most_common(4)
        parts.append("<h3>One conversation, six views</h3>" + card(
            E(c["summary"]["title"]),
            "<ul>"
            f"<li><b>Recall</b>: {'returned for ' + E(', '.join(in_recall)) if in_recall else 'not among the top hits for the probes'}; "
            f"its {len(c['summary'].get('subtopics', []))} subtopics make it findable by part.</li>"
            f"<li><b>Catch-up</b>: spans {len(c['sessions'])} sittings, so someone away mid-way gets it as one item with the new messages counted.</li>"
            f"<li><b>Chronicle</b>: {'a chronicle entry' if c['id'] in rep['significant'] else 'not significant enough for the chronicle'}"
            f"{': ' + E(feats.get('captions', {}).get(s + '/' + c['id'], '')) if c['id'] in rep['significant'] else ''}</li>"
            f"<li><b>Lore Evolution</b>: carries period terms {E(', '.join(terms) or 'none')}.</li>"
            f"<li><b>Culture Atlas</b>: carried by {E(', '.join(f'{p} ({n})' for p, n in who))}.</li>"
            f"<li><b>Weekly Observer</b>: one of the period's largest conversations ({c['size']} messages).</li></ul>",
            f"{E(s)} &middot; {c['size']} messages &middot; {len(c['participants'])} people"))
    return "".join(parts)


CSS = """.fcard{border:1px solid #ccd;border-radius:8px;padding:10px 14px;margin:10px 0;background:#fbfbfe;max-width:900px}
.ftitle{font-weight:600;font-size:1.05em}.fmeta{color:#667;font-size:.85em;margin-bottom:6px}.fmsg{font-size:.9em;margin:2px 0;padding:2px 6px;border-left:3px solid #dde}
.fmsg.hl{border-left-color:#e67e22;background:#fff4e6}.flabel{font-size:.8em;color:#889;margin-top:6px}.sub{margin:4px 0 4px 18px;font-size:.9em}
.caption{font-style:italic}.digest{white-space:pre-wrap;line-height:1.45}.spark{white-space:nowrap}.bar{display:inline-block;width:7px;margin-right:2px;background:#1f77b4;vertical-align:bottom}"""


def _check():
    """Synthetic self-check (not real data): a term used heavily in one period only must top that period."""
    mk = lambda words: [{"annotated": True, "text": w} for w in words]  # noqa: E731
    base = ["hello there friend", "what are we playing tonight", "the game was good"] * 30
    samples = {"p1": mk(base + ["the marmalade incident again"] * 12), "p2": mk(base), "p3": mk(base)}
    top = lore_terms(samples)
    assert top["p1"][0][0] in ("marmalade", "incident"), top["p1"][:3]
    assert all(w not in ("marmalade", "incident") for w, _ in top["p2"]), top["p2"][:3]
    print("lore_terms self-check ok")


if __name__ == "__main__":
    {"prep": prep, "check": _check}[sys.argv[1]]()
