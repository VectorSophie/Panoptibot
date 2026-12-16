"""Assisted reply-link annotation UI (stdlib only). Serves on 127.0.0.1; reach it with an SSH tunnel.

  python annotate.py --sample sample1 --start 200 --count 120 --annotator A --mode blind
  ssh -L 8765:127.0.0.1:8765 <gpu-host>   then open http://127.0.0.1:8765

Modes: blind (no model proposals; use these labels for independent evaluation) and assisted (proposals shown,
bulk confirm allowed; labels are marked assisted and never used as an independent test set).
Labels: private/labels.<annotator>.json, one entry per message: parents, kind (reply|new|ambient), uncertain, mode.
"""
from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from data import PRIVATE_DIR, load_discord

PAGE = r"""<!DOCTYPE html><meta charset=utf-8><title>annotate</title><style>
body{font:14px/1.4 system-ui;margin:0;display:grid;grid-template-columns:1fr 360px;height:100vh}
#list{overflow:auto;padding:8px 12px}#side{border-left:1px solid #ddd;padding:10px;overflow:auto;background:#fafafa;font-size:13px}
.m{padding:3px 6px;border-radius:4px;border-left:4px solid transparent;cursor:pointer}.m.cur{background:#fff4c2}
.m.cand{background:#eef5ff}.m.par{outline:2px solid #3b6ea8}.id{color:#999;font-size:11px}.k{display:inline-block;min-width:16px;
color:#fff;background:#3b6ea8;border-radius:3px;text-align:center;font-size:11px;margin-right:4px}.done{opacity:.55}
.st{font-size:11px;color:#555;margin-left:6px}.ctx{color:#aaa}kbd{border:1px solid #bbb;border-radius:3px;padding:0 3px;font-size:11px}
</style><div id=list></div><div id=side></div><script>
let D,cur=0,labels={},clickMode=false;const $=s=>document.querySelector(s);
const colors=['#3b6ea8','#d9480f','#2b8a3e','#862e9c','#c2255c','#e67700','#0b7285','#5c940d','#495057','#a61e4d'];
async function load(){D=await (await fetch('data')).json();labels=D.labels||{};cur=D.items.findIndex(x=>x.target&&!labels[x.idx]);if(cur<0)cur=D.first;render()}
function targetIdx(){return D.items[cur].idx}
function cands(){const i=targetIdx();let out=[];if(D.mode=='assisted'){(D.props[i]||[]).forEach(p=>out.push(p[0]))}
 for(let k=cur-1;k>=0&&out.length<9;k--){const j=D.items[k].idx;if(!out.includes(j))out.push(j)}return out.slice(0,9)}
function comp(){const par={};const f=x=>{while(par[x]!==undefined&&par[x]!==x)x=par[x];return x};
 D.items.forEach(x=>par[x.idx]=x.idx);for(const [c,l] of Object.entries(labels)){(l.parents||[]).forEach(p=>{if(par[p]!==undefined)par[f(+c)]=f(p)})}
 const col={};let n=0;D.items.forEach(x=>{const r=f(x.idx);if(col[r]===undefined)col[r]=colors[n++%colors.length];x.col=col[r]});}
function render(){comp();const i=targetIdx(),cs=cands(),lab=labels[i];let h='';
 D.items.forEach((x,k)=>{const ci=cs.indexOf(x.idx);const cls=['m',k==cur?'cur':'',ci>=0?'cand':'',lab&&lab.parents&&lab.parents.includes(x.idx)?'par':'',labels[x.idx]?'done':'',x.target?'':'ctx'].join(' ');
  const l=labels[x.idx];const st=l?(l.kind=='reply'?'→ '+l.parents.join(','):l.kind)+(l.uncertain?' ?':''):'';
  h+=`<div class="${cls}" style="border-left-color:${labels[x.idx]?x.col:'transparent'}" onclick="clickMsg(${k})">${ci>=0?`<span class=k>${ci+1}</span>`:''}<span class=id>#${x.idx} ${x.time}</span> <b>${esc(x.name)}</b> ${esc(x.text)}${x.reply!==null?` <span class=st>[replies to #${x.reply}]</span>`:''}<span class=st>${st}</span></div>`});
 $('#list').innerHTML=h;const el=document.querySelectorAll('.m')[cur];el&&el.scrollIntoView({block:'center'});
 const done=D.items.filter(x=>x.target&&labels[x.idx]).length,tot=D.items.filter(x=>x.target).length;
 let p='';if(D.mode=='assisted'){p='<h4>proposals</h4>'+(D.props[i]||[]).map((q,k)=>`<div><span class=k>${k+1}</span>#${q[0]} p=${q[1].toFixed(2)} ${q[0]==i?'(new conversation)':''}</div>`).join('')+(D.llm[i]!==undefined?`<div>LLM: ${D.llm[i]}</div>`:'')}
 $('#side').innerHTML=`<b>${D.annotator}</b> · ${D.mode} · ${done}/${tot} labelled<br><span class=id>${D.saved||''}</span>
 <h4>message #${i}</h4>${lab?JSON.stringify(lab):'unlabelled'}${p}
 <h4>keys</h4><kbd>1</kbd>-<kbd>9</kbd> parent (numbered candidates) · <kbd>shift</kbd>+digit add a second parent<br>
 <kbd>c</kbd> then click: any earlier message as parent · <kbd>n</kbd> starts a new conversation · <kbd>a</kbd> ambient<br>
 <kbd>u</kbd> uncertain · <kbd>x</kbd> clear · <kbd>j</kbd>/<kbd>k</kbd> next/previous${D.mode=='assisted'?' · <kbd>enter</kbd> accept top proposal · <kbd>b</kbd> bulk-accept following proposals with p≥0.9':''}<br>
 <p>Colours show the conversations your labels imply: to split, relabel a message as new (<kbd>n</kbd>); to merge, link it into the other conversation.</p>`}
function esc(s){return (s||'[attachment]').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}
function set(l){const i=targetIdx();const old=labels[i]||{};labels[i]=Object.assign({uncertain:old.uncertain||false},l,{mode:D.mode,at:Date.now()});save()}
let tmr;function save(){clearTimeout(tmr);tmr=setTimeout(async()=>{const r=await fetch('save',{method:'POST',body:JSON.stringify(labels)});D.saved='saved '+new Date().toLocaleTimeString();render()},300)}
function next(){for(let k=cur+1;k<D.items.length;k++)if(D.items[k].target){cur=k;break}render()}
function prev(){for(let k=cur-1;k>=0;k--)if(D.items[k].target){cur=k;break}render()}
function clickMsg(k){if(clickMode&&k<cur){set({kind:'reply',parents:[D.items[k].idx]});clickMode=false;next()}else if(D.items[k].target){cur=k;render()}}
document.onkeydown=e=>{const i=targetIdx(),cs=cands();
 if(/^Digit[1-9]$/.test(e.code)){const j=cs[+e.code.slice(5)-1];if(j===undefined)return;
  if(j==i){set({kind:'new',parents:[]});next();return}
  if(e.shiftKey){const l=labels[i]||{parents:[]};set({kind:'reply',parents:[...new Set([...(l.parents||[]),j])]});render()}else{set({kind:'reply',parents:[j]});next()}return}
 const k=e.key;if(k=='j'||k=='ArrowDown')next();else if(k=='k'||k=='ArrowUp')prev();
 else if(k=='n'){set({kind:'new',parents:[]});next()}else if(k=='a'){set({kind:'ambient',parents:[]});next()}
 else if(k=='u'){const l=labels[i];if(l){l.uncertain=!l.uncertain;save();render()}}else if(k=='x'){delete labels[i];save();render()}
 else if(k=='c'){clickMode=true}
 else if(k=='Enter'&&D.mode=='assisted'){const q=(D.props[i]||[])[0];if(q){q[0]==i?set({kind:'new',parents:[]}):set({kind:'reply',parents:[q[0]]},);next()}}
 else if(k=='b'&&D.mode=='assisted'){for(let m=cur;m<D.items.length;m++){const x=D.items[m];if(!x.target||labels[x.idx])continue;const q=(D.props[x.idx]||[])[0];
  if(!q||q[1]<0.9)break;labels[x.idx]={kind:q[0]==x.idx?'new':'reply',parents:q[0]==x.idx?[]:[q[0]],uncertain:false,mode:'assisted-bulk',at:Date.now()};cur=m}save();next()}};
load();</script>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", required=True)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--count", type=int, default=120)
    ap.add_argument("--context", type=int, default=30)
    ap.add_argument("--annotator", required=True)
    ap.add_argument("--mode", choices=["blind", "assisted"], default="blind")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    f = load_discord(a.sample)
    msgs = f["messages"]
    lo, hi = max(0, a.start - a.context), min(len(msgs), a.start + a.count)
    from datetime import datetime, timezone
    items = [{"idx": m["idx"], "name": m["name"], "text": m["text"] or ("[attachment]" if m.get("media") else ""),
              "time": datetime.fromtimestamp(m["t"], timezone.utc).strftime("%H:%M"), "reply": m.get("reply_to"),
              "target": a.start <= m["idx"] < hi} for m in msgs[lo:hi]]
    props, llm = {}, {}
    if a.mode == "assisted":
        sp = PRIVATE_DIR / f"{a.sample}.scores.json"
        if sp.exists():
            props = {int(c): sorted(v, key=lambda x: -x[1])[:5] for c, v in json.loads(sp.read_text()).items()}
        for lp in sorted(PRIVATE_DIR.glob("llm.*.discord.*.json"), key=lambda p: ".think" not in p.name):
            dec = json.loads(lp.read_text())["decisions"].get(a.sample, {})
            llm = {int(i): ("new conversation" if d["new"] else f"joins dialogue starting #{d['dialogue']}") for i, d in dec.items()}
            break
    path = PRIVATE_DIR / f"labels.{a.annotator}.json"
    store = json.loads(path.read_text()) if path.exists() else {}
    key = a.sample

    class H(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, body, ctype):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            if self.path == "/data":
                self._send(json.dumps({"items": items, "props": props, "llm": llm, "mode": a.mode, "annotator": a.annotator,
                                       "labels": store.get(key, {}), "first": next(k for k, x in enumerate(items) if x["target"])}),
                           "application/json")
            else:
                self._send(PAGE, "text/html; charset=utf-8")

        def do_POST(self):
            n = int(self.headers["Content-Length"])
            store[key] = json.loads(self.rfile.read(n))
            store.setdefault("_meta", {})[key] = {"start": a.start, "count": a.count, "saved": time.time()}
            path.write_text(json.dumps(store))
            path.chmod(0o600)
            self._send("{}", "application/json")

    print(f"annotating {a.sample} #{a.start}..#{hi - 1} ({a.mode}) on http://127.0.0.1:{a.port}")
    ThreadingHTTPServer(("127.0.0.1", a.port), H).serve_forever()


if __name__ == "__main__":
    main()
