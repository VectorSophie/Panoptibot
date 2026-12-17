"""Conversation assignment (spec 2, sections 6.2 and 6.3): the spike's DLA+SC assigner (Takada & Mori 2026, as run
in experiments/disentangle/llm_dla.py) rewritten for production.

Each target message, in order within its container, joins one candidate conversation or starts a new one:
- candidates: conversations with a member among the previous W_PREV messages, each shown with its last
  MAX_PER_DIALOGUE messages, plus W_SUBS subsequent messages for reference only;
- earlier dialogues (conversation memory): the conversation of an explicit reply parent outside the window, and the
  top conversations by participation and by recency among those active in the last MEMORY_DAYS days. They are
  rendered like recent dialogues with neutral wording, which the oracle diagnosis measured as better than the
  as-run rendering.
The model's thinking is discarded; a reason of at most 160 characters is kept. Pure logic: no database access.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

W_PREV, W_SUBS, MAX_PER_DIALOGUE = 40, 5, 30
MEMORY_DAYS = 7
MEMORY_PARTICIPANT_K, MEMORY_RECENCY_K = 1, 1
RETRIES = 5
REASON_MAX = 160
MESSAGE_MAX = 2000
THINK_MAX_TOKENS = 4096

# Verbatim from the spike (llm_dla.py), which reached EM F1 56.6 on the IRC test set.
INSTRUCTION = """# Instruction
You are given a multi-user chat with each line labeled with an index number, timestamp, speaker's name, and text message for an utterance. Your task is to identify to which previous dialogue the target utterance is responding. Assign the target utterance to exactly one existing dialogue from candidate dialogue IDs, or determine it starts a new dialogue. Note that the utterance is more likely to be responding to a nearby one. Subsequent utterances are provided only as reference information - never select the id from Subsequent utterances.

# Rule
chat contains system messages that are fundamentally different from user-generated messages. The following rule should be followed when handling these messages.

## Definition of system message
- "speaker" is "system_message".
- "message" starts with "===".

## How to assign
Most system messages have no response relationship to other utterances. Generally, you should set "is_new_dialogue" to true.
"""
# The oracle diagnosis's neutral wording (oracle.py NEUTRAL), with earlier dialogues rendered in full.
EARLIER = """
## Earlier dialogues
Earlier dialogues are older conversations that may still be going on. Treat them exactly like the previous dialogues.
"""
OUTPUT = """# Output
Return a JSON object:
- "is_new_dialogue": true if the target starts a new dialogue.
- "dialogue_id": if is_new_dialogue is false, the ID of the selected candidate dialogue.
- "reason": one short sentence.
"""
RETRY_WARNING = ("\n\nWARNING: your previous answer was invalid. Return valid JSON and choose a dialogue_id from the "
                 "candidate list.")
SCHEMA = {"type": "object", "properties": {"is_new_dialogue": {"type": "boolean"}, "dialogue_id": {"type": "string"},
                                           "reason": {"type": "string"}},
          "required": ["is_new_dialogue", "dialogue_id", "reason"]}
PROMPT_SHA = hashlib.sha256((INSTRUCTION + EARLIER + OUTPUT + RETRY_WARNING + json.dumps(SCHEMA)).encode()).hexdigest()[:16]

# The spike's ambient rule (graph.py): reaction-like, very short or attachment-only messages that start nothing.
AMBIENT = re.compile(r"^\W*(ㅋ+|ㅎ+|ㅠ+|ㅜ+|lol+|lmao+|haha+|xd+|ok+|k|ㅇㅇ|ㄹㅇ|ㄷㄷ+|\?+|!+)?\W*$", re.I)


@dataclass(frozen=True, slots=True)
class Msg:
    id: int
    container_id: int
    author_id: int
    author_name: str
    at: datetime
    text: str
    has_media: bool = False
    reply_to_id: int | None = None
    mention_ids: tuple[int, ...] = ()
    system: bool = False


def is_ambient(m: Msg) -> bool:
    t = m.text.strip()
    return (not t and m.has_media) or len(t) <= 2 or bool(AMBIENT.match(t))


ConvKey = int  # a database conversation id, or a negative run-local key for a conversation not yet written


@dataclass(slots=True)
class State:
    """What the assigner knows about one container: recent messages and the conversations they belong to."""
    recent: list[Msg] = field(default_factory=list)               # the last W_PREV assigned messages, in order
    members: dict[ConvKey, list[Msg]] = field(default_factory=dict)  # last MAX_PER_DIALOGUE members, in order
    seen: dict[ConvKey, dict[int, datetime]] = field(default_factory=dict)  # author id -> latest message time
    conv_of: dict[int, ConvKey] = field(default_factory=dict)
    ambient_seed: dict[ConvKey, int] = field(default_factory=dict)  # conversations whose only member is ambient
    pinned: dict[int, ConvKey] = field(default_factory=dict)     # message id -> conversation fixed by a correction
    next_temp: int = -1

    def last_active(self, key: ConvKey) -> datetime:
        return self.members[key][-1].at

    def add(self, m: Msg, key: ConvKey, *, recent: bool = True) -> None:
        ms = self.members.setdefault(key, [])
        ms.append(m)
        ms.sort(key=lambda x: (x.at, x.id))
        del ms[:-MAX_PER_DIALOGUE]
        authors = self.seen.setdefault(key, {})
        authors[m.author_id] = max(authors.get(m.author_id, m.at), m.at)
        self.conv_of[m.id] = key
        if recent:
            self.recent.append(m)
            del self.recent[:-W_PREV]

    def new_key(self) -> ConvKey:
        key, self.next_temp = self.next_temp, self.next_temp - 1
        return key

    def rename(self, old: ConvKey, new: ConvKey) -> None:
        for d in (self.members, self.seen, self.ambient_seed):
            if old in d:
                d[new] = d.pop(old)
        for mid, key in self.conv_of.items():
            if key == old:
                self.conv_of[mid] = new
        for mid, key in self.pinned.items():
            if key == old:
                self.pinned[mid] = new


@dataclass(slots=True)
class Decision:
    message_id: int
    conversation: ConvKey
    decision: str                      # join | new | ambient
    flags: list[str]
    reason: str
    evidence: dict[str, Any]
    seed_no_longer_ambient: int | None = None  # message id whose decision changes from ambient to new


class JsonModel(Protocol):
    async def json(self, prompt: str, schema: dict, *, think: bool, max_tokens: int,
                   temperature: float = 0.0) -> dict | None: ...


def memory(state: State, target: Msg, window: set[ConvKey], *, k_participant: int = MEMORY_PARTICIPANT_K,
           k_recency: int = MEMORY_RECENCY_K, days: int = MEMORY_DAYS) -> list[tuple[ConvKey, list[str]]]:
    """Earlier-dialogue candidates with the generators that proposed them: the reply parent's conversation (any age),
    then the top participant and recency candidates among conversations active in the last `days` days."""
    out: dict[ConvKey, list[str]] = {}
    parent = state.conv_of.get(target.reply_to_id) if target.reply_to_id is not None else None
    if parent is not None and parent not in window:
        out[parent] = ["reply"]
    horizon = target.at - timedelta(days=days)
    pool = [k for k in state.members if k not in window and horizon <= state.last_active(k) <= target.at]
    by_participation = sorted((k for k in pool if target.author_id in state.seen.get(k, {})),
                              key=lambda k: (state.seen[k][target.author_id], k), reverse=True)
    by_recency = sorted(pool, key=lambda k: (state.last_active(k), k), reverse=True)
    for name, ranked, k in (("participant", by_participation, k_participant), ("recency", by_recency, k_recency)):
        for key in ranked[:k]:
            out.setdefault(key, []).append(name)
    return list(out.items())


def _utterance(m: Msg, local: dict[int, int], names: dict[int, str]) -> dict[str, Any]:
    text = m.text if m.text else ("[attachment]" if m.has_media else "")
    u: dict[str, Any] = {
        "utterance_id": local[m.id], "timestamp": m.at.strftime("%Y-%m-%dT%H:%M:%S"),
        "speaker": "system_message" if m.system else m.author_name,
        "message": ("=== " + text) if m.system else text[:MESSAGE_MAX],
    }
    if m.reply_to_id is not None and m.reply_to_id in local:
        u["replies_to_utterance_id"] = local[m.reply_to_id]
    if m.mention_ids:
        u["mentions"] = [names.get(a, "someone") for a in m.mention_ids]
    return u


def build_prompt(state: State, target: Msg, subsequent: list[Msg], names: dict[int, str],
                 earlier: list[tuple[ConvKey, list[str]]], parent: Msg | None = None
                 ) -> tuple[str, dict[str, ConvKey], list[ConvKey]]:
    """Returns the prompt, the dialogue labels it offers (label -> conversation) and the window candidates.
    `parent` is the explicit reply parent; it stays visible in its dialogue even when older than the last
    MAX_PER_DIALOGUE members (it replaces the oldest shown one, as in the oracle diagnosis)."""
    window = sorted({state.conv_of[m.id] for m in state.recent if m.id in state.conv_of},
                    key=lambda k: (state.members[k][0].at, k))
    shown_earlier = [k for k, _ in earlier]
    rendered = {k: list(state.members[k]) for k in window + shown_earlier}
    parent_key = state.conv_of.get(parent.id) if parent is not None else None
    if parent is not None and parent_key in rendered and parent not in rendered[parent_key]:
        rendered[parent_key] = [parent] + rendered[parent_key][1:]
    shown: dict[int, Msg] = {m.id: m for ms in rendered.values() for m in ms}
    shown[target.id] = target
    for m in subsequent:
        shown[m.id] = m
    local = {mid: n for n, mid in enumerate(sorted(shown, key=lambda i: (shown[i].at, i)), start=1)}

    def dialogue(k: ConvKey) -> dict[str, Any]:
        ms = rendered[k]
        return {"dialogue_id": str(local[ms[0].id]),
                "participants": sorted({names.get(a, "someone") for a in state.seen[k]}),
                "time_difference_from_target_seconds": float((target.at - ms[-1].at).total_seconds()),
                "utterances": [_utterance(m, local, names) for m in ms]}

    recent_d = [dialogue(k) for k in window]
    earlier_d = [dialogue(k) for k in shown_earlier]
    labels = {d["dialogue_id"]: k for d, k in zip(recent_d + earlier_d, window + shown_earlier)}
    tgt = json.dumps(_utterance(target, local, names), ensure_ascii=False, indent=1)
    subs = [_utterance(m, local, names) for m in subsequent]
    body = (f"{INSTRUCTION}{EARLIER if earlier_d else ''}\n# Chat data\n\n## Candidate dialogue IDs\n"
            + "\n".join(labels) + "\n\n## Previous dialogues\n" + json.dumps(recent_d, ensure_ascii=False, indent=1)
            + ("\n\n## Earlier dialogues\n" + json.dumps(earlier_d, ensure_ascii=False, indent=1) if earlier_d else "")
            + f"\n\n## Target utterance\n{tgt}\n\n## Subsequent utterances\n" + json.dumps(subs, ensure_ascii=False, indent=1)
            + f"\n\n{OUTPUT}\n# Confirm\nYou assign this target utterance.\n{tgt}")
    return body, labels, window


async def assign(model: JsonModel, state: State, target: Msg, subsequent: list[Msg], names: dict[int, str],
                 parent: Msg | None = None) -> Decision:
    """Decide the target's conversation and record it in `state`. A message pinned by a correction keeps its
    conversation without a model call."""
    if target.id in state.pinned:
        key = state.pinned[target.id]
        state.add(target, key)
        return Decision(target.id, key, "join", [], "", {"pinned": True})
    window_keys = {state.conv_of[m.id] for m in state.recent if m.id in state.conv_of}
    earlier = memory(state, target, window_keys)
    prompt, labels, window = build_prompt(state, target, subsequent, names, earlier, parent)
    choice: ConvKey | None = None
    reason, retries, valid = "", 0, False
    extra = ""
    for _ in range(RETRIES):
        out = await model.json(prompt + extra, SCHEMA, think=True, max_tokens=THINK_MAX_TOKENS)
        if out is not None and isinstance(out.get("is_new_dialogue"), bool):
            if out["is_new_dialogue"] or not labels:
                valid = True
            elif str(out.get("dialogue_id")) in labels:
                choice, valid = labels[str(out["dialogue_id"])], True
            if valid:
                reason = str(out.get("reason", ""))[:REASON_MAX]
                break
        retries += 1
        extra = RETRY_WARNING
    flags = ["schema_retry"] if retries else []
    seed_flip = None
    if choice is None:
        key = state.new_key()
        decision = "ambient" if is_ambient(target) else "new"
    else:
        key, decision = choice, "join"
        seed_flip = state.ambient_seed.pop(key, None)
    parent_key = state.conv_of.get(target.reply_to_id) if target.reply_to_id is not None else None
    if parent_key is not None and parent_key != key:
        flags.append("reply_elsewhere")
    evidence = {
        "window": window,
        "earlier": [{"conversation": k, "via": via} for k, via in earlier],
        "reply_parent": target.reply_to_id,
        "reply_parent_conversation": parent_key,
        "historical": choice is not None and choice not in window_keys,
        "retries": retries,
        "valid": valid,
    }
    state.add(target, key)
    if decision == "ambient":
        state.ambient_seed[key] = target.id
    return Decision(target.id, key, decision, flags, reason, evidence, seed_flip)
