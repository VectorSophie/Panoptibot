# Evaluation

What has been measured, on what, and how well it works. Each section links to the experiment that holds the
method, configuration and full results. Model judgements are reported as model judgements; none stands in for a
human review.

## Conversations

Measured on the Ubuntu IRC disentanglement benchmark (Kummerfeld et al. 2019, test set, 5,000 annotated messages),
because the server has no gold labels yet. Exact conversation match, F1:

| method | EM F1 | GPU time |
|---|---|---|
| Qwen4-35B-A3B, thinking (production) | 56.6 | 33 min |
| Qwen4, thinking, with retrieved history | 60.5 | 81 min |
| GLM-5.3-Flash, both GPUs | 47.5 | 66 min |

Production must keep a pooled EM F1 of at least 55.6 on IRC before a change ships (`experiments/disentangle/
prod_check.py irc`). On the server, a blind labelling set of about 120 messages is prepared and waiting for
labels. The coherence audit's proposed splits were examined by hand and by a second judge
([audit probe](../experiments/audit_probe/README.md)); most "conversations" it wanted to split were long single
sessions drifting between topics, which is why large conversations are shown by their subtopics.
[Disentanglement spike](../experiments/disentangle/README.md).

When older history is added in stages, the seam between processing lanes is checked: across a cut, a message
replying more than a day later is far more likely to land in a new conversation than one replying within the day
([stage 1 seams](../experiments/stage1_seams/seams.py)).

## Recall

A known-item benchmark: synthetic queries written by the local model for real conversations (gist, a quoted
fragment, who and when, and event queries), plus two real questions. Share of queries whose conversation
is in the top 4, over the whole archive:

| pipeline | event | gist | who and when | fragment |
|---|---|---|---|---|
| search order | .13 | .55 | .33 | .98 |
| Qwen4 rerank of the top 30 (production, when free) | .26 | .85 | .60 | .95 |
| gte-multilingual-reranker over 100 | .33 | .85 | .68 | 1.0 |
| gte over 100, then Qwen4 on its top 30 | .50 | .95 | .78 | .98 |

Most misses are candidates the search never returns, and that gets worse as the archive grows; a small reranker
over a wider pool holds up better. [Recall evaluation](../experiments/recall_eval/README.md).

gte went into production on 2026-12-31 as the first stage, on the GPU host's CPU (every GPU there is reserved
through gpuq, so a service holding GPU memory outside it would bypass the queue). Measured through the bot's
client against a test instance of the service, with the large model unloaded, the whole archive and two queries
at once:

| set | n | top 4 before | top 4 after | MRR before | MRR after | seconds p50 / p90 |
|---|---|---|---|---|---|---|
| fragment | 40 | .98 | 1.0 | .93 | 1.0 | 4.2 / 6.5 |
| gist | 40 | .53 | .78 | .47 | .71 | 4.5 / 6.1 |
| who and when | 40 | .28 | .63 | .23 | .55 | 4.2 / 6.0 |
| event | 46 | .11 | .24 | .07 | .16 | 5.6 / 6.9 |

With the large model loaded and marking gte's top 30, every query was reranked:

| set | n | top 4 after | MRR after | seconds p50 / p90 |
|---|---|---|---|---|
| fragment | 40 | 1.0 | 1.0 | 5.9 / 8.3 |
| gist | 40 | .85 | .77 | 6.5 / 8.5 |
| who and when | 40 | .70 | .63 | 5.9 / 7.5 |
| event | 46 | .30 | .29 | 7.1 / 8.8 |

The two real questions moved from ranks 4 and 40 to 2 and 1 (gte alone: 3 and 40). In the gte-only run, 2 of the
168 queries ran out the 20-second budget and kept the search order. One of the two real questions failed
the gte stage: two threads importing transformers at once on a fresh service, since fixed and rechecked. Reading
the passages for 80 conversations one by one took about 10 s; one query for all of them takes 0.6 s. gte itself
takes about 3 s warm for 80 candidates at 32 CPU threads (median passage 170 tokens), plus 2.6 s to load, and the
service process holds about 6 GB of RAM while it is loaded.

## The screen

- Regression tests rebuild, from the screen's prompts and answers alone, the set of messages that may be quoted,
  and fail if an excluded message reaches any later prompt. Both defects found on 2026-12-30 (excluded line numbers
  applied to the wrong lines, and descriptions carrying excluded material to the writer) make them fail
  (`tests/test_observer_screen_audit.py`).
- Repeating the screen at temperature 0.7 shows where it is unsure. Under the dissent rule, a repeat naming a severe
  category excludes; across the rebuilt weeks that took out a handful of items and some lines in a few dozen more
  per week.
- How often the screen keeps out harmless material is unknown until the admins review its decisions.

## Claims in generated text

On synthetic cases (`experiments/claim_check`), the local model without thinking caught every planted error in
attribution, numbers, order and cause. On 26 harder cases, checking whole sentences missed a false claim sitting
next to a true one; checking each clause separately caught 12 of 13 unsupported claims with 2 false alarms in 13,
and the Observer now grounds each clause. These are invented cases, not evidence of production reliability.
[Claim check](../experiments/claim_check/README.md).

## Choosing what goes in

The Observer chooses a conversation when the model prefers it to the admins' reference examples in both orders.
Run twice, the choice agreed with itself poorly (Jaccard 0.0 to 0.4 per week); averaging the model's answer
probabilities is stable but prefers most candidates. The rule's strictness comes from requiring two close calls to
agree. A margin calibrated on the admins' marks is the candidate replacement.
[Observer publication experiment](../experiments/observer_wrapped/README.md).

## Discoveries

Four families were rerun on shuffled copies of the archive to see how many findings chance alone produces. Reply
habits, rituals and reaction habits find several times more than chance; records happen in shuffled data too, so
a record is a milestone, not evidence of anything. "Spread by exposure" fell from thousands of expressions to one
once compared with common words: people active where an expression circulates are simply more active.
[Discoveries](../experiments/discoveries/README.md).

## Not measured yet

- Conversation assignment on the server itself (the blind labels).
- The screen's false-positive and false-negative rates against human review.
- Whether readers enjoy the Observer and Wrapped: only the admins' marks can tell.
