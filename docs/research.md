# Research

What is being explored, what did not work, and what is open. Experiments live in `experiments/`, each with its own
README; nothing there is imported by the bot. Private material from experiments stays on the GPU host.

## How the models are used

Seven problems, kept apart because their objectives and supervision differ:

| problem | decides | now | supervision available |
|---|---|---|---|
| conversation assignment | which conversation a message belongs to | Qwen4, prompted | IRC gold; server labels prepared |
| semantic similarity | what a text is about, for search and subtopics | Qwen3-Embedding-4B | known-item queries |
| sensitivity | whether material may be published | Qwen4 screen, prompted | the admins' review of screen decisions, once it exists |
| editorial interest | what is worth a reader's time | comparison with the admins' examples | the review marks |
| historical significance | what mattered in hindsight | Chronicle evidence counts | later references and adoption |
| personal relevance | what a member would want to catch up on | nothing (Catch-up is off) | engagement |
| cultural importance | which expressions are the server's own | lore statistics | counts need none |

Training on derived labels is allowed per model since 2026-12-31: weights stay on the GPU host, are never shared,
and are retrained on a schedule so that deleted messages and opted-out members drop out. Nothing has been trained
on the server's messages yet; the first candidate, a sensitivity classifier, waits for the admins' review of screen
decisions to use as labels.

## Explored

- **Conversation disentanglement** ([spike](../experiments/disentangle/README.md)). Learned pairwise rankers,
  rerankers and local language models on IRC, then on server samples. A prompted Qwen4 with conversation memory won
  and is in production; the ranker helps only on reply links.
- **The coherence audit** ([audit probe](../experiments/audit_probe/README.md)). Why the audit wanted to split so
  many conversations, and a judge that reads them in context. Led to subtopics as the way to show large
  conversations.
- **Writing style** ([observer_style](../experiments/observer_style/README.md)). Six alternative voices for the
  Observer under a blind comparison. The admins approved none: the problem was the structure (one retold section
  per item), not the voice.
- **Publication structure** ([observer_wrapped](../experiments/observer_wrapped/README.md)). Cards instead of
  sections: find the one observation worth sharing before writing anything, show members' exchanges as they were,
  caption facts from their values. The admins chose the minimal version; it is the Observer's default.
- **Recall** ([recall_eval](../experiments/recall_eval/README.md)). Filters parsed from the question, reranking by
  the local model (deployed), and two small rerankers for a wider candidate pool (proposed).
- **Claim checking** ([claim_check](../experiments/claim_check/README.md)). Clause-level grounding of generated
  sentences.
- **Discoveries** ([discoveries](../experiments/discoveries/README.md)). Statistical, graph and temporal families
  with explicit evidence, checked against shuffled archives.
- **2026 Wrapped** ([wrapped_2026](../experiments/wrapped_2026/README.md)). The year edition, built from the
  existing pieces.

## Did not work

- Spread by exposure: almost every apparent adoption was explained by general activity.
- Prompted style changes for the Observer's prose.
- GLM-5.3 as the assigner: it fragments conversations and needs both GPUs.
- Fusing a small reranker with the production order: worse than either alone.
- The Observer's strict pairwise choice: mostly noise between runs.

## Open questions

- Training on derived labels: allowed or not, and for which models.
- A calibrated selection margin for the Observer, learned from the admins' marks.
- Significance in hindsight for the Chronicle, with strict temporal splits so the future does not leak in.
- Meaning change of expressions, from contextual embeddings of their uses per period.
- Links between distant conversations, which wait for more of the history to be reconstructed.
- A time capsule: planned, not designed.
