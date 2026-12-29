"""Weekly Observer candidate selection without absolute scores (experiment; prints numbers only).

The discovery step's 0 to 3 ratings put 198 of 210 conversations at 2, and approach D's rule (keep what wins at
least half its comparisons) keeps about half of any pool, so neither lets the length of an issue follow the
material. This compares selection rules on the same frozen weeks (the discovery store's candidates, W48 to W52):

  absolute   discovery says worth including, strength 2 or more (approach B's pool)
  listwise   the model sees the whole week's pool at once (shuffled) and picks what the members would enjoy seeing
             again, with picking nothing allowed; three shuffles, kept when picked in at least two
  bt         Bradley-Terry strengths from pairwise comparisons (both orders): every item against the fixed control
             items and four random others; kept when its estimated chance of beating the average control is at
             least TAU (0.7, 0.8 and 0.9 reported). The controls are the same every week, so the threshold is the
             same every week and the number kept is free to vary
  bt-cal     one bar for every week on a common scale: log-strengths are measured from the synthetic controls
             (identical every week), and the bar is the value that best separates the listwise picks from the
             conversations the discovery step called not worth including (balanced accuracy), fitted with the week
             itself left out. Both sides of that fit are model judgements; admins' marks replace them when they exist
  bt+        bt at 0.8, then redundancy (two kept items whose lines embed within COSINE of each other: the lower
             one goes) and novelty (an item that repeats an earlier week's kept fact, or embeds within COSINE of an
             earlier week's kept item, goes)

Every candidate is shown the same way: a conversation as its members' lines (the discovery's chosen exchange, or
its first five lines that passed the screen), a fact as its caption. No generated sentence sells an item.

Controls: four synthetic mundane exchanges and two synthetic dull statistics (SYNTHETIC below, labelled as such,
identical every week), and per week the screened conversations the discovery step called not worth including
with the least reaction and laughter (heuristic; judged by the same model family, so weaker evidence). Two checks
of rejection: how many controls each rule keeps, and the listwise rule on a pool of only ordinary items.

The only human judgements available are the admins' two W51 examples, described in their review. The descriptions
are private (rank_compare/examples.json beside the results, never in the repository); a local model finds which W51
conversations match them, and whether each rule keeps them is reported, which is anecdotal.

A second run (--anchor) uses the admins' first W51 example, the one item a person called good, as a fixed reference:
every candidate any rule kept, every control, is compared with it in both orders, and counts as above the bar when
it wins both (strict) or at least one (lenient). The reference is the same in every week.

Writes OBSERVER_DIR/rank_compare/<week>.json (resumable), summary.json and anchor.json. Env as run.py.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import math
import os
import random
import statistics
import sys
from collections import Counter
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).parent))
import run as WR                                     # noqa: E402

from panoptibot.analysis import recall as R          # noqa: E402
from panoptibot.analysis.llm import LLM              # noqa: E402
from panoptibot.observer import cards as CD          # noqa: E402
from panoptibot.observer import editor as ED         # noqa: E402
from panoptibot.observer import issue as OI          # noqa: E402

SEED = 20261230
REPEATS = 3
OPPONENTS = 4
TAUS = (0.7, 0.8, 0.9)
COSINE = 0.85
CONTROLS_REAL = 2

# Synthetic controls (not server content): ordinary on purpose.
SYNTHETIC = [
    ("synthetic", "Kit: anyone on tonight?\nMoss: maybe after 9\nKit: ok"),
    ("synthetic", "Juniper: brb dinner\nAsh: kk"),
    ("synthetic", "Moss: what time is it there\nKit: 3pm\nMoss: ah ok"),
    ("synthetic", "Ash: did the update finish downloading\nJuniper: yeah it's done\nAsh: nice"),
    ("synthetic", "Most messages this week were sent on weekdays."),
    ("synthetic", "The most used word this week was \u201cthe\u201d."),
]

LIST = """Below are numbered items from one week of a private Discord server of friends: short exchanges between
members, shown as they wrote them, and a few statistics. A short weekly recap will show some of them as they are,
with almost no commentary.

Pick the items the members would genuinely enjoy seeing again: something funny, surprising, telling about the
group, or worth remembering. Leave out ordinary chat, logistics, routine statistics, and anything that only makes
sense with a lot of explanation. Most weeks only a few items qualify and some weeks none do; picking nothing is a
correct answer when nothing stands out. Do not pick an item to fill space.

Items:
{items}"""
LIST_SCHEMA = {"type": "object", "properties": {"picks": {"type": "array", "items": {"type": "integer"}}},
               "required": ["picks"]}
MATCH = """Here is a short exchange from a group chat.

{text}

Does it contain this: {description}? Answer yes only if it clearly does."""
MATCH_SCHEMA = {"type": "object", "properties": {"yes": {"type": "boolean"}}, "required": ["yes"]}
EXAMPLES = "examples.json"     # {name: description}, private, in OBSERVER_DIR/rank_compare


def items_of(issue: dict, lab: dict[str, str]) -> list[dict]:
    out = []
    for c in issue["candidates"]:
        if c["kind"] != "incident" or not c.get("discovery") or not (c.get("screen") or {}).get("publishable"):
            continue
        d, safe = c["discovery"], ED.safe_lines(c)
        shown = WR.shown(c, d["exchange"], lab) if d.get("usable") and d.get("exchange") else []
        lines = [(l["label"], l["text"]) for l in shown] or [(lab.get(l["author"], l["author"]), l["text"])
                                                              for l in safe[:5]]
        if len(lines) < 2:
            continue
        v = c["values"]
        out.append({"key": c["key"], "type": "conversation", "text": "\n".join(f"{a}: {t}" for a, t in lines),
                    "absolute": bool(d.get("worth_including") and d.get("usable") and d.get("strength", 0) >= 2),
                    "worth": bool(d.get("worth_including")),
                    "dull": (v.get("reactions", 0), v.get("laugh_rate", 0), v.get("people", 0))})
    for c, k in WR.facts_pool(issue, lab):
        if c["kind"] == "clock":
            continue
        out.append({"key": c["key"], "type": "fact", "text": CD.card_md(k).replace("**", ""), "absolute": False,
                    "worth": None, "dull": None})
    dull = sorted((x for x in out if x["type"] == "conversation" and not x["worth"]), key=lambda x: x["dull"])
    for x in dull[:CONTROLS_REAL]:
        x["type"] = "control_real"
    for k, (_, text) in enumerate(SYNTHETIC):
        out.append({"key": f"synthetic:{k}", "type": "control_synthetic", "text": text, "absolute": False,
                    "worth": None, "dull": None})
    return out


async def listwise(llm, items: list[dict], rng: random.Random) -> list[set[str]]:
    runs = []
    for _ in range(REPEATS):
        order = items[:]
        rng.shuffle(order)
        text = "\n\n".join(f"[{n}] " + x["text"].replace("\n", "\n    ") for n, x in enumerate(order, 1))
        out = await llm.json(LIST.format(items=text), LIST_SCHEMA, think=True, max_tokens=8000, temperature=0.0)
        picks = out.get("picks", []) if isinstance(out, dict) else None
        runs.append({order[n - 1]["key"] for n in picks if isinstance(n, int) and 1 <= n <= len(order)}
                    if picks is not None else None)
    return runs


def bradley_terry(n: int, wins: dict[tuple[int, int], int], iters: int = 500) -> list[float]:
    """Strengths by Hunter's MM algorithm, with one virtual win and loss against an average item (keeps an item
    that won or lost everything finite)."""
    p = [1.0] * n
    total = [sum(w for (i, _), w in wins.items() if i == k) + 1 for k in range(n)]
    games: dict[tuple[int, int], int] = {}
    for (i, j), w in wins.items():
        games[(min(i, j), max(i, j))] = games.get((min(i, j), max(i, j)), 0) + w
    for _ in range(iters):
        new = []
        for k in range(n):
            den = 2 / (p[k] + 1)
            for (i, j), g in games.items():
                if k in (i, j):
                    other = j if k == i else i
                    den += g / (p[k] + p[other])
            new.append(total[k] / den)
        g = math.exp(statistics.fmean(math.log(x) for x in new))
        p = [x / g for x in new]
    return p


async def pairwise(llm, items: list[dict], rng: random.Random) -> dict:
    n = len(items)
    controls = [k for k, x in enumerate(items) if x["type"] == "control_synthetic"]
    pairs = set()
    for k in range(n):
        if k in controls:
            continue
        others = [j for j in range(n) if j != k and j not in controls]
        for j in controls + rng.sample(others, min(OPPONENTS, len(others))):
            pairs.add((k, j))
            pairs.add((j, k))
    wins: dict[tuple[int, int], int] = {}
    agree = {"pairs": 0, "consistent": 0}
    picks: dict[tuple[int, int], int] = {}

    async def one(i: int, j: int) -> None:
        out = await llm.json(WR.PAIR.format(a=items[i]["text"], b=items[j]["text"]), WR.PAIR_SCHEMA, think=False,
                             max_tokens=20)
        if isinstance(out, dict) and out.get("pick") in ("A", "B"):
            w, l = (i, j) if out["pick"] == "A" else (j, i)
            wins[(w, l)] = wins.get((w, l), 0) + 1
            picks[(i, j)] = w
    await asyncio.gather(*(one(i, j) for i, j in pairs))
    for (i, j), w in picks.items():
        if i < j and (j, i) in picks:
            agree["pairs"] += 1
            agree["consistent"] += picks[(j, i)] == w
    p = bradley_terry(n, wins)
    vs_control = [statistics.fmean(p[k] / (p[k] + p[c]) for c in controls) for k in range(n)]
    played = {k: sum(w for (i, j), w in wins.items() if k in (i, j)) for k in range(n)}
    won = {k: sum(w for (i, _), w in wins.items() if i == k) for k in range(n)}
    return {"strength": p, "vs_control": vs_control, "win_rate": [won[k] / max(1, played[k]) for k in range(n)],
            "calls": len(pairs), "answered": len(picks), "order_agreement": agree}


async def embed(texts: list[str]) -> list[list[float]]:
    url, token = os.environ.get("EMBED_LOCAL_URL", "http://127.0.0.1:8460"), os.environ.get("EMBED_TOKEN", "")
    return [await R.embed_query(url, token, t) for t in texts]


def cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b)) / math.sqrt(sum(x * x for x in a) * sum(y * y for y in b))


async def week(llm, root: Path, label: str, lab: dict[str, str], earlier: list[dict]) -> dict:
    out_dir = root / "rank_compare"
    out_dir.mkdir(mode=0o700, exist_ok=True)
    path = out_dir / f"{label}.json"
    if path.exists():
        return json.loads(path.read_text())
    rng = random.Random(f"{SEED}:{label}")
    issue = OI.load_issue(root / "variants" / WR.DISCOVERY, label)
    items = items_of(issue, lab)
    keys = [x["key"] for x in items]
    runs = await listwise(llm, items, rng)
    ordinary = [x for x in items if x["type"] in ("control_synthetic", "control_real")
                or (x["type"] == "conversation" and not x["worth"])]
    only_ordinary = (await listwise(llm, ordinary, rng))[:1]
    bt = await pairwise(llm, items, rng)
    result = {"week": label, "items": [{k: v for k, v in x.items() if k != "text"} for x in items],
              "listwise_runs": [sorted(r) if r is not None else None for r in runs],
              "only_ordinary": {"pool": len(ordinary), "picked": sorted(only_ordinary[0] or [])},
              "bt": {k: v for k, v in bt.items()}, "matches": {}}
    if label == "2026-W51":
        for name, desc in json.loads((out_dir / EXAMPLES).read_text()).items():
            hits = await asyncio.gather(*(llm.json(MATCH.format(text=x["text"], description=desc), MATCH_SCHEMA,
                                                   think=False, max_tokens=20) for x in items
                                          if x["type"] == "conversation" or x["type"] == "control_real"))
            convs = [x for x in items if x["type"] in ("conversation", "control_real")]
            result["matches"][name] = [x["key"] for x, h in zip(convs, hits) if isinstance(h, dict) and h.get("yes")]
    # bt+ : redundancy within the week, novelty against earlier weeks' kept items
    kept = [k for k in sorted(range(len(items)), key=lambda k: -bt["strength"][k])
            if bt["vs_control"][k] >= 0.8 and not items[k]["type"].startswith("control")]
    vecs = await embed([items[k]["text"] for k in kept]) if kept else []
    earlier_keys = {k for e in earlier for k in e.get("bt_plus", [])}
    earlier_vecs = [v for e in earlier for v in e.get("_vecs", [])]
    final, final_vecs, dropped = [], [], {"redundant": 0, "not_novel": 0}
    for k, v in zip(kept, vecs):
        if any(cos(v, u) >= COSINE for u in final_vecs):
            dropped["redundant"] += 1
            continue
        if keys[k] in earlier_keys or any(cos(v, u) >= COSINE for u in earlier_vecs):
            dropped["not_novel"] += 1
            continue
        final.append(keys[k])
        final_vecs.append(v)
    result["bt_plus"], result["bt_plus_dropped"] = final, dropped
    OI._write(path, json.dumps(result | {"_vecs": final_vecs}))
    return result | {"_vecs": final_vecs}


def scaled(w: dict) -> list[float]:
    """Log-strengths relative to the mean of the week's synthetic controls."""
    logs = [math.log(p) for p in w["bt"]["strength"]]
    ctrl = [l for l, x in zip(logs, w["items"]) if x["type"] == "control_synthetic"]
    return [l - statistics.fmean(ctrl) for l in logs]


def listwise_keep(w: dict) -> set[str]:
    runs = [set(r) for r in w["listwise_runs"] if r is not None]
    return {x["key"] for x in w["items"] if sum(x["key"] in r for r in runs) >= 2}


def bar(weeks: list[dict]) -> float | None:
    pos, neg = [], []
    for w in weeks:
        keep = listwise_keep(w)
        for x, v in zip(w["items"], scaled(w)):
            if x["key"] in keep and not x["type"].startswith("control"):
                pos.append(v)
            elif x["type"] in ("conversation", "control_real") and x["worth"] is False:
                neg.append(v)
    if not pos or not neg:
        return None
    best = max(sorted(set(pos + neg)), key=lambda t: (sum(v >= t for v in pos) / len(pos)
                                                     + sum(v < t for v in neg) / len(neg)))
    return best


def summarise(weeks: list[dict]) -> dict:
    out = {}
    for w in weeks:
        items = w["items"]
        keys = [x["key"] for x in items]
        typ = {x["key"]: x["type"] for x in items}
        runs = [set(r) for r in w["listwise_runs"] if r is not None]
        listwise = {k for k in keys if sum(k in r for r in runs) >= 2}
        rules = {"absolute": {x["key"] for x in items if x["absolute"]}, "listwise": listwise}
        for tau in TAUS:
            rules[f"bt@{tau}"] = {k for k, p in zip(keys, w["bt"]["vs_control"]) if p >= tau}
        rules["winrate>=0.5 (D's rule)"] = {k for k, r in zip(keys, w["bt"]["win_rate"]) if r >= 0.5}
        rules["bt+"] = set(w["bt_plus"])
        b = bar([x for x in weeks if x["week"] != w["week"]]) if len(weeks) > 1 else None
        rules["bt-cal"] = {k for k, v in zip(keys, scaled(w)) if b is not None and v >= b}
        jac = [len(a & b) / max(1, len(a | b)) for a, b in itertools.combinations(runs, 2)]
        row = {"pool": {t: sum(1 for x in items if x["type"] == t) for t in
                        ("conversation", "fact", "control_real", "control_synthetic")},
               "listwise_failed_runs": sum(r is None for r in w["listwise_runs"]),
               "listwise_stability_jaccard": round(statistics.fmean(jac), 2) if jac else None,
               "only_ordinary": {"pool": w["only_ordinary"]["pool"], "picked": len(w["only_ordinary"]["picked"]),
                                 "picked_types": dict(Counter(typ[k] if typ[k] != "conversation" else "not_worth"
                                                              for k in w["only_ordinary"]["picked"]))},
               "bar_left_out": round(b, 2) if b is not None else None,
               "pairwise_calls": w["bt"]["calls"], "pairwise_answered": w["bt"]["answered"],
               "order_agreement": round(w["bt"]["order_agreement"]["consistent"]
                                        / max(1, w["bt"]["order_agreement"]["pairs"]), 2),
               "bt_plus_dropped": w["bt_plus_dropped"], "rules": {}}
        for name, sel in rules.items():
            row["rules"][name] = {"kept": len(sel - {k for k in sel if typ[k].startswith("control")}),
                                  "facts": sum(typ[k] == "fact" for k in sel),
                                  "controls_kept": {t: sum(typ[k] == t for k in sel)
                                                    for t in ("control_synthetic", "control_real")}}
        if w["matches"]:
            row["admin_examples"] = {name: {"matched": len(ks), "kept_by": {r: sum(k in sel for k in ks)
                                                                           for r, sel in rules.items()}}
                                     for name, ks in w["matches"].items()}
        out[w["week"]] = row
    return out


async def main() -> None:
    root = Path(os.environ["OBSERVER_DIR"]).expanduser()
    model = os.environ.get("LLM_MODEL", "Qwen4-35B-A3B")
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn, \
            LLM(os.environ["LLM_ENDPOINT"], model, concurrency=8) as llm:
        await OI.refresh_all(conn, root)            # privacy first
        names = sorted(n for (n,) in await (await conn.execute("SELECT display_name FROM v_members")).fetchall())
        lab = CD.labels(names)
        clash = {x.split(":")[0] for _, t in SYNTHETIC for x in t.split("\n")} & set(lab.values())
        if clash:
            sys.exit(f"{len(clash)} synthetic control names are also member labels; rename them")
        done = []
        for label in WR.weeks(root / "variants" / WR.DISCOVERY):
            done.append(await week(llm, root, label, lab, done))
            print(label, "done", file=sys.stderr)
        summary = summarise(done)
        OI._write(root / "rank_compare" / "summary.json",
                  json.dumps({"summary": summary, "model": model, "seed": SEED, "llm": llm.usage.as_dict()}, indent=1))
        print(json.dumps(summary))
        print("llm", llm.usage.as_dict())


async def anchor() -> None:
    root = Path(os.environ["OBSERVER_DIR"]).expanduser()
    d = root / "rank_compare"
    weeks = [json.loads(p.read_text()) for p in sorted(d.glob("2026-W*.json"))]
    w51 = next(w for w in weeks if w["week"] == "2026-W51")
    ref_key = w51["matches"]["first"][0]
    async with await psycopg.AsyncConnection.connect(os.environ["ANALYSIS_DATABASE_URL"]) as conn, \
            LLM(os.environ["LLM_ENDPOINT"], os.environ.get("LLM_MODEL", "Qwen4-35B-A3B"), concurrency=8) as llm:
        await OI.refresh_all(conn, root)
        names = sorted(n for (n,) in await (await conn.execute("SELECT display_name FROM v_members")).fetchall())
        lab = CD.labels(names)
        ref = next(x for x in items_of(OI.load_issue(root / "variants" / WR.DISCOVERY, "2026-W51"), lab)
                   if x["key"] == ref_key)
        out = {}
        for w in weeks:
            items = {x["key"]: x for x in items_of(OI.load_issue(root / "variants" / WR.DISCOVERY, w["week"]), lab)}
            keys = [x["key"] for x in w["items"]]
            pool = ({x["key"] for x in w["items"] if x["absolute"] or x["type"].startswith("control")}
                    | listwise_keep(w) | {k for k, p in zip(keys, w["bt"]["vs_control"]) if p >= 0.9}) - {ref_key}

            async def vs(k: str) -> int:
                a = await llm.json(WR.PAIR.format(a=items[k]["text"], b=ref["text"]), WR.PAIR_SCHEMA, think=False,
                                   max_tokens=20)
                b = await llm.json(WR.PAIR.format(a=ref["text"], b=items[k]["text"]), WR.PAIR_SCHEMA, think=False,
                                   max_tokens=20)
                return (isinstance(a, dict) and a.get("pick") == "A") + (isinstance(b, dict) and b.get("pick") == "B")
            pool = sorted(pool)
            wins = dict(zip(pool, await asyncio.gather(*(vs(k) for k in pool))))
            typ = {x["key"]: x["type"] for x in w["items"]}
            lw = listwise_keep(w)
            row = {"compared": len(pool)}
            for name, need in (("strict", 2), ("lenient", 1)):
                above = {k for k, n in wins.items() if n >= need}
                row[name] = {"kept": sum(not typ[k].startswith("control") for k in above),
                             "facts": sum(typ[k] == "fact" for k in above),
                             "controls": {t: sum(typ[k] == t for k in above) for t in ("control_synthetic", "control_real")},
                             "of_listwise": len(above & lw), "of_absolute": sum(1 for k in above if items[k]["absolute"])}
            out[w["week"]] = row
            OI._write(d / f"anchor-{w['week']}.json", json.dumps({"reference": ref_key, "wins": wins}))
        OI._write(d / "anchor.json", json.dumps({"summary": out, "llm": llm.usage.as_dict()}, indent=1))
        print(json.dumps(out))


def summary_only() -> None:
    d = Path(os.environ["OBSERVER_DIR"]).expanduser() / "rank_compare"
    weeks = [json.loads(p.read_text()) for p in sorted(d.glob("2026-W*.json"))]
    print(json.dumps({"summary": summarise(weeks), "bar_all_weeks": bar(weeks)}))


if __name__ == "__main__":
    if "--summary" in sys.argv:
        summary_only()
    else:
        asyncio.run(anchor() if "--anchor" in sys.argv else main())
