"""Analytical discoveries over the whole archive: things ordinary Discord analytics would not show.

Each family is an explicit, inspectable computation over the filtered history (v_messages and v_reactions through
facts.History), not a prompt. A finding carries its evidence (message ids), the numbers a caption may state, the
comparison it was measured against, a strength for ranking within its family, and the method. Families describe
observable behaviour only: what was said, when, in reply to what, by whom. No diagnosis, no character judgements,
no inferred relationships, and never a member's activity dropping.

Families (see experiments/discoveries/README.md for what each measures, its confounders and its results):
  callback        a reply to, or a link to, a message weeks or months old
  resurfaced      a rare phrase back after a long silence, with whether the people who were there brought it back
  habit           a member's expression that goes with one kind of situation (replying to a question, a link,
                  an image, laughter) far more than in their other replies, and more than for anyone else
  ritual          an expression tied to a weekday or the same days of the year, used by several people
  record          a new all-time record: an echo chain (the same message by several people in a row), a jinx
                  (two people sending the same words within seconds), a two-person rally
  attempt         repeated calls to do something together, and how many people answered each
  repost          the same link posted again a month or more later
  reaction        an emoji one member gives one person far more than their reactions overall would suggest
  drift           an expression whose company changed: the words around it early against recently
  prediction      a claim of having called it, linked to the same person's earlier forecast with shared rare words
  spread          an expression adopted by people who had seen it, at a higher rate than by those who had not
  shift           a member's month against their own earlier months: typical hour, home channel, people replied to
Nothing here prints or logs text.
"""
from __future__ import annotations

import math
import random
import re
import statistics
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

from panoptibot.observer import facts as F
from panoptibot.observer import lore as L

CALLBACK_DAYS = 30
LINK_DAYS = 7
JUMP = re.compile(r"discord(?:app)?\.com/channels/\d+/\d+/(\d+)")
URL = re.compile(r"https?://[^\s<>()\"']+")
WORD = re.compile(r"[^\W\d_][\w']*", re.U)
QUESTION = re.compile(r"\?\s*$")
SHOUT = re.compile(r"[A-Z]")
UNCOMMON_ZIPF = 3.0                    # a word this rare in general use can make a phrase distinctive
RESURFACE_DAYS = 90
RESURFACE_MAX_USES = 12
HABIT_MIN, HABIT_LIFT, HABIT_Z, HABIT_WEEKS = 6, 2.5, 4.0, 3
RITUAL_MIN, RITUAL_WEEKS, RITUAL_SHARE, RITUAL_LIFT = 12, 6, 0.5, 2.5
JINX_SECONDS = 10
CHAIN_MIN = 4
RALLY_GAP = timedelta(minutes=2)
ATTEMPT = re.compile(r"\b(?:any(?:one|body) (?:wanna|want to|down|up for|free)|who(?:'s| is) (?:down|up|in|free)|"
                     r"let'?s (?:play|watch|do|hop|get)|wanna (?:play|watch|hop|join)|(?:movie|game) night|lfg|"
                     r"(?:hop|get) on (?:vc|voice|call)|join (?:vc|voice|call))\b", re.I)
ATTEMPT_WINDOW = timedelta(minutes=20)
REPOST_DAYS = 30
REACTION_MIN, REACTION_LIFT = 8, 3.0
DRIFT_MIN, DRIFT_PERMUTATIONS = 30, 40
CALLED = re.compile(r"\b(?:called it|told (?:you|ya|u)(?: so)?|i said (?:this|that)|as i predicted|knew it)\b", re.I)
FORECAST = re.compile(r"\b(?:will|gonna|going to|bet|predict|calling it|mark my words|watch)\b", re.I)
STOP = frozenset("""a an the and or but if then so to of in on at for with by from as is are was were be been being
it its it's this that these those i you he she we they me him her us them my your his our their im i'm you're
dont don't do does did not no yes yeah ok okay just like lol lmao what who why how when where there here
have has had can could would should will gonna going get got one all some any more most very really""".split())


@dataclass
class Finding:
    family: str
    key: str                          # stable identity, for novelty across issues
    at: datetime                      # when it became observable: the latest evidence message
    people: list[int]
    messages: list[int]               # evidence, earliest first; quotable only after screening
    values: dict                      # what a caption may state
    comparison: dict                  # the baseline it was measured against
    strength: float                   # for ranking within the family
    method: str
    caveats: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["at"] = self.at.isoformat()
        return d


def words(text: str) -> list[str]:
    return [w.lower().strip("'") for w in WORD.findall(L.NOISE.sub(" ", L.CUSTOM_EMOJI.sub(" ", text))) if len(w) >= 2]


class Zipf:
    """General-language frequency of a word, cached (wordfreq, the server's Latin-script languages)."""
    def __init__(self) -> None:
        self.cache: dict[str, float] = {}

    def __call__(self, w: str) -> float:
        z = self.cache.get(w)
        if z is None:
            if L.NON_LATIN.search(w):
                z = L.NEUTRAL_ZIPF
            else:
                from wordfreq import zipf_frequency
                z = max(zipf_frequency(w, lang) for lang in L.langs())
            self.cache[w] = z
        return z


def hypergeom_sf(k: int, n_total: int, k_total: int, n_draw: int) -> float:
    """P(X >= k) for X ~ Hypergeometric(population n_total, k_total successes, n_draw draws): one-sided Fisher."""
    def logc(n, r):
        return math.lgamma(n + 1) - math.lgamma(r + 1) - math.lgamma(n - r + 1)
    top = min(k_total, n_draw)
    if k > top:
        return 0.0
    logs = [logc(k_total, j) + logc(n_total - k_total, n_draw - j) - logc(n_total, n_draw) for j in range(k, top + 1)]
    m = max(logs)
    return min(1.0, math.exp(m) * sum(math.exp(x - m) for x in logs))


def binom_surprise(k: int, n: int, p: float) -> float:
    """-log10 P(X >= k) for X ~ Binomial(n, p)."""
    if k <= n * p:
        return 0.0
    logs = [math.lgamma(n + 1) - math.lgamma(j + 1) - math.lgamma(n - j + 1) + j * math.log(p) + (n - j) * math.log1p(-p)
            for j in range(k, n + 1)]
    m = max(logs)
    return -(m + math.log(sum(math.exp(x - m) for x in logs))) / math.log(10)


def responding_to(h: F.History) -> dict[int, F.Msg]:
    """Message id -> the message it answers: its reply target, or else the previous message in the channel when
    that was someone else's and under three minutes earlier."""
    out, last = {}, {}
    for m in h.msgs:
        t = h.by_id.get(m.reply_to) if m.reply_to else None
        if t is None:
            p = last.get(m.channel)
            if p is not None and p.author != m.author and m.at - p.at < timedelta(minutes=3):
                t = p
        if t is not None and t.author != m.author:
            out[m.id] = t
        last[m.channel] = m
    return out


# ---------------------------------------------------------------- callbacks and resurfacing

def callbacks(h: F.History) -> list[Finding]:
    out = []
    for m in h.msgs:
        t = h.by_id.get(m.reply_to) if m.reply_to else None
        how = "reply"
        if t is None or (m.at - t.at).days < CALLBACK_DAYS:
            t, how = None, ""
            for ref in JUMP.findall(m.text):
                x = h.by_id.get(int(ref))
                if x is not None and x.id != m.id and (m.at - x.at).days >= LINK_DAYS:
                    t, how = x, "link"
                    break
        if t is None:
            continue
        days = (m.at - t.at).days
        out.append(Finding(
            "callback", f"callback:{m.id}", m.at, list(dict.fromkeys([t.author, m.author])), [t.id, m.id],
            {"days": days, "how": how, "same_person": t.author == m.author, "person": h.names.get(m.author, "someone"),
             "original_person": h.names.get(t.author, "someone"),
             "same_channel": t.channel == m.channel, "channel": h.channel_name(m.channel)},
            {"threshold_days": CALLBACK_DAYS if how == "reply" else LINK_DAYS},
            min(1.0, math.log1p(days) / math.log1p(365)),
            "An explicit reply to (or a message link to) a message at least "
            f"{CALLBACK_DAYS if how == 'reply' else LINK_DAYS} days older; the reply or link itself is the evidence."))
    return out


def resurfaced(h: F.History, z: Zipf) -> list[Finding]:
    """Rare phrases (two to four words with one uncommon word) back after RESURFACE_DAYS without a use. Genuine
    recurrence against topical similarity: the phrase itself must have been absent, and the uncommon word alone
    rare during the gap too (a word discussed throughout means a topic that never went away); whether the reuser
    or anyone present at the first use brought it back is recorded, not assumed."""
    uses: dict[str, list[F.Msg]] = defaultdict(list)
    word_days: dict[str, list[datetime]] = defaultdict(list)
    for m in h.msgs:
        ws = words(m.text)
        rare = {w for w in ws if w not in STOP and z(w) <= UNCOMMON_ZIPF}
        for w in rare:
            word_days[w].append(m.at)
        if not rare:
            continue
        seen = set()
        for n in (2, 3, 4):
            for i in range(len(ws) - n + 1):
                g = ws[i:i + n]
                if g[0] in STOP or g[-1] in STOP or not rare & set(g):
                    continue
                p = " ".join(g)
                if p not in seen:
                    seen.add(p)
                    uses[p].append(m)
    present_at = lambda m: {x.author for x in h.between(m.at - timedelta(hours=12), m.at + timedelta(hours=12))
                            if x.channel == m.channel}
    out = []
    for p, ms in uses.items():
        if not 2 <= len(ms) <= RESURFACE_MAX_USES:
            continue
        for a, b in zip(ms, ms[1:]):
            gap = (b.at - a.at).days
            if gap < RESURFACE_DAYS:
                continue
            before = ms[:ms.index(b)]
            if len(before) < 2 or (len({m.author for m in before}) < 2 and b.author == a.author):
                continue                                   # not yet a shared reference before the silence
            rarest = min((w for w in p.split() if w not in STOP), key=z)
            during = sum(1 for t in word_days[rarest] if a.at < t < b.at - timedelta(days=1))
            if during > 4:
                continue                                   # the topic never went away
            there = present_at(a)
            out.append(Finding(
                "resurfaced", f"resurfaced:{p}:{b.id}", b.at, list(dict.fromkeys([a.author, b.author])),
                [before[0].id, a.id, b.id] if before[0] is not a else [a.id, b.id],
                {"phrase": p, "days": gap, "uses_before": len(before), "people_before": len({m.author for m in before}),
                 "by_original": b.author == a.author,
                 "by_someone_present": b.author in there},
                {"gap_threshold_days": RESURFACE_DAYS, "rarest_word_uses_during_gap": during},
                min(1.0, gap / 365) * min(1.0, len(before) / 4) * (1.0 if b.author != a.author else 0.7),
                "A phrase with an uncommon word, used at least twice (by two people, or revived by someone else), "
                "then absent for the gap with its rarest word near-absent too; the last use before and the return "
                "are the evidence.",
                ["the same words can return by coincidence; 'present' means posting in that channel within 12 hours"]))
    return out


# ---------------------------------------------------------------- contextual habits

SITUATIONS = {
    "a question": lambda t, who: bool(QUESTION.search(t.text)),
    "a link": lambda t, who: "http" in t.text,
    "an image or file": lambda t, who: t.media and len(t.text.strip()) < 20,
    "laughter": lambda t, who: bool(F.LAUGH.search(t.text.lower())),
    "shouting": lambda t, who: len(SHOUT.findall(t.text)) >= 6 and t.text.upper() == t.text,
    "a long message": lambda t, who: len(t.text.split()) >= 40,
    "being mentioned": lambda t, who: who in t.mentions,
}


def habits(h: F.History, names: frozenset[str], to: dict[int, F.Msg] | None = None) -> list[Finding]:
    """For each member, expression and situation: the share of their replies to that situation containing the
    expression, against their other replies (one-sided Fisher test) and against everyone else's replies to the
    same situation. An expression copied from the message answered does not count. `to` replaces the reply
    matching (experiments shuffle it for a null)."""
    to = responding_to(h) if to is None else to
    per = defaultdict(lambda: {"n": Counter(), "k": Counter(), "weeks": defaultdict(set), "ev": defaultdict(list)})
    others = {"n": Counter(), "k": Counter()}             # (situation) and (situation, term) over all members
    total = Counter()
    for m in h.msgs:
        t = to.get(m.id)
        if t is None:
            continue
        ts = {x for x in L.terms(m.text, names) if x not in STOP} - set(L.terms(t.text, names))
        sits = [s for s, f in SITUATIONS.items() if f(t, m.author)] or ["other"]
        d = per[m.author]
        total[m.author] += 1
        week = m.at.isocalendar()[:2]
        for s in sits:
            d["n"][s] += 1
            others["n"][s] += 1
            for x in ts:
                d["k"][(s, x)] += 1
                others["k"][(s, x)] += 1
                d["weeks"][(s, x)].add(week)
                if len(d["ev"][(s, x)]) < 6:
                    d["ev"][(s, x)].append((t.id, m.id))
        for x in ts:
            d["k"][("*", x)] += 1
    out = []
    for who, d in per.items():
        n_all = total[who]
        for (s, x), k in d["k"].items():
            if s in ("*", "other") or k < HABIT_MIN or len(d["weeks"][(s, x)]) < HABIT_WEEKS:
                continue
            n_s = d["n"][s]
            k_all = d["k"][("*", x)]
            rate_s, rate_else = k / n_s, (k_all - k) / max(1, n_all - n_s)
            o_n, o_k = others["n"][s] - n_s, others["k"][(s, x)] - k
            rate_others = o_k / o_n if o_n else 0.0
            if rate_s < HABIT_LIFT * max(rate_else, 1e-9) or rate_s < HABIT_LIFT * max(rate_others, 1e-9):
                continue
            p = hypergeom_sf(k, n_all, k_all, n_s)
            zz = -math.log10(max(p, 1e-300))
            if zz < HABIT_Z:
                continue
            ev = d["ev"][(s, x)]
            out.append(Finding(
                "habit", f"habit:{who}:{s}:{x}", h.by_id[ev[-1][1]].at, [who], [pair[1] for pair in ev[-3:]],
                {"person": h.names.get(who, "someone"), "expression": x, "situation": s, "uses_in_situation": k,
                 "replies_to_situation": n_s, "share": round(rate_s, 3), "share_other_replies": round(rate_else, 3),
                 "share_everyone_else": round(rate_others, 3)},
                {"against": "the member's other replies and everyone else's replies to the same situation",
                 "fisher_minus_log10_p": round(zz, 1)},
                min(1.0, zz / 20) * min(1.0, k / 20),
                "Replies are matched to what they answer (reply target, or the previous message by someone else under "
                "three minutes earlier); situations are read from that message's form, never its meaning.",
                ["many expressions and situations are tested: only strong, repeated associations are kept"]))
    return out


# ---------------------------------------------------------------- rituals

def rituals(h: F.History, names: frozenset[str], z: Zipf) -> list[Finding]:
    """Expressions concentrated on one weekday (against the server's own weekday distribution), or on the same
    fortnight in two different years, used by at least two people over several weeks."""
    day_total = Counter(m.at.astimezone(h.tz).weekday() for m in h.msgs)
    all_n = sum(day_total.values())
    uses: dict[str, list[F.Msg]] = defaultdict(list)
    for m in h.msgs:
        for x in set(L.terms(m.text, names)):
            if x not in STOP and " " not in x:
                uses[x].append(m)
    out = []
    dname = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    for x, ms in uses.items():
        if len(ms) < RITUAL_MIN or len({m.author for m in ms}) < 2 or (not x.startswith(":") and z(x) > 5.0):
            continue
        weeks = {m.at.isocalendar()[:2] for m in ms}
        if len(weeks) < RITUAL_WEEKS:
            continue
        days = Counter(m.at.astimezone(h.tz).weekday() for m in ms)
        d, k = days.most_common(1)[0]
        share, base = k / len(ms), day_total[d] / all_n
        on = [m for m in ms if m.at.astimezone(h.tz).weekday() == d]
        on_weeks = len({m.at.isocalendar()[:2] for m in on})
        surprise = binom_surprise(k, len(ms), base)
        if share >= RITUAL_SHARE and share >= RITUAL_LIFT * base and on_weeks >= 4 and surprise >= 6 \
                and len({m.author for m in on}) >= 2:
            out.append(Finding(
                "ritual", f"ritual:{x}:{d}", on[-1].at, sorted({m.author for m in on})[:6], [on[0].id, on[-1].id],
                {"expression": x, "weekday": dname[d], "uses": len(ms), "on_that_day": k, "share": round(share, 2),
                 "weeks": len({m.at.isocalendar()[:2] for m in on}), "people": len({m.author for m in on})},
                {"server_share_of_that_weekday": round(base, 3), "binomial_minus_log10_p": round(surprise, 1)},
                min(1.0, (share / base - 1) / 4) * min(1.0, len(weeks) / 12),
                "Weekday of every use against the weekday mix of all messages."))
        years = defaultdict(list)
        for m in ms:
            years[m.at.year].append(m)
        if len(years) >= 2:
            ys = sorted(years)
            for y0, y1 in zip(ys, ys[1:]):
                for m0 in years[y0]:
                    doy = m0.at.timetuple().tm_yday
                    a = [m for m in years[y0] if abs(m.at.timetuple().tm_yday - doy) <= 7]
                    b = [m for m in years[y1] if abs(m.at.timetuple().tm_yday - doy) <= 7]
                    inside = len(a) + len(b)
                    if len(a) >= 3 and len(b) >= 3 and inside >= 0.6 * len(ms):
                        out.append(Finding(
                            "ritual", f"ritual:{x}:annual", b[-1].at, sorted({m.author for m in a + b})[:6],
                            [a[0].id, b[-1].id],
                            {"expression": x, "annual": True, "first_year": y0, "second_year": y1, "uses": len(ms),
                             "in_those_weeks": inside},
                            {"share_inside_the_two_fortnights": round(inside / len(ms), 2)},
                            min(1.0, inside / 20), "Uses concentrated in the same two weeks of two years."))
                        break
    return out


# ---------------------------------------------------------------- records and coincidences

def norm(text: str) -> str:
    return " ".join(text.lower().split())


def records(h: F.History) -> list[Finding]:
    """New all-time records as they happen: the longest echo chain (the same message by several people in a row),
    the longest jinx (two people, the same words, seconds apart), the longest two-person rally."""
    out = []
    best = {"chain": 0, "jinx": 0, "rally": 0}
    by_channel: dict[int, list[F.Msg]] = defaultdict(list)
    for m in h.msgs:
        by_channel[m.channel].append(m)

    def record(kind, value, ms, people, extra):
        if value > best[kind]:
            prev = best[kind]
            best[kind] = value
            if prev:                                        # the first instance is not a record yet
                out.append(Finding(
                    "record", f"record:{kind}:{ms[-1].id}", ms[-1].at, people, [m.id for m in ms][:8],
                    {"record": kind, "value": value, "previous_record": prev, **extra},
                    {"previous_record": prev}, min(1.0, value / (2 * prev)),
                    {"chain": "Consecutive identical messages in a channel by different people.",
                     "jinx": "Two people posting the same words within seconds.",
                     "rally": "Alternating messages between two people, each under two minutes after the last."}[kind]))
    events = []
    for ch, ms in by_channel.items():
        i = 0
        while i < len(ms):                                   # echo chains
            j = i
            while j + 1 < len(ms) and norm(ms[j + 1].text) == norm(ms[i].text) and norm(ms[i].text):
                j += 1
            run = ms[i:j + 1]
            authors = list(dict.fromkeys(m.author for m in run))
            if len(authors) >= 3 and len(run) >= CHAIN_MIN:
                events.append((run[-1].at, "chain", len(authors), run, authors, {}))
            i = j + 1
        for a, b in zip(ms, ms[1:]):                         # jinxes
            if a.author != b.author and norm(a.text) and norm(a.text) == norm(b.text) and \
                    (b.at - a.at).total_seconds() <= JINX_SECONDS and len(norm(a.text)) >= 3:
                events.append((b.at, "jinx", len(norm(a.text).split()), [a, b], [a.author, b.author],
                               {"seconds": round((b.at - a.at).total_seconds(), 1)}))
        i = 0
        while i < len(ms) - 1:                               # rallies
            pair = {ms[i].author, ms[i + 1].author}
            j = i
            while j + 1 < len(ms) and ms[j + 1].author != ms[j].author and ms[j + 1].author in pair and \
                    len(pair) == 2 and ms[j + 1].at - ms[j].at <= RALLY_GAP:
                j += 1
            if j - i + 1 >= 10:
                events.append((ms[j].at, "rally", j - i + 1, [ms[i], ms[j]], sorted(pair), {}))
            i = j + 1 if j > i else i + 1
    for at, kind, value, ms, people, extra in sorted(events, key=lambda e: e[0]):
        record(kind, value, ms, people, extra)
    return out


# ---------------------------------------------------------------- attempts, reposts, reactions

def attempts(h: F.History, z: Zipf, names: frozenset[str]) -> list[Finding]:
    """Calls to do something together, grouped by their most uncommon word (usually the game or show), with the
    number of other people who posted in the channel in the next twenty minutes."""
    by_key: dict[str, list[tuple[F.Msg, int]]] = defaultdict(list)
    for m in h.msgs:
        if not ATTEMPT.search(m.text):
            continue
        ws = [w for w in words(m.text) if w not in STOP and w not in names and len(w) >= 3]
        key = min(ws, key=z) if ws else "something"
        answered = {x.author for x in h.between(m.at, m.at + ATTEMPT_WINDOW) if x.channel == m.channel} - {m.author}
        by_key[key].append((m, len(answered)))
    out = []
    for key, calls in by_key.items():
        if len(calls) < 4 or len({c[0].at.isocalendar()[:2] for c in calls}) < 3:
            continue
        for k in range(3, len(calls)):
            m, n = calls[k]
            earlier = [c[1] for c in calls[:k]]
            if n >= 3 and max(earlier) < 3 or k == len(calls) - 1:
                out.append(Finding(
                    "attempt", f"attempt:{key}:{m.id}", m.at, list(dict.fromkeys(c[0].author for c in calls[:k + 1]))[:6],
                    [c[0].id for c in calls[:k + 1]][-4:],
                    {"activity_word": key, "attempt_number": k + 1, "answered_now": n, "answered_before": earlier[-6:],
                     "first_success": n >= 3 and max(earlier) < 3},
                    {"answered_before_mean": round(statistics.fmean(earlier), 2)},
                    min(1.0, (k + 1) / 10) * (1.5 if n >= 3 and max(earlier) < 3 else 1.0) / 1.5,
                    "Calls matched by phrasing; 'answered' counts other people posting in the channel within twenty "
                    "minutes, not who joined.", ["answers are activity, not agreement"]))
    return out


def canon(url: str) -> str:
    u = url.rstrip(".,!?)").lower()
    u = re.sub(r"^https?://(www\.|m\.)?", "", u)
    if "youtube.com/watch" in u:
        v = re.search(r"[?&]v=([\w-]+)", u)
        return f"youtube/{v.group(1)}" if v else u
    if u.startswith("youtu.be/"):
        return "youtube/" + u.split("/", 1)[1].split("?")[0]
    return u.split("?")[0].split("#")[0]


def reposts(h: F.History) -> list[Finding]:
    first: dict[str, F.Msg] = {}
    out = []
    for m in h.msgs:
        for url in {canon(u) for u in URL.findall(m.text)}:
            if "discord.com" in url or "tenor.com" in url or "giphy.com" in url or "cdn." in url:
                continue
            f = first.get(url)
            if f is None:
                first[url] = m
                continue
            days = (m.at - f.at).days
            if days >= REPOST_DAYS:
                out.append(Finding(
                    "repost", f"repost:{url}:{m.id}", m.at, list(dict.fromkeys([f.author, m.author])), [f.id, m.id],
                    {"days": days, "same_person": f.author == m.author, "site": url.split("/")[0]},
                    {"threshold_days": REPOST_DAYS}, min(1.0, days / 365),
                    "The same link (normalised) posted again after a month or more."))
                first[url] = m
    return out


def reactions(h: F.History) -> list[Finding]:
    """Reactor, emoji and recipient: how often against the expectation from the reactor's use of that emoji and the
    share of their reactions that go to that person (Poisson surprise)."""
    by = Counter()
    react_e, react_to, react_all = Counter(), Counter(), Counter()
    ev = defaultdict(list)
    for mid, rs in h.reactions.items():
        m = h.by_id.get(mid)
        if m is None:
            continue
        for user, emoji in rs:
            if user == m.author:
                continue
            by[(user, emoji, m.author)] += 1
            react_e[(user, emoji)] += 1
            react_to[(user, m.author)] += 1
            react_all[user] += 1
            if len(ev[(user, emoji, m.author)]) < 4:
                ev[(user, emoji, m.author)].append(mid)
    out = []
    for (u, e, a), k in by.items():
        if k < REACTION_MIN:
            continue
        exp = react_e[(u, e)] * react_to[(u, a)] / react_all[u]
        if k < REACTION_LIFT * exp:
            continue
        s = L.poisson_surprise(k, max(exp, 1e-6))
        if s < 4:
            continue
        msgs = sorted(ev[(u, e, a)], key=lambda i: h.by_id[i].at)
        out.append(Finding(
            "reaction", f"reaction:{u}:{e}:{a}", h.by_id[msgs[-1]].at, [u, a], msgs,
            {"reactor": h.names.get(u, "someone"), "emoji": e, "recipient": h.names.get(a, "someone"), "times": k,
             "expected": round(exp, 1)},
            {"poisson_minus_log10_p": round(s, 1)}, min(1.0, s / 20),
            "Reaction counts; reaction times are unknown for backfilled reactions, so this has no date beyond the "
            "messages'.", ["a habit between two people: shown privately; not for publication without the people"]))
    return out


# ---------------------------------------------------------------- drift, predictions, spread

def drift(h: F.History, names: frozenset[str], z: Zipf, seed: int = 20261230) -> list[Finding]:
    """Expressions whose company changed: the distribution of other content words in the same messages, early
    half of its uses against late half (Jensen-Shannon), against random splits of the same uses."""
    ctx: dict[str, list[tuple[datetime, int, frozenset]]] = defaultdict(list)
    for m in h.msgs:
        ws = [w for w in words(m.text) if w not in STOP and w not in names]
        if len(ws) < 3:
            continue
        s = frozenset(ws)
        for w in s:
            if z(w) <= 4.0:
                ctx[w].append((m.at, m.id, s - {w}))
    rng = random.Random(seed)

    def js(a: Counter, b: Counter) -> float:
        na, nb = sum(a.values()) or 1, sum(b.values()) or 1
        d = 0.0
        for w in set(a) | set(b):
            p, q = a[w] / na, b[w] / nb
            mm = (p + q) / 2
            d += (p * math.log(p / mm) if p else 0) + (q * math.log(q / mm) if q else 0)
        return d / 2

    out = []
    for w, uses in ctx.items():
        if len(uses) < 2 * DRIFT_MIN:
            continue
        half = len(uses) // 2
        bag = lambda xs: Counter(x for _, _, s in xs for x in s)
        obs = js(bag(uses[:half]), bag(uses[half:]))
        null = []
        for _ in range(DRIFT_PERMUTATIONS):
            sh = uses[:]
            rng.shuffle(sh)
            null.append(js(bag(sh[:half]), bag(sh[half:])))
        mu, sd = statistics.fmean(null), statistics.pstdev(null) or 1e-9
        zz = (obs - mu) / sd
        if zz < 6:
            continue
        early, late = bag(uses[:half]), bag(uses[half:])
        top = lambda a, b: [x for x, _ in sorted(a.items(), key=lambda kv: -(kv[1] / sum(a.values())
                                                                            - b[kv[0]] / sum(b.values())))[:5]]
        out.append(Finding(
            "drift", f"drift:{w}", uses[-1][0], [], [uses[0][1], uses[half - 1][1], uses[half][1], uses[-1][1]],
            {"expression": w, "uses": len(uses), "split_at": uses[half][0].date().isoformat(),
             "early_company": top(early, late), "late_company": top(late, early)},
            {"js": round(obs, 3), "random_split_js_mean": round(mu, 3), "z": round(zz, 1)},
            min(1.0, zz / 30),
            "Words sharing a message with it, early half against late half of its uses; random splits as the null.",
            ["a change of company is often a change of topic, not of meaning"]))
    return out


def predictions(h: F.History, z: Zipf, names: frozenset[str]) -> list[Finding]:
    out = []
    by_author: dict[int, list[F.Msg]] = defaultdict(list)
    for m in h.msgs:
        if FORECAST.search(m.text):
            by_author[m.author].append(m)
        if not CALLED.search(m.text):
            continue
        before = [x for x in h.msgs[max(0, h.pos[m.id] - 30):h.pos[m.id]] if x.channel == m.channel][-10:]
        rare = {w for x in before + [m] for w in words(x.text) if w not in STOP and w not in names and z(w) <= 3.5}
        if not rare:
            continue
        best, overlap = None, 0
        for f in by_author[m.author]:
            if not timedelta(days=1) <= m.at - f.at <= timedelta(days=180):
                continue
            k = len(rare & {w for w in words(f.text)})
            if k > overlap:
                best, overlap = f, k
        if best is not None and overlap >= 2:
            out.append(Finding(
                "prediction", f"prediction:{m.id}", m.at, [m.author], [best.id, m.id],
                {"person": h.names.get(m.author, "someone"), "days": (m.at - best.at).days, "shared_rare_words": overlap},
                {"forecasts_by_them_in_window": sum(1 for f in by_author[m.author]
                                                    if timedelta(days=1) <= m.at - f.at <= timedelta(days=180))},
                min(1.0, overlap / 4),
                "A claim of having called it, linked to the same person's earlier message with future wording that "
                "shares at least two uncommon words with the claim's context.",
                ["whether it actually happened is not checked; it is their own claim"]))
    return out


def spread(h: F.History, counts: L.Counts, period_of, z: Zipf, min_people: int = 5) -> list[Finding]:
    """Expressions adopted at a higher rate by people who had seen them (used by someone else in a channel they
    posted in, the previous two periods) than by people who had not: lore.exposure, per expression.

    Calibrated: common words (general frequency zipf >= 5) cannot have been learned here, yet show the same
    pattern because active people use more words of every kind. Only distinctive expressions whose rate ratio
    exceeds the 95th percentile of the common words' ratios, with a one-sided Fisher p below 1e-4, are kept."""
    active = L.activity(h.msgs, lambda at: period_of(at))
    rows_by_term: dict[str, list] = defaultdict(list)
    wanted = {t for t, users in counts.users.items() if len(users) >= min_people and " " not in t}
    for m in h.msgs:
        for x in set(L.terms(m.text)) & wanted:
            rows_by_term[x].append((m.id, m.author, m.channel, m.at))
    ratio = lambda ae, pe, au, pu: ((ae + 0.5) / (pe + 1)) / ((au + 0.5) / (pu + 1))
    stats, controls = {}, []
    for t, rows in rows_by_term.items():
        st = L.exposure(rows, active, lambda at: period_of(at))
        common = not t.startswith(":") and not L.EMOJI.fullmatch(t) and z(t) >= 5.0
        if common:
            controls.append(ratio(*st))
        elif t.startswith(":") or L.EMOJI.fullmatch(t) or z(t) <= 3.5:
            stats[t] = st
    if len(controls) < 20:
        return []
    bar = sorted(controls)[int(0.95 * len(controls))]
    out = []
    for t, (ae, pe, au, pu) in stats.items():
        r = ratio(ae, pe, au, pu)
        if ae < 4 or r <= max(bar, 2.0):
            continue
        p = hypergeom_sf(ae, pe + pu, ae + au, pe)
        if p > 1e-4:
            continue
        rows = rows_by_term[t]
        chain = L.borrowing(rows_by_term, t)
        firsts = [rows[0][0]] + [c[2] for c in chain][:5]
        out.append(Finding(
            "spread", f"spread:{t}", h.by_id[firsts[-1]].at, list(dict.fromkeys([rows[0][1]] + [c[0] for c in chain]))[:8],
            firsts, {"expression": t, "adopters": len(chain) + 1, "adopted_after_seeing": ae,
                     "rate_seen": round(ae / pe, 3) if pe else 0.0, "rate_not_seen": round(au / pu, 3) if pu else 0.0},
            {"ratio": round(r, 2), "common_word_95th_percentile": round(bar, 2), "common_words": len(controls),
             "fisher_minus_log10_p": round(-math.log10(max(p, 1e-300)), 1)},
            min(1.0, math.log(r / bar + 1)) * min(1.0, math.log1p(len(chain)) / 3),
            "Discrete-time adoption: each active non-user per period is exposed or not; adoption rates compared, "
            "against the same comparison for common words.",
            ["observational: people active where an expression circulates are also more engaged there"]))
    return out


SHIFT_MONTHS, SHIFT_MIN, SHIFT_HOURS = 4, 50, 3.0


def shifts(h: F.History) -> list[Finding]:
    """A member's month against their own earlier months (at least SHIFT_MONTHS of SHIFT_MIN messages): the typical
    hour moved by SHIFT_HOURS or more and further than any earlier month strayed; a new home channel; more people
    replied to. Increases and moves only: never a drop in anyone's activity."""
    acc = defaultdict(lambda: {"hours": [], "channels": Counter(), "reach": set(), "last": None})
    for m in h.msgs:
        local = m.at.astimezone(h.tz)
        a = acc[(m.author, local.strftime("%Y-%m"))]
        a["hours"].append(local.hour + local.minute / 60)
        a["channels"][m.channel] += 1
        p = h.by_id.get(m.reply_to) if m.reply_to else None
        if p and p.author != m.author:
            a["reach"].add(p.author)
        a["last"] = m
    circ = lambda hs: (math.degrees(math.atan2(sum(math.sin(math.radians(15 * x)) for x in hs),
                                               sum(math.cos(math.radians(15 * x)) for x in hs))) / 15) % 24
    dist = lambda a, b: min(abs(a - b), 24 - abs(a - b))
    by_member = defaultdict(list)
    for (who, month), a in acc.items():
        if len(a["hours"]) >= SHIFT_MIN:
            by_member[who].append((month, a))
    out = []
    for who, months in by_member.items():
        months.sort(key=lambda x: x[0])
        for i in range(SHIFT_MONTHS, len(months)):
            month, cur = months[i]
            past = [a for _, a in months[:i]]
            pooled = [x for a in past for x in a["hours"]]
            base, now = circ(pooled), circ(cur["hours"])
            stray = max(dist(circ(a["hours"]), base) for a in past)
            d = dist(now, base)
            name = h.names.get(who, "someone")
            ev = [cur["last"].id]
            if d >= SHIFT_HOURS and d > stray:
                out.append(Finding("shift", f"shift:{who}:{month}:hour", cur["last"].at, [who], ev,
                                   {"person": name, "month": month, "change": "typical hour",
                                    "now": f"{int(now):02d}:{int(now % 1 * 60):02d}",
                                    "before": f"{int(base):02d}:{int(base % 1 * 60):02d}", "hours_moved": round(d, 1)},
                                   {"earlier_months": len(past), "largest_earlier_stray_hours": round(stray, 1)},
                                   min(1.0, d / 8), "Circular mean of message times, this month against all earlier "
                                   "months pooled; kept only when it moved further than any earlier month had.",
                                   ["one month can reflect a holiday or a schedule change: no reason is implied"]))
            top, k = cur["channels"].most_common(1)[0]
            before = Counter()
            for a in past:
                before.update(a["channels"])
            share_now, share_before = k / len(cur["hours"]), before[top] / max(1, sum(before.values()))
            if share_now >= 0.4 and share_before < 0.15:
                out.append(Finding("shift", f"shift:{who}:{month}:channel", cur["last"].at, [who], ev,
                                   {"person": name, "month": month, "change": "home channel",
                                    "channel": h.channel_name(top), "share_now": round(share_now, 2),
                                    "share_before": round(share_before, 2)},
                                   {"earlier_months": len(past)}, min(1.0, share_now - share_before),
                                   "Share of the member's messages in their busiest channel this month against that "
                                   "channel's share in all their earlier months."))
            reach = [len(a["reach"]) for a in past]
            med = statistics.median(reach)
            mad = statistics.median(abs(x - med) for x in reach) * 1.4826 or 1.0
            if (len(cur["reach"]) - med) / mad >= 3 and len(cur["reach"]) >= med + 3:
                out.append(Finding("shift", f"shift:{who}:{month}:reach", cur["last"].at, [who], ev,
                                   {"person": name, "month": month, "change": "people replied to",
                                    "now": len(cur["reach"]), "usual": med},
                                   {"earlier_months": len(past), "robust_z": round((len(cur["reach"]) - med) / mad, 1)},
                                   min(1.0, (len(cur["reach"]) - med) / 10),
                                   "Distinct people the member replied to this month against their earlier months."))
    return out


FAMILIES = ("callback", "resurfaced", "habit", "ritual", "record", "attempt", "repost", "reaction", "drift",
            "prediction", "spread", "shift")


def discover(h: F.History, names: frozenset[str], counts: L.Counts | None = None, period_of=None,
             only: tuple[str, ...] = FAMILIES, timings: dict | None = None) -> list[Finding]:
    import time
    z = Zipf()
    run = {"callback": lambda: callbacks(h), "resurfaced": lambda: resurfaced(h, z), "habit": lambda: habits(h, names),
           "ritual": lambda: rituals(h, names, z), "record": lambda: records(h), "attempt": lambda: attempts(h, z, names),
           "repost": lambda: reposts(h), "reaction": lambda: reactions(h), "drift": lambda: drift(h, names, z),
           "prediction": lambda: predictions(h, z, names), "shift": lambda: shifts(h),
           "spread": lambda: spread(h, counts, period_of, z) if counts is not None else []}
    out = []
    for fam in only:
        t = time.monotonic()
        out += run[fam]()
        if timings is not None:
            timings[fam] = round(time.monotonic() - t, 1)
    return out


PUBLISHABLE = ("callback", "resurfaced", "habit", "ritual", "record", "attempt", "repost", "prediction", "spread")
STATE = ("habit", "ritual", "spread", "drift", "reaction")   # shift is keyed by month: an event     # standing patterns: reported in the week they appear
FINDING_FLOOR = 0.5


def upto(h: F.History, end: datetime) -> F.History:
    return F.History(h.tz, [m for m in h.msgs if m.at < end], h.names, h.channels,
                     {k: v for k, v in h.reactions.items() if k in h.by_id and h.by_id[k].at < end})


def for_week(h: F.History, wk: F.Week, names: frozenset[str], counts: L.Counts, period_of,
             families: tuple[str, ...] = PUBLISHABLE) -> list[F.Fact]:
    """Findings that became observable in the week, as Observer facts (kind 'finding', key prefixed by family).
    Computed on the history before the week's end only. Event families (a callback, a record) count when their
    latest evidence falls in the week; standing patterns (a habit, a ritual, a spread) when they cross their
    threshold that week, that is, they exist at the week's end and did not at its start."""
    end = discover(upto(h, wk.end), names, counts, period_of, families)
    state = [f for f in families if f in STATE]
    before = {f.key for f in discover(upto(h, wk.start), names, counts, period_of, tuple(state))} if state else set()
    out = []
    for f in end:
        if f.family in STATE:
            if f.key in before:
                continue
        elif not wk.start <= f.at < wk.end:
            continue
        if f.strength < FINDING_FLOOR:
            continue
        if f.family == "attempt" and not f.values.get("first_success"):
            continue                       # unanswered calls stay private: listing them could embarrass the caller
        out.append(F.Fact(f.key, "finding", {**f.values, "family": f.family, "comparison": f.comparison}, f.strength,
                          f.method + (" Caveats: " + "; ".join(f.caveats) if f.caveats else ""), f.people, f.messages))
    return out
