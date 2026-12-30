"""One self-contained offline HTML document for review: the draft issues (charts, evidence, screened-out material,
near misses), Lore Evolution, Chronicle, Culture Atlas and the audit probe's cases, with a navigation sidebar and the
review marks of every page. Built from the rendered pages, so it shows exactly what they show; images are already
embedded. Marks are kept per page in the browser under the same keys as the separate pages, and one button saves
them all as a single file that `panoptibot-analysis notes` imports. It contains message text: a private file for
authorized machines only. Nothing here prints text.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

from panoptibot.observer import compare as CP
from panoptibot.observer.render import CSS

BODY = re.compile(r"<body([^>]*)>(.*)</body>", re.S)
STYLE = re.compile(r"<style>(.*?)</style>", re.S)

BUNDLE_JS = """
const pages=[...document.querySelectorAll('section.page')];
function show(){const id=(location.hash||'#'+pages[0].id).slice(1);for(const p of pages)p.hidden=p.id!==id;
for(const a of document.querySelectorAll('nav a'))a.classList.toggle('on',a.getAttribute('href')==='#'+id);scrollTo(0,0)}
function key(p){return 'pb-review-'+(p.dataset.week||p.dataset.page)}
function collect(p){const o=p.dataset.week?{week:p.dataset.week}:{page:p.dataset.page};p.querySelectorAll('fieldset[data-item]')
.forEach(f=>{const r={};f.querySelectorAll('[data-f]').forEach(e=>{const v=e.type=='checkbox'?e.checked:e.type=='radio'?
(e.checked?e.value:undefined):e.value;if(v!==undefined&&v!==''&&v!==false)r[e.dataset.f]=v});if(Object.keys(r).length)
(o[f.dataset.kind]=o[f.dataset.kind]||{})[f.dataset.item]=r});return o}
function n(o){let k=0;for(const x in o)if(typeof o[x]=='object')k+=Object.keys(o[x]).length;return k}
function save(){let t=0;for(const p of pages){if(!p.querySelector('fieldset[data-item]'))continue;const o=collect(p);
localStorage.setItem(key(p),JSON.stringify(o));t+=n(o);const c=document.querySelector('nav [data-count="'+p.id+'"]');
if(c)c.textContent=n(o)?' ('+n(o)+')':''}document.getElementById('total').textContent=t+' marked'}
function restore(){for(const p of pages){const o=JSON.parse(localStorage.getItem(key(p))||'null');if(!o)continue;
p.querySelectorAll('fieldset[data-item]').forEach(f=>{const r=(o[f.dataset.kind]||{})[f.dataset.item]||{};
f.querySelectorAll('[data-f]').forEach(e=>{const v=r[e.dataset.f];if(v===undefined)return;if(e.type=='checkbox')
e.checked=v;else if(e.type=='radio')e.checked=e.value==v;else e.value=v})})}}
function download(){const b=pages.filter(p=>p.querySelector('fieldset[data-item]')).map(collect).filter(o=>n(o));
const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify({bundle:b},null,1)],
{type:'application/json'}));a.download='review-notes-bundle.json';a.click()}
addEventListener('hashchange',show);document.addEventListener('change',save);document.addEventListener('input',save);
restore();save();show();
"""

LAYOUT = """
body{margin:0}.shell{display:grid;grid-template-columns:230px minmax(0,1fr)}
nav{position:sticky;top:0;height:100vh;overflow:auto;border-right:1px solid var(--rule);padding:14px 12px;
font:13px -apple-system,'Segoe UI',Roboto,sans-serif;background:#f4f2ec}nav a{display:block;padding:3px 6px;
color:var(--ink);text-decoration:none;border-radius:4px}nav a.on{background:#e3dfd3}nav h3{font-size:11px;
text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin:14px 0 4px}nav button{margin:8px 0;width:100%}
.savebar{display:none}
"""


def _page(path: Path, pid: str) -> tuple[str, str, str]:
    """(body attributes, inner html with radio names made unique to this page, the page's own extra CSS)."""
    text = path.read_text()
    m = BODY.search(text)
    attrs, inner = m.groups() if m else ("", text.split("</style>")[-1])     # the audit cases page has no <body>
    inner = re.sub(r"<script>.*?</script>", "", inner, flags=re.S)
    inner = re.sub(r'<div class="savebar">.*?</div>', "", inner, count=1, flags=re.S)   # its links lead off the page
    inner = re.sub(r'(<input type="radio" name=)"', rf'\1"{pid}-', inner)
    inner = re.sub(r"(<input type=['\"]radio['\"] name=)'", rf"\1'{pid}-", inner)
    css = "".join(STYLE.findall(text)).replace(CSS, "")
    extra = re.sub(r"(^|})\s*([^{}@]+)\{", lambda m: f"{m.group(1)}#{pid} " + ", #".join(
        [s.strip() for s in m.group(2).split(",")]).replace(", #", f", #{pid} ") + "{", css) if css.strip() else ""
    return attrs, inner, extra


def build(root: Path) -> str:
    """The document, from the pages rendered under `root` (OBSERVER_DIR) and the audit probe beside it."""
    weeks = sorted(p.name for p in root.iterdir() if (p / "review.html").exists() and (p / "issue.json").exists())
    entries = [(f"w-{w}", f"{w}", root / w / "review.html", "Weekly Observer drafts") for w in weeks]
    variants = root / "variants"                       # read-only, for comparison with the drafts
    entries.append(("s-formats", "Formats comparison", root / "formats_compare.html", "Weekly Observer drafts"))
    entries.append(("s-models", "Model comparison", root / "models_compare.html", "Weekly Observer drafts"))
    entries.append(("s-style", "Style comparison", root / "style_compare.html", "Weekly Observer drafts"))
    shown = CP.compared(root)                          # those are on the comparison page instead
    for v in sorted(p for p in variants.iterdir() if p.is_dir() and p.name not in shown) if variants.is_dir() else []:
        entries += [(f"v-{v.name}-{w.name}", f"{v.name}{' (contaminated)' if (v / 'contaminated.json').exists() else ''}"
                     f" {w.name}", w / "review.html", "Variants (read-only)")
                    for w in sorted(v.iterdir()) if (w / "review.html").exists()]
    baselines = root / "baselines"                     # earlier drafts, read-only (the first drafts are in the comparisons)
    for b in sorted(p for p in baselines.iterdir() if p.is_dir() and p.name != CP.ORIGINAL) if baselines.is_dir() else []:
        tag = " (contaminated)" if (b / "contaminated.json").exists() else ""
        entries += [(f"b-{b.name}-{w.name}", f"{b.name}{tag} {w.name}", w / "review.html", "Earlier drafts (read-only)")
                    for w in sorted(b.iterdir()) if (w / "review.html").exists()]
    entries += [(f"r-{n}", label, root / f"{n}.html", "Reports") for n, label in
                (("discoveries", "Discoveries"), ("lore", "Lore Evolution"), ("chronicle", "Chronicle"),
                 ("atlas", "Culture Atlas"))]
    seams = sorted((root.parent / "stage1").glob("seams-*.html")) if (root.parent / "stage1").is_dir() else []
    entries += [("a-audit", "Audit probe cases", root.parent / "audit_probe" / "cases.html", "Audit"),
                ("a-screen", "Screening cases", root / "rank_compare" / "screen_cases.html", "Audit"),
                ("a-rejected", "Conversations left out", root / "rank_compare" / "rejected.html", "Audit")]
    entries += [("a-seams", f"Stage 1 seams ({seams[-1].stem[6:]})", seams[-1], "Audit")] if seams else []
    sections, nav, extra_css, group = [], [], [], None
    for pid, label, path, heading in entries:
        if not path.exists():
            continue
        attrs, inner, extra = _page(path, pid)
        extra_css.append(extra)
        if heading != group:
            nav.append(f"<h3>{html.escape(heading)}</h3>")
            group = heading
        nav.append(f'<a href="#{pid}">{html.escape(label)}<span data-count="{pid}"></span></a>')
        sections.append(f'<section class="page" id="{pid}"{attrs}>{inner}</section>')
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Panoptibot review (private, offline)</title>
<style>{CSS}{LAYOUT}{''.join(extra_css)}</style></head><body><div class="shell"><nav>
<div class="kicker">Panoptibot · private review</div><div class="meta">Contains message text. Keep it on authorized
machines. Every mark is optional; nothing unmarked counts as approval.</div>
<button onclick="download()">save all review notes</button><div class="meta"><span id="total"></span>, kept in
this browser. Then: <code>panoptibot-analysis notes --file review-notes-bundle.json --who NAME</code></div>
{''.join(nav)}</nav><main style="max-width:none;padding:0">{''.join(sections)}</main></div>
<script>{BUNDLE_JS}</script></body></html>"""
