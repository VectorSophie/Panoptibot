"""Weekly facts for the Weekly Observer, computed deterministically from the filtered views and the conversation
graph. Each fact carries the exact values a writer may use, the people and messages it rests on, and how it was
computed, so every number in an issue can be traced and recomputed. Nothing here prints text.

A week is Monday 00:00 to Monday 00:00 in the server's time zone. Baselines use only weeks before the focal one.
"""
from __future__ import annotations

import re
import statistics
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg

from panoptibot.observer import lore as L

BASELINE_WEEKS = 8
RETURN_GAP = timedelta(days=21)        # a member's first message after this long counts as a return
MILESTONE_SERVER = 50_000              # the server's Nth message, every N
MILESTONE_PERSON = 10_000
INCIDENT_MIN = 15                      # messages of a conversation (or subtopic) inside the week
BIG = 150                              # conversations this large are presented by their level-1 subtopics
EXCERPT = 60
LAUGH = re.compile(r"\b(?:lol+|lmao+|lmfao+|rofl|haha\w*|ahah\w*|kek+|xd+)\b|[\U0001F602\U0001F923\U0001F480\U0001F62D]",
                   re.I)


@dataclass
class Msg:
    id: int
    author: int
    channel: int
    at: datetime
    reply_to: int | None
    text: str
    media: bool
    mentions: tuple = ()


@dataclass
class History:
    """Everything the facts need, loaded once: message metadata and text, reactions, names."""
    tz: ZoneInfo
    msgs: list[Msg]                                     # in id (time) order
    names: dict[int, str]
    channels: dict[int, tuple[str, int | None]]          # id -> (name, parent id)
    reactions: dict[int, list[tuple[int, str]]]          # message -> [(user, emoji)]
    by_id: dict[int, Msg] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.by_id = {m.id: m for m in self.msgs}
        self.pos = {m.id: k for k, m in enumerate(self.msgs)}
        self._times = [m.at for m in self.msgs]

    def between(self, start: datetime, end: datetime) -> list[Msg]:
        return self.msgs[bisect_left(self._times, start):bisect_left(self._times, end)]

    def channel_name(self, cid: int) -> str:
        name, parent = self.channels.get(cid, ("unknown", None))
        return f"{self.channels.get(parent, ('unknown', None))[0]} > {name}" if parent in self.channels else name


async def load(conn: psycopg.AsyncConnection, tz: ZoneInfo) -> History:
    rows = await (await conn.execute(
        "SELECT id, author_id, channel_id, created_at, reply_to_id, COALESCE(content, ''),"
        " (jsonb_array_length(attachment_meta) > 0 OR cardinality(sticker_ids) > 0), mention_ids FROM v_messages ORDER BY id"
    )).fetchall()
    names = dict(await (await conn.execute("SELECT id, display_name FROM v_members")).fetchall())
    channels = {i: (n, p) for i, n, p in await (await conn.execute("SELECT id, name, parent_id FROM v_channels")).fetchall()}
    reactions: dict[int, list] = defaultdict(list)
    for mid, user, emoji in await (await conn.execute("SELECT message_id, user_id, emoji FROM v_reactions")).fetchall():
        reactions[mid].append((user, emoji))
    msgs = sorted((Msg(r[0], r[1], r[2], r[3], r[4], r[5], bool(r[6]), tuple(r[7] or ())) for r in rows),
                  key=lambda m: (m.at, m.id))
    return History(tz, msgs, names, channels, dict(reactions))


@dataclass(frozen=True)
class Week:
    start: datetime
    end: datetime

    @property
    def label(self) -> str:
        y, w, _ = self.start.date().isocalendar()
        return f"{y}-W{w:02d}"

    def shifted(self, weeks: int) -> "Week":
        return Week(self.start + timedelta(weeks=weeks), self.end + timedelta(weeks=weeks))


def week(label: str, tz: ZoneInfo) -> Week:
    """'2026-W52' -> Monday 00:00 to the next Monday 00:00, local time."""
    y, w = label.split("-W")
    start = datetime.combine(date.fromisocalendar(int(y), int(w), 1), datetime.min.time(), tz)
    return Week(start, start + timedelta(days=7))


@dataclass
class Fact:
    key: str                     # stable identity across issues, for novelty (e.g. "lore:blorptastic")
    kind: str                    # volume, clock, people, reactions, pairs, milestone, lore, topic, year_ago, ...
    values: dict                 # the exact values a writer may state
    interest: float              # statistical interest in [0, 1]; selection combines it with other signals
    method: str                  # how it was computed, for the review page
    people: list[int] = field(default_factory=list)
    messages: list[int] = field(default_factory=list)       # evidence; quotable only after screening
    conversations: list[int] = field(default_factory=list)


def _weekly_counts(h: History, wk: Week, weeks: int, pick=lambda m: True) -> list[int]:
    return [sum(1 for m in h.between(wk.shifted(-k).start, wk.shifted(-k).end) if pick(m)) for k in range(1, weeks + 1)]


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def volume(h: History, wk: Week) -> list[Fact]:
    this = h.between(wk.start, wk.end)
    all_weeks = Counter()
    for m in h.msgs:
        if m.at < wk.end:
            local = m.at.astimezone(h.tz)
            all_weeks[(local - timedelta(days=local.weekday())).date()] += 1
    ranked = sorted(all_weeks.values(), reverse=True)
    rank = ranked.index(len(this)) + 1 if this else len(ranked)
    base = _weekly_counts(h, wk, BASELINE_WEEKS)
    median = statistics.median(base) if base else 0
    ratio = len(this) / median if median else 0
    extreme = min(rank, len(ranked) - rank + 1)
    facts = [Fact("volume", "volume", {
        "messages": len(this), "previous_week": base[0] if base else 0, "median_8_weeks": round(median),
        "ratio_to_median": round(ratio, 2), "rank_among_weeks": rank, "weeks_on_record": len(ranked),
        "people_active": len({m.author for m in this}), "channels_active": len({m.channel for m in this})},
        _clamp(1.2 - extreme / 6) if extreme <= 6 else _clamp(abs(ratio - 1) - 0.25),
        "Messages visible in the week; median of the 8 weeks before; rank among all weeks on record up to this one.")]
    by_channel = Counter(m.channel for m in this)
    for cid, n in by_channel.most_common(1):
        before = sum(1 for m in h.between(wk.start - timedelta(days=30), wk.start) if m.channel == cid)
        if before == 0 and n >= 20:
            facts.append(Fact(f"channel_revived:{cid}", "channel", {"channel": h.channel_name(cid), "messages": n,
                              "quiet_days_before": 30}, 0.6, "Busiest channel of the week had no messages in the 30 days before.",
                              messages=[m.id for m in this if m.channel == cid][:5]))
    return facts


def clock(h: History, wk: Week) -> list[Fact]:
    this = h.between(wk.start, wk.end)
    if not this:
        return []
    hours = Counter(m.at.astimezone(h.tz).hour for m in this)
    days = Counter(m.at.astimezone(h.tz).strftime("%A") for m in this)
    base = [m for k in range(1, BASELINE_WEEKS + 1) for m in h.between(wk.shifted(-k).start, wk.shifted(-k).end)]
    night = lambda ms: sum(1 for m in ms if m.at.astimezone(h.tz).hour < 6) / max(len(ms), 1)
    owls = Counter(m.author for m in this if 2 <= m.at.astimezone(h.tz).hour < 5)
    gaps = [(b.at - a.at, a, b) for a, b in zip(this, this[1:])]
    gap, before, after = max(gaps, key=lambda g: g[0]) if gaps else (timedelta(0), this[0], this[0])
    peak_hour, peak_n = hours.most_common(1)[0]
    facts = [Fact("clock", "clock", {
        "busiest_hour": f"{peak_hour:02d}:00", "busiest_hour_messages": peak_n,
        "busiest_day": days.most_common(1)[0][0], "quietest_day": min(days, key=days.get) if len(days) == 7 else "none",
        "night_share_percent": round(100 * night(this)), "night_share_percent_usual": round(100 * night(base)),
        "longest_silence_hours": round(gap.total_seconds() / 3600, 1),
        "silence_from": before.at.astimezone(h.tz).strftime("%A %H:%M"),
        "silence_to": after.at.astimezone(h.tz).strftime("%A %H:%M")},
        _clamp(abs(night(this) - night(base)) * 4),
        "Local-time hours and days of messages in the week; night is 00:00 to 06:00; usual is the 8 weeks before; "
        "the longest silence is the largest gap between consecutive messages anywhere on the server.",
        messages=[before.id, after.id])]
    if owls:
        who, n = owls.most_common(1)[0]
        if n >= 20:
            facts.append(Fact("night_owl", "award", {"person": h.names.get(who, "someone"), "messages_02_to_05": n},
                              _clamp(n / 150), "Most messages sent between 02:00 and 05:00 local time in the week.",
                              people=[who]))
    return facts


def people(h: History, wk: Week) -> list[Fact]:
    this = h.between(wk.start, wk.end)
    first_seen: dict[int, datetime] = {}
    last_before: dict[int, datetime] = {}
    for m in h.msgs:
        if m.at >= wk.start:
            break
        first_seen.setdefault(m.author, m.at)
        last_before[m.author] = m.at
    facts = []
    seen = set()
    for m in this:
        if m.author in seen:
            continue
        seen.add(m.author)
        if m.author not in first_seen:
            facts.append(Fact(f"newcomer:{m.author}", "people", {"person": h.names.get(m.author, "someone")}, 0.8,
                              "First visible message ever from this member.", people=[m.author], messages=[m.id]))
        elif m.at - last_before[m.author] >= RETURN_GAP:
            days = (m.at - last_before[m.author]).days
            facts.append(Fact(f"return:{m.author}", "people", {"person": h.names.get(m.author, "someone"),
                              "days_away": days}, _clamp(days / 90),
                              "First message after an inactivity gap of 21 days or more (lurkers may have read meanwhile).",
                              people=[m.author], messages=[m.id]))
    counts = Counter(m.author for m in this)
    for who, n in counts.items():
        base = _weekly_counts(h, wk, BASELINE_WEEKS, lambda m, w=who: m.author == w)
        median = statistics.median(base)
        if n >= 150 and median >= 20 and n / median >= 2:
            facts.append(Fact(f"surge:{who}", "people", {"person": h.names.get(who, "someone"), "messages": n,
                              "usual_weekly_median": round(median), "ratio": round(n / median, 1)},
                              _clamp((n / median - 1.5) / 3), "Messages in the week against the member's own median "
                              "of the 8 weeks before. Only rises are reported, never drops.", people=[who]))
    return facts


def reactions(h: History, wk: Week) -> list[Fact]:
    this = h.between(wk.start, wk.end)
    scored = sorted(((len({u for u, _ in h.reactions.get(m.id, [])}), m) for m in this if h.reactions.get(m.id)),
                    key=lambda x: (-x[0], x[1].id))
    facts = []
    for n, m in scored[:3]:
        if n >= 3:
            facts.append(Fact(f"reacted:{m.id}", "reactions", {"person": h.names.get(m.author, "someone"),
                              "reactors": n, "channel": h.channel_name(m.channel)}, _clamp(n / 8),
                              "Message of the week with the most distinct people reacting (reactions still present).",
                              people=[m.author], messages=[m.id]))
    emoji = Counter(e for m in this for _, e in h.reactions.get(m.id, []))
    if emoji:
        e, n = emoji.most_common(1)[0]
        facts.append(Fact("reaction_emoji", "reactions", {"emoji": e, "uses": n, "reactions_total": sum(emoji.values())},
                          0.2, "Most used reaction on messages sent in the week."))
    return facts


def pairs(h: History, wk: Week) -> list[Fact]:
    """Who replied to whom: the busiest pair and first-ever replies between two people."""
    before = set()
    for m in h.msgs:
        if m.at >= wk.start:
            break
        p = h.by_id.get(m.reply_to) if m.reply_to else None
        if p and p.author != m.author:
            before.add(frozenset((m.author, p.author)))
    week_pairs: Counter = Counter()
    first: dict[frozenset, Msg] = {}
    for m in h.between(wk.start, wk.end):
        p = h.by_id.get(m.reply_to) if m.reply_to else None
        if p and p.author != m.author:
            key = frozenset((m.author, p.author))
            week_pairs[key] += 1
            if key not in before:
                first.setdefault(key, m)
    facts = []
    if week_pairs:
        key, n = week_pairs.most_common(1)[0]
        a, b = sorted(key)
        facts.append(Fact(f"pair:{a}:{b}", "pairs", {"people": [h.names.get(a, "someone"), h.names.get(b, "someone")],
                          "replies_between_them": n, "explicit_replies_total": sum(week_pairs.values())},
                          _clamp(n / 60), "Explicit Discord replies between two members, both directions.", people=[a, b]))
    for key, m in sorted(first.items(), key=lambda x: x[1].id)[:3]:
        a, b = sorted(key)
        facts.append(Fact(f"first_reply:{a}:{b}", "pairs", {"people": [h.names.get(a, "someone"), h.names.get(b, "someone")]},
                          0.5, "The first explicit reply ever observed between these two members.", people=[a, b],
                          messages=[m.id]))
    return facts


def milestones(h: History, wk: Week) -> list[Fact]:
    facts = []
    index = bisect_left([m.at for m in h.msgs], wk.start)
    per_person = Counter(m.author for m in h.msgs[:index])
    for k, m in enumerate(h.between(wk.start, wk.end), start=index + 1):
        if k % MILESTONE_SERVER == 0:
            facts.append(Fact(f"milestone:{k}", "milestone", {"nth_message": k, "person": h.names.get(m.author, "someone"),
                              "channel": h.channel_name(m.channel)}, 0.9,
                              "Position of the message among all visible messages, in time order (deleted and "
                              "withheld messages are not counted).", people=[m.author], messages=[m.id]))
        per_person[m.author] += 1
        if per_person[m.author] % MILESTONE_PERSON == 0:
            facts.append(Fact(f"milestone:{m.author}:{per_person[m.author]}", "milestone", {
                "person": h.names.get(m.author, "someone"), "nth_message_of_theirs": per_person[m.author]}, 0.7,
                "The member's Nth visible message.", people=[m.author], messages=[m.id]))
    return facts


def lore_facts(h: History, wk: Week, counts: L.Counts, focal: int) -> list[Fact]:
    facts = []
    for t in L.rising(counts, focal, limit=200):
        if t.surprise < 3:
            continue
        adopters = [a for a, _, _ in L.adoption(counts, t.term)]
        week_users = sorted(counts.people[t.term][focal], key=lambda a: adopters.index(a))
        values = {"term": t.term, "uses_this_week": t.focal, "uses_before": t.past, "people_this_week": t.people,
                  "expected_uses": round(t.expected, 1),
                  "first_observed": t.first_seen.astimezone(h.tz).strftime("%Y-%m-%d"),
                  "first_observed_by": h.names.get(t.first_author, "someone"),
                  "people_ever": len(adopters), "weeks_silent_before": t.weeks_silent}
        if t.specificity >= 2:
            kind = "lore_new" if t.past == 0 else "lore_revived" if t.weeks_silent >= 8 else "lore"
            interest = _clamp(t.surprise / 25) * (1.2 if kind != "lore" else 1.0) * _clamp(t.people / 4 + 0.25)
        else:
            kind, interest = "topic", _clamp(t.surprise / 60)
        facts.append(Fact(f"term:{t.term}", kind, values, _clamp(interest),
                          "Uses in the week against the rate the server's past predicts (Poisson surprise "
                          f"{t.surprise:.1f}, specificity {t.specificity:.1f}); first observed is the earliest "
                          "visible use, not necessarily the origin.",
                          people=week_users[:6] + ([t.first_author] if t.first_author not in week_users else []),
                          messages=[t.first_message]))
    return facts


ANNIVERSARIES = (26, 52, 104)
ADOPTION_MARKS = (5, 10, 15, 20)


def lore_history(h: History, wk: Week, counts: L.Counts, focal: int) -> list[Fact]:
    """Long-range lore facts: a server expression first observed 26, 52 or 104 weeks ago that is still in use, and
    an expression reaching a round number of people this week. As of the focal week only."""
    facts = []
    for t, by in counts.by_term.items():
        uses_now = by.get(focal, 0)
        if not uses_now:
            continue
        first = min(by)
        age = focal - first
        if age in ANNIVERSARIES or any(len(_people_through(counts, t, focal)) >= m > len(_people_through(
                counts, t, focal - 1)) for m in ADOPTION_MARKS):
            l = L.life(counts, t, focal)
            if l is None or l.specificity < 2 or l.people < 3:
                continue
            at, author, mid = counts.first[t]
            values = {"term": t, "first_observed": at.astimezone(h.tz).strftime("%Y-%m-%d"),
                      "first_observed_by": h.names.get(author, "someone"), "weeks_since_first": age,
                      "uses_ever": l.total, "people_ever": l.people, "uses_this_week": uses_now,
                      "peak_week": str(counts.periods[l.peak_period]), "peak_week_uses": l.peak_uses}
            key = f"lore_age:{t}:{age}" if age in ANNIVERSARIES else f"lore_people:{t}:{l.people}"
            facts.append(Fact(key, "lore_history", values, min(1.0, 0.35 + L.score(l) / 400),
                              "First observed use and adoption as of this week (anniversaries at 26, 52 and 104 "
                              "weeks; adoption marks at 5, 10, 15 and 20 people). First observed is not necessarily "
                              "the origin.", people=[author], messages=[mid]))
    return sorted(facts, key=lambda f: -f.interest)[:6]


def _people_through(counts: L.Counts, term: str, k: int) -> set[int]:
    return {a for p, s in counts.people[term].items() if p <= k for a in s}


def year_ago(h: History, wk: Week, counts: L.Counts, focal_of) -> list[Fact]:
    then = wk.shifted(-52)
    ms = h.between(then.start, then.end)
    if len(ms) < 50:
        return []
    k = focal_of(then)
    terms = [t for t in L.rising(counts, k, limit=50) if t.specificity >= 2 and t.surprise >= 3][:3] if k is not None else []
    top = max(ms, key=lambda m: (len({u for u, _ in h.reactions.get(m.id, [])}), -m.id))
    return [Fact("year_ago", "year_ago", {"week_of": then.start.strftime("%Y-%m-%d"), "messages_then": len(ms),
                 "people_then": len({m.author for m in ms}), "rising_terms_then": [t.term for t in terms]}, 0.5,
                 "The same ISO week one year earlier: volume, people and that week's rising server terms. Evidence is "
                 "only messages from that week (a rising term's first use can be older).",
                 people=[top.author], messages=[top.id] + [t.first_message for t in terms if t.first_message in
                                                           {m.id for m in ms}])]


@dataclass
class Incident:
    """A conversation, or a level-1 subtopic of a large one, active in the week: the unit of 'what happened'."""
    key: str
    conversation: int
    subtopic: int | None
    title: str | None
    description: str | None
    channel: str
    members: list[int]                       # message ids inside the week
    people: list[int]
    features: dict
    related: list[tuple[str, int, str]]      # (kind, conversation, start date) of earlier related conversations


async def incidents(conn: psycopg.AsyncConnection, h: History, wk: Week) -> list[Incident]:
    rows = await (await conn.execute(
        "SELECT a.message_id, a.conversation_id, c.title, c.description FROM analysis.assignments a"
        " JOIN analysis.conversations c ON c.id = a.conversation_id AND c.status = 'active'"
        " WHERE a.message_id = ANY(%s)", ([m.id for m in h.between(wk.start, wk.end)],))).fetchall()
    by_conv: dict[int, list[int]] = defaultdict(list)
    text: dict[int, tuple] = {}
    for mid, cid, title, desc in rows:
        by_conv[cid].append(mid)
        text[cid] = (title, desc)
    sizes = dict(await (await conn.execute(
        "SELECT conversation_id, count(*) FROM analysis.assignments WHERE conversation_id = ANY(%s) GROUP BY 1",
        (list(by_conv),))).fetchall())
    big = [c for c in by_conv if sizes.get(c, 0) >= BIG]
    subs: dict[int, list[tuple[int, str | None, list[int]]]] = defaultdict(list)
    if big:
        for sid, cid, title, mids in await (await conn.execute(
                "SELECT s.id, s.conversation_id, s.title, array_agg(sm.message_id) FROM analysis.subtopics s"
                " JOIN analysis.subtopic_members sm ON sm.subtopic_id = s.id"
                " WHERE s.conversation_id = ANY(%s) AND s.level = 1 GROUP BY s.id", (big,))).fetchall():
            subs[cid].append((sid, title, mids))
    related: dict[int, list] = defaultdict(list)
    for a, b, kind, start in await (await conn.execute(
            "SELECT r.a_id, r.b_id, r.kind, (SELECT min(m.created_at) FROM analysis.assignments x JOIN v_messages m"
            " ON m.id = x.message_id WHERE x.conversation_id = r.a_id) FROM analysis.relations r"
            " WHERE r.b_id = ANY(%s) AND r.kind IN ('continues', 'references', 'recurring_topic')",
            (list(by_conv),))).fetchall():
        if start is not None and start < wk.start - timedelta(days=7):
            related[b].append((kind, a, start.astimezone(h.tz).strftime("%Y-%m-%d")))
    out = []
    for cid, mids in by_conv.items():
        units = [(f"sub:{sid}", sid, title or text[cid][0], None, sorted(set(mids) & set(smids)))
                 for sid, title, smids in subs.get(cid, [])] if cid in big else []
        if not units:
            units = [(f"conv:{cid}", None, text[cid][0], text[cid][1], sorted(mids))]
        for key, sid, title, desc, ms in units:
            if len(ms) < INCIDENT_MIN:
                continue
            msgs = [h.by_id[i] for i in ms if i in h.by_id]
            out.append(Incident(key, cid, sid, title, desc, h.channel_name(msgs[0].channel), ms,
                                sorted({m.author for m in msgs}), features(h, msgs, sizes.get(cid, len(ms))),
                                related.get(cid, [])))
    return out


def features(h: History, msgs: list[Msg], conversation_size: int) -> dict:
    """Signals for selection, all cheap and inspectable."""
    reactors = [len({u for u, _ in h.reactions.get(m.id, [])}) for m in msgs]
    ids = {m.id for m in msgs}
    return {"messages": len(msgs), "people": len({m.author for m in msgs}), "conversation_size": conversation_size,
            "span_hours": round((msgs[-1].at - msgs[0].at).total_seconds() / 3600, 1),
            "reactions": sum(reactors), "max_reactors": max(reactors, default=0),
            "replies_inside": sum(1 for m in msgs if m.reply_to in ids),
            "laugh_rate": round(sum(1 for m in msgs if LAUGH.search(m.text)) / len(msgs), 3),
            "media_share": round(sum(m.media for m in msgs) / len(msgs), 3),
            "mean_words": round(sum(len(m.text.split()) for m in msgs) / len(msgs), 1)}


def excerpt(h: History, inc: Incident, n: int = EXCERPT) -> list[Msg]:
    """Up to n member messages, in time order: the most-reacted and most-replied-to, then the opening, so a reader
    sees both the highlights and how it started."""
    msgs = [h.by_id[i] for i in inc.members if i in h.by_id]
    replied = Counter(m.reply_to for m in msgs if m.reply_to)
    score = {m.id: 3 * len({u for u, _ in h.reactions.get(m.id, [])}) + 2 * replied.get(m.id, 0) for m in msgs}
    keep = set(sorted(score, key=lambda i: (-score[i], i))[: n // 2]) | {m.id for m in msgs[: n // 2]}
    return [m for m in msgs if m.id in keep][:n]


def weekly(h: History, wk: Week, counts: L.Counts, focal: int, focal_of) -> list[Fact]:
    return [*volume(h, wk), *clock(h, wk), *people(h, wk), *reactions(h, wk), *pairs(h, wk), *milestones(h, wk),
            *lore_facts(h, wk, counts, focal), *lore_history(h, wk, counts, focal), *year_ago(h, wk, counts, focal_of)]
