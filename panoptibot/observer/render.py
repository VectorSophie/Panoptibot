"""Rendering of a Weekly Observer issue: plain statistical charts, the Discord messages, the private review page.

Charts follow a clean scientific style: one accent colour, grey for what is usual, labelled axes, no decoration.
The review page shows the issue as members would read it beside the evidence for every section (values, method,
the quoted messages, the screen's verdict, scores) and everything that was considered and left out, with why.
"""
from __future__ import annotations

import base64
import html
import io
import re
import statistics
from collections import Counter
from datetime import timedelta

from panoptibot.observer import cards as CD
from panoptibot.observer import editor as ED

ACCENT, USUAL, INK = "#3a6ea5", "#c4c4c4", "#222222"
E = html.escape
DISCORD_LIMIT = 2000


def _style(plt) -> None:
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 10.5, "axes.spines.top": False, "axes.spines.right": False,
        "axes.edgecolor": "#888888", "axes.labelcolor": INK, "xtick.color": "#555555", "ytick.color": "#555555",
        "axes.grid": True, "axes.grid.axis": "y", "grid.color": "#e6e6e6", "grid.linewidth": 0.8,
        "axes.titlesize": 12, "axes.titleweight": "bold", "axes.titlelocation": "left", "figure.dpi": 100})


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=200, bbox_inches="tight", facecolor="white")
    return buf.getvalue()


def charts(h, wk, counts, focal: int, terms: list[str]) -> dict[str, bytes]:
    """name -> PNG. Daily messages against the usual range, the clock against the usual clock, term histories."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    _style(plt)
    out = {}
    days = [wk.start + timedelta(days=d) for d in range(7)]
    this = [len(h.between(d, d + timedelta(days=1))) for d in days]
    past = [[len(h.between(d - timedelta(weeks=k), d - timedelta(weeks=k) + timedelta(days=1))) for k in range(1, 9)]
            for d in days]
    fig, ax = plt.subplots(figsize=(7.2, 3.0))
    x = range(7)
    lo = [sorted(p)[1] for p in past]
    hi = [sorted(p)[-2] for p in past]
    ax.bar(x, [h_ - l_ for l_, h_ in zip(lo, hi)], bottom=lo, width=0.7, color=USUAL, alpha=0.55,
           label="usual range (8 weeks before)")
    ax.scatter(x, this, color=ACCENT, zorder=3, s=36, label="this week")
    ax.plot(x, [statistics.median(p) for p in past], color="#8a8a8a", lw=0, marker="_", ms=22, label="usual median")
    ax.set_xticks(list(x), [d.strftime("%a\n%d %b") for d in days])
    ax.set_ylabel("messages")
    ax.set_title("Messages per day")
    ax.legend(frameon=False, fontsize=8.5, loc="upper left", ncols=3)
    ax.set_ylim(0, max(max(this), max(hi)) * 1.25)
    out["days.png"] = _png(fig)
    plt.close(fig)

    tz = h.tz
    hours = Counter(m.at.astimezone(tz).hour for m in h.between(wk.start, wk.end))
    usual = Counter(m.at.astimezone(tz).hour for k in range(1, 9) for m in h.between(wk.shifted(-k).start, wk.shifted(-k).end))
    fig, ax = plt.subplots(figsize=(7.2, 2.8))
    ax.fill_between(range(24), [usual[i] / 8 for i in range(24)], color=USUAL, alpha=0.6, step="mid",
                    label="usual week (average of 8)")
    ax.step(range(24), [hours[i] for i in range(24)], where="mid", color=ACCENT, lw=2, label="this week")
    ax.set_xticks(range(0, 24, 3), [f"{i:02d}:00" for i in range(0, 24, 3)])
    ax.set_xlim(-0.5, 23.5)
    ax.set_ylabel("messages")
    ax.set_title("The server's clock")
    ax.legend(frameon=False, fontsize=8.5, loc="upper left")
    out["clock.png"] = _png(fig)
    plt.close(fig)

    if terms:
        from panoptibot.observer import lore as L
        fig, axes = plt.subplots(len(terms), 1, figsize=(7.2, 0.9 + 0.75 * len(terms)), sharex=True, squeeze=False)
        for ax, t in zip(axes[:, 0], terms):
            s = L.series(counts, t)[: focal + 1]
            ax.bar(range(len(s)), s, color=[ACCENT if k == focal else USUAL for k in range(len(s))], width=0.85)
            ax.set_ylabel(t if len(t) <= 18 else t[:17] + "\u2026", rotation=0, ha="right", va="center", fontsize=9)
            ax.set_yticks([])
            ax.grid(False)
            ax.spines["left"].set_visible(False)
            ax.text(1.01, 0.5, f"peak {max(s)}/week", transform=ax.transAxes, fontsize=8, color="#666666", va="center")
        months = [(k, p) for k, p in enumerate(counts.periods[: focal + 1])
                  if k == 0 or p.month != counts.periods[k - 1].month]
        step = max(1, len(months) // 8)
        axes[-1, 0].set_xticks([k for k, _ in months[::step]], [f"{p:%b\n%Y}" if p.month == 1 or k == 0 else f"{p:%b}"
                                                               for k, p in months[::step]])
        axes[-1, 0].set_xlabel("uses per week (this week highlighted; each row on its own scale)")
        axes[0, 0].set_title("Words of the week, over the server's whole history")
        out["terms.png"] = _png(fig)
        plt.close(fig)
    return out


def discord_messages(issue: dict) -> list[str]:
    """The issue as Discord messages of at most 2000 characters (charts are attached to the first)."""
    parts = [f"# {issue['text']['headline']}"] if issue["text"].get("headline") else []
    for s in issue["text"]["sections"]:
        if s.get("ok") and not s.get("dropped") and s.get("body"):
            parts.append(f"## {s['heading']}\n{s['body']}" if s.get("heading") else s["body"])
    if issue["text"].get("closing"):
        parts.append(f"-# {issue['text']['closing']}")
    out, cur = [], ""
    for p in parts:
        if len(cur) + len(p) + 2 > DISCORD_LIMIT:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{p}" if cur else p
    return out + ([cur] if cur else [])


def _md(s: str) -> str:
    s = E(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*", r"<em>\1</em>", s)
    return s.replace("\n", "<br>")


CSS = """
:root{--ink:#1f1f1f;--muted:#6b6b6b;--rule:#e2e2e2;--accent:#3a6ea5;--bad:#a3402f;--paper:#fbfaf7}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);
font:16px/1.55 Charter,'Iowan Old Style',Georgia,serif}
header,main{max-width:1180px;margin:0 auto;padding:24px 20px}
header{border-bottom:1px solid var(--rule)}h1{font-size:30px;line-height:1.2;margin:4px 0 6px}
.kicker,.meta,.ev,table,.badge,details summary{font-family:-apple-system,'Segoe UI',Roboto,sans-serif}
.kicker{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
.meta{font-size:13px;color:var(--muted)}
.row{display:grid;grid-template-columns:minmax(0,620px) minmax(0,1fr);gap:36px;padding:22px 0;
border-bottom:1px solid var(--rule)}
@media(max-width:900px){.row{grid-template-columns:1fr;gap:12px}}
h2{font-size:20px;margin:0 0 6px}.body{margin:0}.badge{display:inline-block;font-size:11px;padding:1px 7px;
border-radius:9px;border:1px solid var(--rule);color:var(--muted);margin-left:6px;vertical-align:middle}
.badge.bad{color:var(--bad);border-color:var(--bad)}.dropped{opacity:.45}
.ev{font-size:13px;color:#333}.ev table{border-collapse:collapse;width:100%;margin:6px 0}
.ev td{border-top:1px solid var(--rule);padding:3px 6px;vertical-align:top}.ev td:first-child{color:var(--muted);
white-space:nowrap}.line{margin:3px 0;padding-left:8px;border-left:2px solid var(--rule)}
.line.q{border-color:var(--accent)}.line.x{border-color:var(--bad);text-decoration:line-through}
.chart{max-width:100%;margin:10px 0;border:1px solid var(--rule);background:#fff}
details summary{cursor:pointer;font-size:13px;color:var(--accent)}table.cands{font-size:13px;border-collapse:collapse;
width:100%}table.cands td,table.cands th{border-top:1px solid var(--rule);padding:4px 6px;text-align:left;
vertical-align:top}.problems{color:var(--bad);font-size:13px}
fieldset.review{font:13px -apple-system,'Segoe UI',Roboto,sans-serif;border:1px dashed var(--rule);margin:10px 0;
padding:6px 10px}fieldset.review textarea{width:100%;min-height:2.4em}code{font-size:12px}
.savebar{position:sticky;top:0;background:var(--paper);border-bottom:1px solid var(--rule);padding:6px 20px;
font:13px -apple-system,'Segoe UI',Roboto,sans-serif;z-index:1}
"""

# The reviewer's marks live in the browser (localStorage) until saved as a file, which
# `panoptibot-analysis notes --file F --who NAME` stores as labels (with the issue, or beside the report).
REVIEW_JS = """
const B=document.body.dataset,ID=B.week||B.page,K='pb-review-'+ID;
function collect(){const o=B.week?{week:B.week}:{page:B.page};document.querySelectorAll('fieldset[data-item]').forEach(f=>{
const r={};f.querySelectorAll('[data-f]').forEach(e=>{const v=e.type=='checkbox'?e.checked:e.type=='radio'?
(e.checked?e.value:undefined):e.value;if(v!==undefined&&v!==''&&v!==false)r[e.dataset.f]=v});
if(Object.keys(r).length)(o[f.dataset.kind]=o[f.dataset.kind]||{})[f.dataset.item]=r});return o}
function save(){const o=collect();localStorage.setItem(K,JSON.stringify(o));let n=0;for(const k in o)if(typeof o[k]==
'object')n+=Object.keys(o[k]).length;document.getElementById('count').textContent=n+' marked'}
function restore(){const o=JSON.parse(localStorage.getItem(K)||'null');if(!o)return;document.querySelectorAll(
'fieldset[data-item]').forEach(f=>{const r=(o[f.dataset.kind]||{})[f.dataset.item]||{};f.querySelectorAll('[data-f]')
.forEach(e=>{const v=r[e.dataset.f];if(v===undefined)return;if(e.type=='checkbox')e.checked=v;else if(e.type=='radio')
e.checked=e.value==v;else e.value=v})})}
function download(){const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(collect(),
null,1)],{type:'application/json'}));a.download='review-notes-'+ID+'.json';a.click()}
document.addEventListener('change',save);document.addEventListener('input',save);restore();save();
"""
MILD = {"conflict_between_members", "humiliation", "personal_disclosure", "romance_or_sexual", "private_details",
        "other_sensitive"}            # judgement calls, where an over-cautious screen is likeliest
CUES = {"superlative or total": r"\b(most|least|biggest|largest|longest|record|every(one|body)|no one|nobody|only|"
                                r"never|always|entire)\b",
        "number in words": r"\b(two|three|four|five|six|seven|eight|nine|ten|twelve|twenty|hundred|thousand|dozen|"
                           r"twice|half|double|triple|several)\b",
        "cause or sequence": r"\b(because|so that|which is why|led to|caused|thanks to|as a result|prompted|after which)\b",
        "history": r"\b(again|first time|since|ever|once more|revived|back in|anniversary|no longer)\b",
        "who did what to whom": r"\b(replied|ignored|agreed|argued|insisted|accused|defended|interrupted|started|won|lost)\b"}


def cues(body: str) -> list[str]:
    """Kinds of claim in a section that the verifier cannot check: where a reader should look first."""
    plain = re.sub(r"[\"\u201c][^\"\u201d]*[\"\u201d]", " ", body)
    return [k for k, rx in CUES.items() if re.search(rx, plain, re.I)]


def savebar(rid: str, back: str = "index.html") -> str:
    return (f'<div class="savebar">Review marks are kept in this browser: <span id="count"></span> · '
            f'<button onclick="download()">save review notes as a file</button> · then <code>panoptibot-analysis '
            f'notes --file review-notes-{E(rid)}.json --who NAME</code> on the GPU host · '
            f'<a href="{back}">index</a></div>')


def _radios(name: str, field: str, values: list[str]) -> str:
    return "".join(f'<label><input type="radio" name="{name}" data-f="{field}" value="{v}"> {v.replace("_", " ")}'
                   f'</label> ' for v in values)


def _opts(vals: list[str]) -> str:
    return "<option></option>" + "".join(f"<option>{v}</option>" for v in vals)


def _check(field: str, label: str) -> str:
    return f'<label><input type="checkbox" data-f="{field}"> {label}</label> '


def _review_controls(key: str, n: int, week: str) -> str:
    return (f'<fieldset class="review" data-kind="sections" data-item="{E(key)}">{_radios(f"v{n}", "verdict", ["keep", "drop", "edit"])}'
            f'· funny <select data-f="funny">{_opts(["0", "1", "2", "3"])}</select> · accurate '
            f'<select data-f="accurate">{_opts(["yes", "no", "unsure"])}</select><br>'
            f'{_check("uninteresting", "uninteresting")}{_check("repetitive", "repeats earlier issues")}'
            f'{_check("misinterpreted", "facts right, interpretation wrong")}'
            f'{_check("sensitive_missed", "should not be featured (the screen missed it)")}'
            f'<textarea data-f="note" placeholder="note (what is wrong, what would be better)"></textarea>'
            f'<details><summary>commands</summary><code>panoptibot-analysis observer drop|regenerate --week {E(week)} '
            f'--item {E(repr(key))} --note "..."</code></details></fieldset>')


def _label(c: dict) -> str:
    return E(str(c["values"].get("title") or c["values"].get("term") or c["key"]))


def screen_priority(c: dict) -> tuple[float, list[str]]:
    """Which screened-out candidates a reviewer should see first, and why: a second screening that disagreed,
    only judgement-call categories, a single category."""
    why, score = [], 0.0
    reps = c.get("screen_repeats") or []
    if any(reps):
        why.append(f"a second screening found it publishable ({sum(reps)} of {len(reps)})")
        score += 2 * sum(reps)
    d = (c.get("screen") or {}).get("dissent") or {}
    if d.get("kind") == "severe":
        why.append(f"the main screen passed it; {d['runs']} of {d['of']} repeats dissented on a severe category")
        score += 3
    cats = set((c.get("screen") or {}).get("categories") or [])
    if cats and cats <= MILD:
        why.append("judgement-call categories only")
        score += 1
    if len(cats) == 1:
        score += 0.5
    return score + min(c["values"].get("messages", 0), 300) / 1000, why


def near_misses(issue: dict, n: int = 8) -> list[dict]:
    """Publishable candidates the selection passed over that came closest: incidents the editor's read liked, then
    facts cut by a budget rather than the floor."""
    out = [c for c in issue["candidates"] if not c["selected"] and not c["why_not"].startswith(("sensitive", "evidence"))
           and ((c["kind"] == "incident" and (c.get("read") or {}).get("entertainment", 0) >= 1)
                or (c["kind"] != "incident" and c["score"] > 0 and "enough" in c["why_not"]))]
    return sorted(out, key=lambda c: -c["score"])[:n]


def _method(issue: dict) -> str:
    if "cards" not in issue:
        return ("<p>Selection is a provisional heuristic (statistical interest, the local model's entertainment read, "
                "novelty against earlier issues, diversity, a floor). The sensitivity screen and the entertainment "
                "read are model judgements, not human review. Every number, quotation and name in a passing section "
                "was checked against its item.</p>")
    notes = issue.get("layout_notes", {})
    return (f"<p>Minimal layout. Conversations: {E(str(notes.get('rule', '')))}; "
            f"{notes.get('with_an_observation', '?')} of {notes.get('conversations_screened_publishable', '?')} "
            f"publishable conversations had an observation that passed the checks, {notes.get('conversations_chosen', '?')} "
            "were chosen. Facts: statistical interest at or above the floor, not featured recently, one per family, "
            "captions filled in from their values. The screen, the observations and the comparisons are model "
            "judgements, not human review; the reference examples are the admins'.</p>"
            f"<h3>As Discord messages</h3>{CD.discord_preview_html('', issue['cards'])}")


def review_html(issue: dict, png: dict[str, bytes], frozen: str = "") -> str:
    """The review page; `frozen` names a baseline or variant, which is shown read-only (no marks to save)."""
    cands = {c["key"]: c for c in issue["candidates"]}
    img = lambda n: (f'<img class="chart" alt="{E(n)}" src="data:image/png;base64,'
                     f'{base64.b64encode(png[n]).decode()}">' if n in png else "")
    rows = []
    for k, card in enumerate(issue.get("cards", [])):        # the minimal layout: one row per card
        if card.get("withdrawn"):
            continue
        c = cands.get(card["items"][0]) or {"key": card["items"][0], "kind": "ledger", "values": {}, "lines": [],
                                             "method": ""}
        d = c.get("discovery") or {}
        meta = (f"<div class='meta'>discovery strength {d.get('strength')} · grounding {E(str(d.get('grounded')))}"
                f"{' · beat the reference examples in both orders: ' + str(c['reference_wins']) if 'reference_wins' in c else ''}"
                f"</div>" if d else "")
        if ((c.get("screen") or {}).get("dissent") or {}).get("kind") == "editorial":
            meta += "<div class='meta'><span class='badge bad'>repeat screens disagreed (editorial): check</span></div>"
        rows.append(f"""<div class="row"><div>{CD.card_html(card, png)}{meta}
{_review_controls(card['items'][0], len(rows), issue['week'])}</div>
<div class="ev">{_evidence(c, issue)}</div></div>""")
    for s in issue["text"]["sections"]:
        c = cands.get(s["item"]) or {"key": s["item"], "kind": "ledger", "values": issue.get("ledger", {}),
                                     "method": "Volume and clock facts.", "lines": []}
        badge = ('<span class="badge">dropped by editor</span>' if s.get("dropped") else
                 '<span class="badge">ok</span>' if s.get("ok") else '<span class="badge bad">failed checks</span>')
        reps = c.get("screen_repeats") or []
        if reps and not all(reps):
            badge += f'<span class="badge bad">a second screening said not publishable ({reps.count(False)} of {len(reps)})</span>'
        look = cues(s.get("body") or "")
        problems = "".join(f"<div class='problems'>attempt {k + 1}: {E('; '.join(p))}</div>"
                           for k, p in enumerate(s.get("problems", [])) if p)
        if look:
            problems += f"<div class='meta'>check first, the verifier cannot: {E(', '.join(look))}</div>"
        charts_here = img("days.png") + img("clock.png") if s["item"] == "ledger" else ""
        if c.get("kind", "").startswith("lore") and s["item"] == issue.get("first_term_key"):
            charts_here += img("terms.png")
        rows.append(f"""<div class="row{' dropped' if s.get('dropped') else ''}"><div>
<h2>{E(s.get('heading') or ('' if issue['text'].get('headings') is False else '(no heading)'))}{badge}</h2><p class="body">{_md(s.get('body') or '')}</p>{charts_here}
{problems}{_review_controls(s['item'], len(rows), issue['week'])}</div>
<div class="ev">{_evidence(c, issue)}</div></div>""")
    left_out = "".join(
        f"<tr><td>{E(c['kind'])}</td><td>{_label(c)}</td>"
        f"<td>{c['score']:.2f}</td><td>{E(c['why_not'])}</td></tr>"
        for c in sorted(issue["candidates"], key=lambda c: -c["score"]) if not c["selected"])
    screened = sorted((c for c in issue["candidates"] if c["why_not"].startswith("sensitive")),
                      key=lambda c: -screen_priority(c)[0])

    def screen_row(k: int, c: dict) -> str:
        why = screen_priority(c)[1]
        return f"""<div class="row"><div><div class="meta">{E(c['kind'])} · {_label(c)} ·
{E(', '.join((c.get('screen') or {}).get('categories') or []))}{' · ' + E('; '.join(why)) if why else ''}</div>
<fieldset class="review" data-kind="screen" data-item="{E(c['key'])}">{_radios(f"s{k}", "screen", ["right", "wrong"])}
<span class="meta">(right to keep out / wrong: fine to feature)</span>
<textarea data-f="note" placeholder="note"></textarea></fieldset></div>
<div class="ev"><details><summary>show what the screen saw</summary>{_evidence(c, issue)}</details></div></div>"""
    first, rest = screened[:10], screened[10:]
    screened_html = "".join(screen_row(k, c) for k, c in enumerate(first)) + (
        f"<details><summary>the other {len(rest)}, if you have time</summary>"
        + "".join(screen_row(k + 10, c) for k, c in enumerate(rest)) + "</details>" if rest else "")
    misses = near_misses(issue)
    misses_html = "".join(f"""<div class="row"><div><div class="meta">{E(c['kind'])} · {_label(c)} · score
{c['score']:.2f} · {E(c['why_not'] or 'not chosen')}</div><fieldset class="review" data-kind="left_out" data-item="{E(c['key'])}">
{_check("should_include", "should have been in this issue")}<textarea data-f="note" placeholder="note"></textarea>
</fieldset></div><div class="ev"><details><summary>evidence</summary>{_evidence(c, issue)}</details></div></div>"""
                          for c in misses)
    whole = (f'<fieldset class="review" data-kind="issue" data-item="issue"><b>The issue as a whole</b> · captures the '
             f'week <select data-f="captures_week">{_opts(["yes", "partly", "no"])}</select> · narrator '
             f'<select data-f="narrator">{_opts(["0", "1", "2", "3"])}</select> · humour '
             f'<select data-f="humour">{_opts(["0", "1", "2", "3"])}</select> · '
             f'{_check("screen_too_aggressive", "the screen kept out too much")}'
             f'<textarea data-f="missing" placeholder="incidents worth including that are not here at all (a few words '
             f'each is enough)"></textarea><textarea data-f="note" placeholder="anything else"></textarea></fieldset>')
    review_log = [f"{n['at']} notes by {n['by']}: " + ", ".join(f"{len(v)} {k}" for k, v in n.items()
                                                                if isinstance(v, dict)) for n in issue.get("review_notes", [])]
    p = issue["provenance"]
    t = issue["text"]
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Weekly Observer {E(issue['week'])} (private draft)</title>
<style>{CSS}{'fieldset.review{display:none}' if frozen else ''}</style></head><body data-week="{E(issue['week'])}">
{('<div class="savebar" style="background:#7a1f1f">Contaminated historical baseline: ' + E(issue['contaminated']) + ' Not for publication, selection or training.</div>') if issue.get('contaminated') else ''}{f'<div class="savebar">Frozen copy: {E(frozen)}. Read-only; review the current drafts from the index.</div>' if frozen
 else savebar(issue['week'], '../index.html')}
<header><div class="kicker">The Weekly Observer · {E(issue['week'])} · private draft,
status: {E(issue['status'])}</div><h1>{E(t.get('headline') or '(no headline)')}</h1>
<div class="meta">{E(issue['range'])} · {issue['summary']['selected']} items from {issue['summary']['candidates']}
candidates · {issue['summary']['screened_out']} kept out by the sensitivity screen{' · a quiet week' if issue['summary']['quiet'] else ''}
· model {E(p['model'])} · prompts {E(p['prompt_sha'])} · code {E(p['code'][:12])}</div>
<div class="meta">Every mark is optional; an unmarked item is not taken as approval.</div>{whole}</header><main>
{''.join(rows)}
{f'<p><em>{E(t["closing"])}</em></p>' if t.get('closing') else ''}
<h2 style="margin-top:28px">Kept out by the sensitivity screen ({len(screened)})</h2><p class="meta">Each was judged
not publishable by the local model. The ten most worth checking come first (a second screening disagreed, only
judgement-call categories, or a single category). Collapsed because some of it is sensitive by design.</p>{screened_html}
<h2 style="margin-top:28px">Near misses ({len(misses)})</h2><p class="meta">Publishable material the selection passed
over that came closest. Tick what should have been in.</p>{misses_html}
<h2 style="margin-top:28px">Considered and left out</h2><table class="cands"><tr><th>kind</th><th>what</th><th>score</th>
<th>why</th></tr>{left_out}</table>
<h2 style="margin-top:28px">Coverage and method</h2><div class="ev"><p>{E(issue['coverage'])}</p>
{_method(issue)}
<p>Timings: {E(str(p.get('seconds')))} · LLM usage: {E(str(p.get('usage')))}</p></div>
<h2 style="margin-top:28px">Review log</h2><div class="ev">{''.join(f"<div>{E(x)}</div>" for x in issue.get('log', []) + review_log) or 'none yet'}</div>
</main>{'' if frozen else f'<script>{REVIEW_JS}</script>'}</body></html>"""


def _evidence(c: dict, issue: dict) -> str:
    vals = "".join(f"<tr><td>{E(k)}</td><td>{E(str(v))}</td></tr>" for k, v in c.get("values", {}).items())
    unsafe = ED.screened_out(c)
    best = set((c.get("read") or {}).get("best_lines") or [])
    lines = "".join(
        f"<div class='line{' x' if l['id'] in unsafe else ' q' if l['n'] in best else ''}'>[{l['n']}] "
        f"<strong>{E(l['author'])}</strong> <span class='meta'>{E(l['at'])} · {l['id']}</span><br>{E(l['text'])}</div>"
        for l in c.get("lines", []))
    screen = c.get("screen") or {}
    read = c.get("read") or {}
    extra = ""
    if screen:
        extra += (f"<tr><td>screen</td><td>{'publishable' if screen.get('publishable') else 'not publishable'}"
                  f"{' (' + ', '.join(screen.get('categories') or []) + ')' if screen.get('categories') else ''}: "
                  f"{E(screen.get('reason', ''))}</td></tr>")
    if screen.get("repeats") is not None:
        d = screen.get("dissent") or {}
        said = ", ".join("publishable" if r["publishable"] else "not publishable" for r in screen["repeats"])
        extra += (f"<tr><td>repeat screens</td><td>{E(said) or 'none answered'}"
                  + (f"; disagreement: {E(d['kind'])}" + (f" ({E(', '.join(d['categories']))})" if d.get("categories") else "")
                     + {"severe": ", kept out", "severe lines": ", those lines kept out",
                        "editorial": ", left to the main screen: please check"}.get(d["kind"], "") if d else "")
                  + "</td></tr>")
    if read:
        extra += f"<tr><td>editor's read</td><td>{read.get('entertainment')}/3: {E(read.get('hook', ''))}</td></tr>"
    if c.get("score"):
        extra += f"<tr><td>score</td><td>{c['score']:.2f}</td></tr>"
    convs = ", ".join(str(x) for x in c.get("conversations", []))
    if c.get("conversation_now"):
        convs += " (since rebuilt into " + ", ".join(map(str, c["conversation_now"])) + ")"
    return (f"<div class='meta'>{E(c.get('kind', ''))} · {E(c['key'])}{' · conversations ' + convs if convs else ''}</div>"
            f"<table>{vals}{extra}<tr><td>method</td><td>{E(c.get('method', ''))}</td></tr></table>"
            + (f"<details><summary>{len(c.get('lines', []))} lines shown to the models (blue: chosen to quote, "
               f"struck: not to be quoted)</summary>{lines}</details>" if lines else ""))


def index_html(issues: list[dict], reports: dict[str, bool], frozen: list[tuple[str, list[str]]] = (),
               report_notes: dict[str, int] | None = None) -> str:
    """The private review index: every draft issue with its state, and the analytical reports."""
    rows = "".join(
        f"<tr><td><a href='{E(i['week'])}/review.html'>{E(i['week'])}</a></td><td>{E(i['text'].get('headline') or '')}"
        f"</td><td>{E(i['status'])}</td><td>{sum(1 for s in i['text']['sections'] if s.get('ok') and not s.get('dropped'))}"
        f" of {len(i['text']['sections'])}</td><td>{i['summary']['screened_out']}</td>"
        f"<td>{len(i.get('review_notes', []))}</td></tr>" for i in issues)
    about = {"lore.html": "Lore Evolution: the server's expressions, their origins, spread and life",
             "chronicle.html": "Chronicle: what mattered against what was loud, and the evidence for each",
             "atlas.html": "Culture Atlas: who talks to whom, normalised by activity, and changes per member",
             "../audit_probe/cases.html": "Audit probe: representative proposed splits, shown in context"}
    report_notes = report_notes or {}
    page_of = lambda n: n.removesuffix(".html")   # noqa: E731
    links = "".join((f"<li><a href='{E(n)}'>{E(about[n])}</a>"
                     + (f" · review notes stored: {report_notes[page_of(n)]}" if report_notes.get(page_of(n)) else "")
                     + "</li>") if ok else f"<li>{E(about[n])} (not built)</li>" for n, ok in reports.items())
    frozen_html = "".join(f"<li>{E(f)}: " + " ".join(f"<a href='{E(f)}/{E(w)}/review.html'>{E(w)}</a>" for w in weeks)
                          + "</li>" for f, weeks in frozen)
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Panoptibot private review</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><style>{CSS}</style></head><body><header>
<div class="kicker">Panoptibot · private review index · contains message text: keep on authorized machines</div>
<h1>Drafts and reports</h1><div class="meta">Nothing here has been posted. Each issue's page has the evidence beside
every section, review marks you can save as a file, and the commands to drop, regenerate or edit a section.</div>
</header><main><h2 style="margin-top:20px">The Weekly Observer, private drafts</h2><table class="cands"><tr><th>week</th>
<th>headline</th><th>status</th><th>sections passing</th><th>kept out by the screen</th><th>review notes</th></tr>
{rows}</table><h2 style="margin-top:28px">Reports</h2><ul class="meta">{links}</ul>
<h2 style="margin-top:28px">Frozen baselines and variants (read-only)</h2><ul class="meta">{frozen_html or '<li>none</li>'}
</ul></main></body></html>"""
