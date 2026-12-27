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
            parts.append(f"## {s['heading']}\n{s['body']}")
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
"""


def review_html(issue: dict, png: dict[str, bytes]) -> str:
    cands = {c["key"]: c for c in issue["candidates"]}
    img = lambda n: (f'<img class="chart" alt="{E(n)}" src="data:image/png;base64,'
                     f'{base64.b64encode(png[n]).decode()}">' if n in png else "")
    rows = []
    for s in issue["text"]["sections"]:
        c = cands.get(s["item"]) or {"key": s["item"], "kind": "ledger", "values": issue.get("ledger", {}),
                                     "method": "Volume and clock facts.", "lines": []}
        badge = ('<span class="badge">dropped by editor</span>' if s.get("dropped") else
                 '<span class="badge">ok</span>' if s.get("ok") else '<span class="badge bad">failed checks</span>')
        problems = "".join(f"<div class='problems'>attempt {k + 1}: {E('; '.join(p))}</div>"
                           for k, p in enumerate(s.get("problems", [])) if p)
        charts_here = img("days.png") + img("clock.png") if s["item"] == "ledger" else ""
        if c.get("kind", "").startswith("lore") and s["item"] == issue.get("first_term_key"):
            charts_here += img("terms.png")
        rows.append(f"""<div class="row{' dropped' if s.get('dropped') else ''}"><div>
<h2>{E(s.get('heading') or '(no heading)')}{badge}</h2><p class="body">{_md(s.get('body') or '')}</p>{charts_here}
{problems}</div><div class="ev">{_evidence(c, issue)}</div></div>""")
    left_out = "".join(
        f"<tr><td>{E(c['kind'])}</td><td>{E(str(c['values'].get('title') or c['values'].get('term') or c['key']))}</td>"
        f"<td>{c['score']:.2f}</td><td>{E(c['why_not'])}</td></tr>"
        for c in sorted(issue["candidates"], key=lambda c: -c["score"]) if not c["selected"])
    p = issue["provenance"]
    t = issue["text"]
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Weekly Observer {E(issue['week'])} (private draft)</title>
<style>{CSS}</style></head><body><header><div class="kicker">The Weekly Observer · {E(issue['week'])} · private draft,
status: {E(issue['status'])}</div><h1>{E(t.get('headline') or '(no headline)')}</h1>
<div class="meta">{E(issue['range'])} · {issue['summary']['selected']} items from {issue['summary']['candidates']}
candidates · {issue['summary']['screened_out']} kept out by the sensitivity screen{' · a quiet week' if issue['summary']['quiet'] else ''}
· model {E(p['model'])} · prompts {E(p['prompt_sha'])} · code {E(p['code'][:12])}</div></header><main>
{''.join(rows)}
{f'<p><em>{E(t["closing"])}</em></p>' if t.get('closing') else ''}
<h2 style="margin-top:28px">Considered and left out</h2><table class="cands"><tr><th>kind</th><th>what</th><th>score</th>
<th>why</th></tr>{left_out}</table>
<h2 style="margin-top:28px">Coverage and method</h2><div class="ev"><p>{E(issue['coverage'])}</p>
<p>Selection is a provisional heuristic (statistical interest, the local model's entertainment read, novelty against
earlier issues, diversity, a floor). The sensitivity screen and the entertainment read are model judgements, not
human review. Every number, quotation and name in a passing section was checked against its item.</p>
<p>Timings: {E(str(p.get('seconds')))} · LLM usage: {E(str(p.get('usage')))}</p></div>
<h2 style="margin-top:28px">Review log</h2><div class="ev">{''.join(f"<div>{E(x)}</div>" for x in issue.get('log', [])) or 'none yet'}</div>
</main></body></html>"""


def _evidence(c: dict, issue: dict) -> str:
    vals = "".join(f"<tr><td>{E(k)}</td><td>{E(str(v))}</td></tr>" for k, v in c.get("values", {}).items())
    unsafe = set((c.get("screen") or {}).get("unsafe_lines") or [])
    best = set((c.get("read") or {}).get("best_lines") or [])
    lines = "".join(
        f"<div class='line{' x' if l['n'] in unsafe else ' q' if l['n'] in best else ''}'>[{l['n']}] "
        f"<strong>{E(l['author'])}</strong> <span class='meta'>{E(l['at'])} · {l['id']}</span><br>{E(l['text'])}</div>"
        for l in c.get("lines", []))
    screen = c.get("screen") or {}
    read = c.get("read") or {}
    extra = ""
    if screen:
        extra += (f"<tr><td>screen</td><td>{'publishable' if screen.get('publishable') else 'not publishable'}"
                  f"{' (' + ', '.join(screen.get('categories') or []) + ')' if screen.get('categories') else ''}: "
                  f"{E(screen.get('reason', ''))}</td></tr>")
    if read:
        extra += f"<tr><td>editor's read</td><td>{read.get('entertainment')}/3: {E(read.get('hook', ''))}</td></tr>"
    if c.get("score"):
        extra += f"<tr><td>score</td><td>{c['score']:.2f}</td></tr>"
    convs = ", ".join(str(x) for x in c.get("conversations", []))
    return (f"<div class='meta'>{E(c.get('kind', ''))} · {E(c['key'])}{' · conversations ' + convs if convs else ''}</div>"
            f"<table>{vals}{extra}<tr><td>method</td><td>{E(c.get('method', ''))}</td></tr></table>"
            + (f"<details><summary>{len(c.get('lines', []))} lines shown to the models (blue: chosen to quote, "
               f"struck: not to be quoted)</summary>{lines}</details>" if lines else ""))
