"""Lore statistics: which expressions this community is coining, adopting, reviving or dropping.

Terms are words, two-word phrases and emoji (custom emoji by name). For a focal period the comparison is the
server's own history strictly before it, so a week is judged only on what was known by then.

A term's expected rate is the posterior mean of its rate on this server: its past uses, with its general frequency
in the languages the server writes in as the prior (wordfreq, the rarity prior spec 1 section 11 decided). The rise
score is the Poisson surprise of the focal count under that rate, -log10 P(X >= uses). Spec 1 suggested weighted
log-odds with an informative Dirichlet prior (Monroe, Colaresi and Quinn 2008); its z-score gives a term with no
past uses a variance dominated by the tiny prior, which buries exactly the newly coined terms lore looks for (an
invented word adopted by three people scored below 'house'), so the tail probability is used instead. Specificity,
the server's overall rate against the general one, separates lore (ours) from topics (everyone's word, used more).

Origins are reported as first observed, never as invented: the archive starts when the server did, but people bring
expressions from elsewhere, and edits, deletions and opt-outs remove messages from view. Nothing here prints text.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime

CUSTOM_EMOJI = re.compile(r"<a?:(\w{2,32}):\d+>")
NOISE = re.compile(r"https?://\S+|<[@#][!&]?\d+>|```.*?```|`[^`]*`", re.S)
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
WORD = re.compile(r"[^\W\d_][\w']*", re.U)
NON_LATIN = re.compile(r"[^\x00-\u024F\s']")
NEUTRAL_ZIPF = 4.0                  # ponytail: Korean and Chinese terms get a neutral prior (wordfreq would need
                                    # mecab and jieba); give them real rarities if they ever matter for lore
PRIOR_TOKENS = 20000.0              # strength of the general-language prior, in tokens (about three days of chat)
FLOOR_ZIPF = 1.0                    # wordfreq returns 0 for unknown words; treat them as this rare


def terms(text: str, names: frozenset[str] = frozenset()) -> list[str]:
    """Words (lowercased, 2+ letters, not member names), adjacent word pairs, unicode emoji and custom emoji names
    as ':name:'. Links, mentions and code are dropped."""
    out = [f":{m.lower()}:" for m in CUSTOM_EMOJI.findall(text)]
    text = NOISE.sub(" ", CUSTOM_EMOJI.sub(" ", text))
    out += EMOJI.findall(text)
    words = [w.lower().strip("'") for w in WORD.findall(text)]
    words = [w for w in words if len(w) >= 2]
    out += [w for w in words if w not in names]
    out += [f"{a} {b}" for a, b in zip(words, words[1:]) if a not in names and b not in names]
    return out


def langs() -> tuple[str, ...]:
    """wordfreq languages the server writes in, from OBSERVER_LANGS (private env, comma-separated; default en)."""
    return tuple(x.strip() for x in os.environ.get("OBSERVER_LANGS", "en").split(",") if x.strip())


def rarity(term: str) -> float:
    """General frequency of a term per token across langs() (the most common reading wins); emoji count as rare."""
    from wordfreq import zipf_frequency
    if term.startswith(":") or EMOJI.fullmatch(term):
        return 10 ** (FLOOR_ZIPF - 9)
    if NON_LATIN.search(term):
        return 10 ** (NEUTRAL_ZIPF - 9)
    zipf = max(max(zipf_frequency(term, lang) for lang in langs()), FLOOR_ZIPF)
    return 10 ** (zipf - 9)


@dataclass
class Counts:
    """Term counts per period over the whole history (periods are ordered labels, e.g. week starts)."""
    periods: list = field(default_factory=list)
    tokens: list[int] = field(default_factory=list)                       # all terms per period
    by_term: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))  # term -> period -> count
    people: dict[str, dict] = field(default_factory=lambda: defaultdict(lambda: defaultdict(set)))  # term -> period -> authors
    first: dict[str, tuple[datetime, int, int]] = field(default_factory=dict)          # term -> (at, author, message)
    users: dict[str, dict[int, tuple[datetime, int]]] = field(default_factory=lambda: defaultdict(dict))  # first use per author


def count(rows, period_of, names: frozenset[str] = frozenset(), min_total: int = 3) -> Counts:
    """rows: (message id, author id, created_at, text) in time order. Terms seen fewer than `min_total` times in
    the whole history are dropped (they cannot be lore yet)."""
    c = Counts()
    index: dict = {}
    for mid, author, at, text in rows:
        p = period_of(at)
        if p not in index:
            index[p] = len(c.periods)
            c.periods.append(p)
            c.tokens.append(0)
        k = index[p]
        ts = terms(text or "", names)
        c.tokens[k] += len(ts)
        for t in ts:
            c.by_term[t][k] += 1
            c.people[t][k].add(author)
            c.first.setdefault(t, (at, author, mid))
            c.users[t].setdefault(author, (at, mid))
    for t in [t for t, by in c.by_term.items() if sum(by.values()) < min_total]:
        for d in (c.by_term, c.people, c.first, c.users):
            d.pop(t, None)
    return c


@dataclass(frozen=True)
class Term:
    term: str
    surprise: float          # -log10 P(at least `focal` uses | the expected rate from the past and the prior)
    expected: float          # uses the past and the prior predicted for the focal period
    focal: int               # uses in the focal period
    past: int                # uses before it
    people: int              # distinct authors in the focal period
    first_seen: datetime     # first observed use (not necessarily the origin)
    first_author: int
    first_message: int
    weeks_silent: int        # periods without a use immediately before the focal one (revival when large)
    specificity: float       # log10 of the server's rate over the general rate: lore when high, topic when low


def log_odds(y_i: float, n_i: float, y_j: float, n_j: float, alpha_w: float, alpha0: float) -> float:
    """Monroe et al. (2008), equation 22: z-score of the weighted log-odds ratio with an informative prior. Used
    where every term has background uses (a member against everyone else), not for new coinages."""
    d = (math.log((y_i + alpha_w) / (n_i + alpha0 - y_i - alpha_w))
         - math.log((y_j + alpha_w) / (n_j + alpha0 - y_j - alpha_w)))
    return d / math.sqrt(1 / (y_i + alpha_w) + 1 / (y_j + alpha_w))


def poisson_surprise(k: int, lam: float, terms: int = 400) -> float:
    """-log10 P(X >= k) for X ~ Poisson(lam), summed in log space (k is small: uses of one term in one week)."""
    if k <= lam:
        return 0.0
    logs = [j * math.log(lam) - lam - math.lgamma(j + 1) for j in range(k, k + terms)]
    top = max(logs)
    return -(top + math.log(sum(math.exp(x - top) for x in logs))) / math.log(10)


def rising(c: Counts, focal: int, min_uses: int = 4, min_people: int = 2, limit: int = 40) -> list[Term]:
    """Terms more frequent in period `focal` than the server's past predicts, used by at least `min_people`."""
    n_i = c.tokens[focal]
    n_j = sum(c.tokens[:focal])
    if not n_i or not n_j:
        return []
    all_tokens = sum(c.tokens)
    out = []
    for t, by in c.by_term.items():
        y_i = by.get(focal, 0)
        if y_i < min_uses or len(c.people[t].get(focal, ())) < min_people:
            continue
        y_j = sum(v for k, v in by.items() if k < focal)
        general = rarity(t)
        expected = n_i * (y_j + PRIOR_TOKENS * general) / (n_j + PRIOR_TOKENS)
        silent = 0
        for k in range(focal - 1, -1, -1):
            if by.get(k, 0):
                break
            silent += 1
        at, author, mid = c.first[t]
        specificity = math.log10((sum(by.values()) / all_tokens) / general)
        out.append(Term(t, poisson_surprise(y_i, expected), expected, y_i, y_j, len(c.people[t][focal]), at, author,
                        mid, silent, specificity))
    out.sort(key=lambda x: -x.surprise)
    return _dedupe(out)[:limit]


def _dedupe(ts: list[Term]) -> list[Term]:
    """Drop a word whose rise is explained by a phrase above it (or a phrase made of a word above it with nearly
    the same uses), so 'skill' and 'skill issue' do not both appear."""
    kept: list[Term] = []
    for t in ts:
        parts = set(t.term.split())
        if any((parts <= set(k.term.split()) or set(k.term.split()) <= parts) and t.focal <= 1.25 * k.focal
               for k in kept):
            continue
        kept.append(t)
    return kept


def adoption(c: Counts, term: str) -> list[tuple[int, datetime, int]]:
    """(author, first use, message) in order: how a term spread from person to person."""
    return sorted(((a, at, mid) for a, (at, mid) in c.users.get(term, {}).items()), key=lambda x: x[1])


def series(c: Counts, term: str) -> list[int]:
    by = c.by_term.get(term, {})
    return [by.get(k, 0) for k in range(len(c.periods))]


ACTIVE_WEEKS, DORMANT_WEEKS, REVIVAL_GAP = 4, 26, 8
EXPOSURE = 14      # days: a use this recent, in the same channel, counts as a plausible source for an adoption


@dataclass(frozen=True)
class Life:
    """A term's history as of period `asof` (inclusive): only what was observable by then."""
    term: str
    total: int
    people: int
    first_period: int
    peak_period: int
    peak_uses: int
    last_period: int
    active_weeks: int
    longest_silence: int          # periods
    revivals: int                 # returns after REVIVAL_GAP or more silent periods
    status: str                   # active, revived, dormant, extinct
    specificity: float


def life(c: Counts, term: str, asof: int | None = None) -> Life | None:
    asof = len(c.periods) - 1 if asof is None else asof
    by = {k: v for k, v in c.by_term.get(term, {}).items() if k <= asof}
    if not by:
        return None
    weeks = sorted(by)
    gaps = [b - a - 1 for a, b in zip(weeks, weeks[1:])]
    revivals = sum(1 for g in gaps if g >= REVIVAL_GAP)
    since = asof - weeks[-1]
    if since < ACTIVE_WEEKS:
        status = "revived" if gaps and gaps[-1] >= REVIVAL_GAP and weeks[-1] >= asof - ACTIVE_WEEKS + 1 else "active"
    else:
        status = "dormant" if since < DORMANT_WEEKS else "extinct"
    people = {a for k, s in c.people[term].items() if k <= asof for a in s}
    total = sum(by.values())
    tokens = sum(c.tokens[: asof + 1])
    peak = max(weeks, key=lambda k: (by[k], -k))
    return Life(term, total, len(people), weeks[0], peak, by[peak], weeks[-1], len(weeks), max(gaps, default=0),
                revivals, status, math.log10((total / tokens) / rarity(term)))


def borrowing(rows_by_term: dict[str, list[tuple[int, int, int, datetime]]], term: str
              ) -> list[tuple[int, int | None, int, int | None]]:
    """For each person after the first: (adopter, likely source or None, adopting message, source message).
    rows_by_term[term] holds (message id, author, channel, at) of every use in time order. The likely source is
    whoever used the term most recently before the adopter's first use, in the same channel, within EXPOSURE days:
    exposure, not proof (people also read other channels, or bring a word from elsewhere)."""
    seen: set[int] = set()
    out = []
    uses = rows_by_term.get(term, [])
    for k, (mid, author, channel, at) in enumerate(uses):
        if author in seen:
            continue
        if seen:
            source = next(((a, m) for m, a, ch, t in reversed(uses[:k])
                           if a != author and ch == channel and (at - t).days < EXPOSURE), (None, None))
            out.append((author, source[0], mid, source[1]))
        seen.add(author)
    return out


def score(l: Life) -> float:
    """Cultural weight for ranking lore: used widely, over time, and distinctly ours."""
    span = l.last_period - l.first_period + 1
    return math.log1p(l.total) * min(l.people, 12) * math.log1p(span) * max(l.specificity, 0)


ELONGATED = re.compile(r"(\w)\1{2,}")
GENERAL_ZIPF = 3.0       # a word at least this common in general use is ordinary vocabulary, not the server's
ARRIVAL_DAYS, ARRIVAL_PEOPLE = 14, 4


def origin(c: Counts, term: str) -> dict:
    """Evidence about where an expression came from, not a verdict. `variant_of` is the general word it elongates
    ('soooo' for 'so', checked in wordfreq); `arrived_with` counts the people whose first use fell within
    ARRIVAL_DAYS of the first observed one: several at once suggests something that reached everyone from outside
    (a release, a meme), one or two that spread later suggests something grown here. wordfreq's data predates
    2022, so recent internet vocabulary looks rare to it; the local model's reading, when cached, says whether the
    expression is known outside the server at all."""
    from wordfreq import zipf_frequency
    base = ELONGATED.sub(r"\1", term)
    variant = base if base != term and not NON_LATIN.search(base) and \
        max(zipf_frequency(base, lang) for lang in langs()) >= GENERAL_ZIPF else None
    first_at = c.first[term][0]
    arrived = sum(1 for at, _ in c.users.get(term, {}).values() if (at - first_at).days < ARRIVAL_DAYS)
    label = ("variant of a general word" if variant else
             f"arrived with {arrived} people within {ARRIVAL_DAYS} days" if arrived >= ARRIVAL_PEOPLE else
             "one or two first users, spread later" if len(c.users.get(term, {})) > arrived else "unclear")
    return {"variant_of": variant, "arrived_with": arrived, "label": label}


def activity(msgs, period_index) -> dict[int, dict[int, set[int]]]:
    """period -> author -> channels they posted in that period."""
    out: dict[int, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
    for m in msgs:
        out[period_index(m.at)][m.author].add(m.channel)
    return out


def exposure(uses: list[tuple[int, int, int, datetime]], active: dict[int, dict[int, set[int]]], period_index,
             window: int = 2) -> tuple[int, int, int, int]:
    """Does seeing an expression go with starting to use it? Over the periods after its first observed one, each
    active member who has not used it yet is at risk; they are exposed if it was used by someone else, in a channel
    they posted in, during the previous `window` periods. Returns (adoptions exposed, person-periods exposed,
    adoptions unexposed, person-periods unexposed). A higher exposed rate is consistent with diffusion inside the
    server; similar rates mean the observed order of adoption says little about who learned it from whom. Still
    observational: members active where an expression circulates are also more engaged in that part of the server."""
    if not uses:
        return 0, 0, 0, 0
    used_in: dict[int, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))   # period -> channel -> authors
    first: dict[int, int] = {}
    for _, author, channel, at in uses:
        k = period_index(at)
        used_in[k][channel].add(author)
        first.setdefault(author, k)
    start = period_index(uses[0][3])
    ae = pe = au = pu = 0
    for k in sorted(p for p in active if p > start):
        for who, channels in active[k].items():
            if first.get(who, k + 1) < k:
                continue                              # already a user
            seen = any(who not in used_in[j][ch] or len(used_in[j][ch]) > 1
                       for j in range(k - window, k) for ch in channels if used_in[j].get(ch))
            adopted = first.get(who) == k
            if seen:
                pe += 1
                ae += adopted
            else:
                pu += 1
                au += adopted
    return ae, pe, au, pu
