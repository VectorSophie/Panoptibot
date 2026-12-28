# Audit probe (bounded experiment, 2026-12-28)

Question: when the weekly coherence audit calls a large conversation over-merged and proposes splits, is it finding
separate conversations, or topic changes inside one continuous sitting? Runs on the GPU host against the production
graph with private outputs; prints counts only; imports runtime code (never the reverse).

```bash
cd <checkout> && export ANALYSIS_ENV_FILE=.env.analysis AUDIT_PROBE_DIR=<private dir>
.venv/bin/python experiments/audit_probe/run.py measure   # structure of every proposed split, no model
.venv/bin/python experiments/audit_probe/run.py judge     # the audit prompt on three sets, two presentations
.venv/bin/python experiments/audit_probe/run.py report    # private HTML of representative cases
```

## How the audit draws a boundary

`analysis/audit.py` takes a conversation's level-0 subtopics, which are Leiden clusters over explicit replies and
semantic nearest neighbours (`analysis/derive.py`), so they interleave in time. For each pair of consecutive
subtopics (ordered by first message) it shows the judge the last 8 messages of the first before the second begins
and the first 8 of the second. The prompt says other messages "may have been posted in between and are not shown",
and no reply links are given. A "separate" answer proposes moving the whole second subtopic out.

## Structure of the 142 proposed splits (measure)

| measure | value |
|---|---|
| proposals, conversations | 142 in 39 |
| conversation size, median | 220 messages |
| moved set, median | 17 messages |
| moved sets that are contiguous in time (at most 2 switches) | 1 of 142 |
| switches between kept and moved messages, median | 28 |
| explicit replies crossing the proposed boundary, median | 3 (of 58 inside the conversation) |
| proposals cutting at least 1 / at least 3 explicit replies | 124 / 83 |
| gap before the first moved message, median | 10 seconds |
| boundaries at a silence of 30 minutes or more | 9 |
| share of the moved set's authors also in the rest, median | 1.00 |
| share of kept messages inside the moved set's time span, median | 0.76 |
| audited conversations that are one sitting (no 30-minute silence) | 15 of 39; median span 2.9 hours |

## Judge experiment

Model: Qwen4-35B-A3B through llama-swap, thinking off, temperature 0 (the audit used GLM-5.3-Flash, which needs
both GPUs; one was busy with another user's work, so this compares presentations within one model). Seed 20261228.
1,034 calls, 0 failures, 1,231 LLM-seconds.

Sets: `proposed`, every boundary the audit's protocol draws in the conversations it audited for coherence (397, more than
the 142 that became proposals because GLM answered differently and subtopics have since been rebuilt); `separate`,
60 pairs of consecutive conversations in one channel at least 6 hours apart (should be separate); `sitting`, 60
conversations of 40 to 149 messages with no silence over 20 minutes, cut at the midpoint (should be one).

Presentations: `original`, the audit's excerpts and prompt; `contiguous`, the 16 messages before and the 16 from
the boundary in order, with reply links by number, and the prompt's "not shown" sentence replaced by "nothing was
posted in between".

| set | n | original: separate | contiguous: separate |
|---|---|---|---|
| separate (control) | 60 | 58 | 60 |
| sitting (control) | 60 | 3 | 4 |
| proposed | 397 | 235 | 20 |
| proposed, crossing replies >= 1 | 334 | 201 | 17 |
| proposed, no crossing reply | 63 | 34 | 3 |

216 of the 235 boundaries called separate in the audit's presentation are not separate when the same model sees the
messages around them in order. Both presentations pass both controls, so the difference is not a weaker judge: the
audit's excerpts select a topic change (the next semantic cluster) and hide the interleaved messages that connect
it, and the prompt invites the judge to assume a gap.

## Limits

- One model, not the audit's. The controls show it judges both presentations sensibly; GLM was not re-run.
- Model judgments, not human labels. The private cases page (`cases.html`) is there so an admin can check a few.
- 20 contiguous "separate" answers remain, about the sitting control's rate (4 of 60); they were not inspected.

## Recommendations

1. Do not accept the 142 split proposals, in bulk or one by one, on the audit's word. They move interleaved
   topical clusters out of continuous sittings, cutting explicit replies.
2. Change the audit's presentation before it runs again on large conversations: the contiguous window with reply
   links passed both controls here. Until then, mark the 142 proposals obsolete or leave them proposed, and keep
   coherence audits off backfilled history (see the expansion plan).
3. Ask a different question of large conversations. Topic changes inside one sitting are real and worth knowing;
   they are subtopics, not separate conversations. The audit's useful job is to find sittings that were glued
   together across a real break (the 9 proposals at a 30-minute silence are the place to look).

## Overlapping structures (a recommendation, not a redesign)

The graph has one partition (each message in one conversation) and a hierarchy inside it (subtopics). The probe
shows that much of the trouble comes from asking that one partition to mean several things. Five structures, each
with its own evidence, can overlap without the partition changing:

| structure | what it is | evidence | how it is made | exists today |
|---|---|---|---|---|
| sitting | an unbroken stretch of activity in one channel | timestamps only | deterministic: split at a silence (for example 30 minutes) | no (computed ad hoc in this probe) |
| conversation | an exchange people are having with each other | replies, addressing, continuity | the assigner (LLM, one message at a time) | yes, the partition |
| subtopic | what a stretch of a conversation is about | semantic similarity and replies | Leiden clusters inside a conversation; may interleave | yes |
| historical thread | a matter that recurs across conversations over days or months | judged relations, cross-conversation replies | paths and components over `analysis.relations` | partly (relations exist; threads are not assembled) |
| event | something that happened, as the Chronicle tells it | any of the above plus significance | a derived product with its own evidence and snapshot | partly (Chronicle events are conversations or expression births) |

A sitting can hold several conversations and a conversation can span sittings; a subtopic belongs to one
conversation; a thread links conversations; an event points at whichever of these supports it. None needs a
change to the partition. The cheapest useful step is the sitting layer: deterministic, no model, and it gives
the audit, the Observer (which presents large conversations by subtopic) and the Chronicle a unit that matches
how people experience a chat. Threads would follow from relations once the history is larger.
