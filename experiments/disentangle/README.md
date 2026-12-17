# Conversation disentanglement spike

Experimental, not runtime code. This spike asks whether Panoptibot can recover real conversations (non-contiguous,
interleaved, sometimes overlapping) from a channel's message stream well enough to make conversations, not
time-sliced episodes, the base analytical unit. Nothing here is imported by `panoptibot/`.

This file is the single living record of the spike: setup, methods, results and decisions. Results are only those
actually measured; anything not yet run says so.

## Privacy

- Discord content stays on the bot host and the GPU host. It is read through the `panoptibot_ml` role and the
  `v_messages`/`v_members` views only, and written only under the lab's `private/` directory (mode 0700, files 0600).
- No external inference APIs. LLMs are local (llama-swap on the GPU host). Scripts print counts and metrics,
  never message text.
- Nothing is trained or fine-tuned on Discord content. The learned ranker, the learned candidate combination and
  every threshold are fitted on the Ubuntu IRC benchmark (CC-BY-4.0) and applied unchanged to Discord. The coherence
  judges are validated on IRC gold.
- `report.html`, `representations.json`, labels and scores contain real messages and never leave `private/`.

## Layout

| file | role |
|---|---|
| `data.py` | IRC benchmark loader; Discord sample fetch (counts only) |
| `metrics.py` | link P/R/F, VI with merge/split components, 1-1, ARI, exact match, interrupted kept, singletons |
| `encode.py` | GPU: message embeddings, reranker pair scores (two instructions) |
| `linkmodel.py` | structural controls, topical baseline, learned pairwise ranker, reranker stage |
| `llm_dla.py` | local LLM DLA+SC (Takada & Mori 2026) |
| `graph.py` | conversation graph and derived layers; ranker+LLM ensemble evaluation |
| `titles.py` | titles, grounded descriptions, subtopic titles, topic probes (local LLM) |
| `retrieval.py` | message-level historical candidates for retrieval-augmented DLA (embedding + reranker) |
| `convmem.py` | conversational memory retrieval study: candidate generators over conversations, learned combination |
| `oracle.py` | long-range assignment probe: recent window vs retrieved vs oracle candidates |
| `analysis.py` | explicit vs implicit links, hidden-reply evaluation, sessions, size vs purity, splitting |
| `judge.py` | LLM coherence judge for large conversations, validated on IRC gold |
| `pick_windows.py` | choose Discord sample windows (counts only) |
| `label_windows.py` | choose the blind labelling stretches (counts only) |
| `features.py` | the six downstream views (Recall, Catch-up, Chronicle, Lore Evolution, Culture Atlas, Weekly Observer) |
| `report.py` | private interactive report |
| `annotate.py` | assisted annotation UI (blind and assisted modes) |

## Running (GPU host)

```bash
cd <lab>/code && uv sync
python data.py fetch ../private/samples.txt                     # pinned samples (counts only)
gpuq -G 1 python encode.py embed Qwen/Qwen3-Embedding-4B irc-train irc-dev irc-test discord   # also bge-m3, 0.6B
python linkmodel.py stage1                                     # baselines, rankers, reranker pair files
gpuq -G 1 python encode.py rerank conv ../cache/pairs/<ds>.npz   # and rel, for irc-train/dev/test and discord
python linkmodel.py stage2
python llm_dla.py Qwen4-35B-A3B irc-test                       # also irc-dev, discord; other models by llama-swap name
python graph.py ensemble-eval && python graph.py build && python titles.py && python report.py
python annotate.py --sample sample1 --start 200 --count 120 --annotator <name> --mode blind
```

Set `PB_LAB` (lab root) and `PB_LLM_ENDPOINT` (llama-swap URL) for the host. The LLM endpoint and models are
shared with other work on the GPU host, so the LLM runs respect gpuq.

## Models and configuration of record

| model | revision | serving |
|---|---|---|
| Qwen4-35B-A3B FP8 (`Qwen/Qwen4-35B-A3B-FP8`) | 7e689cc8 | vLLM (`vllm/vllm-openai:qwen4` image), one GPU, NVFP4 KV cache, MTP speculation (3 tokens), prefix caching, served through llama-swap |
| GLM-5.3-Flash NVFP4 (`glm53-spark-tp2` preset) | llama-swap default build | both GPUs, TP2; `GPU_MEMORY_UTILIZATION=0.975` from the judge runs on |
| Qwen3-Embedding-4B / 0.6B, bge-m3 | 5cf2132a / 97b0c614 / 5617a9f6 | transformers, bf16 |
| Qwen3-Reranker-8B | 77d193c7 | transformers, bf16, P(yes) over yes/no logits |

LLM calls use temperature 0 and a JSON schema; DLA+SC prompts are in `llm_dla.py` (40 previous and 5 subsequent
messages, dialogues capped at their last 30 messages, earlier dialogues from retrieval as a separate block), judge
prompts in `judge.py`, title and caption prompts in `titles.py` and `features.py`. Greedy decoding under vLLM
batching is not bit-reproducible (see the Takada subset note). Seeds: the learned ranker and learned candidate
combination use `random_state=0`; validation pair sampling and controls use fixed seeds in `analysis.py` and
`judge.py`. Concurrency per run is `PB_LLM_CONCURRENCY` (3 to 5 here); two runs failed on HTTP 429 or connection
errors from the shared server and were rerun whole (logs kept as `*.failed-*.log` on the GPU host).

## Representation

Messages are the base layer. Everything else is derived and keyed by message:

- activity sessions: silence gaps over 30 minutes. They describe activity, not meaning.
- associations: typed edges. `responds_to` (an explicit reply or mention, or a model link to someone else),
  `same_author_continuation`, `uncertain` (the runner-up candidate is within 0.15 of the chosen one), and
  `bridge` (a second plausible parent in another conversation, which gives overlapping membership).
- conversations: connected components of chosen links. They can be non-contiguous and can span sessions.
- subtopics: multi-resolution Leiden (CPM) inside conversations of 12 or more messages, over reply edges plus
  within-conversation semantic kNN edges.
- episodes: a conversation, or conversations in the same session joined by `related_topic`.
- relations: `continues` (similar content, shared participants, after a session gap) and `related_topic`
  (similar content only). Topical similarity never creates membership.
- standalone and ambient: self-linked messages nobody answered. Very short, reaction-like or attachment-only
  messages are ambient; the rest are kept as meaningful standalone messages.

## Results (2026-12-15)

All IRC numbers are on the Ubuntu IRC test set (Kummerfeld et al. 2019): 10 files, 5,000 annotated messages,
pooled. Metrics were checked two ways. The "previous message" baseline reproduces the paper exactly (link F 35.1,
VI 66.1, 1-1 27.6). The official DSTC8 scorer, run on the Qwen4 predictions, gives the same VI, ARI and exact-match
values as `metrics.py`. VI is scaled (higher is better). "merge" is H(G|P) and grows with false merges; "split" is
H(P|G) and grows with fragmentation. EM is exact conversation match, singletons excluded. "interrupted kept" is the
share of gold conversations that another conversation interrupts and that the method keeps whole.

### Structural controls, topical similarity, learned rankers

| method | link F | VI | merge | split | 1-1 | EM F1 | interrupted kept |
|---|---|---|---|---|---|---|---|
| previous message | 35.1 | 66.1 | 2.877 | 0.011 | 27.6 | 0.0 | 97.4 (everything merged) |
| silence sessions (30 min) | 34.7 | 74.4 | 1.367 | 0.816 | 40.5 | 0.3 | 48.0 |
| explicit addressing only | 40.9 | 74.4 | 0.085 | 2.093 | 36.2 | 5.2 | 10.8 |
| explicit + same-author within 10 min | 56.4 | 85.8 | 0.274 | 0.935 | 60.4 | 19.3 | 36.6 |
| author grouping (Katoch) | 39.8 | 82.1 | 0.624 | 0.896 | 57.0 | 9.3 | 14.1 |
| embedding nearest neighbour (Qwen3-Embedding-4B) | 34.9 | 83.3 | 0.321 | 1.097 | 54.7 | 6.1 | 12.7 |
| learned ranker, structural features | 64.0 | 86.9 | 0.390 | 0.724 | 66.4 | 21.1 | 37.9 |
| + Qwen3-Embedding-4B cosine | 66.6 | 87.9 | 0.336 | 0.697 | 67.4 | 24.7 | 42.2 |
| + Qwen3-Embedding-0.6B cosine | 66.6 | 87.3 | 0.357 | 0.722 | 65.9 | 24.1 | 42.8 |
| + bge-m3 cosine | 65.6 | 87.1 | 0.391 | 0.711 | 66.8 | 23.0 | 39.5 |

Topical similarity alone does not recover conversations (EM F1 6 to 7), which supports the rule that topic never
creates membership. Embeddings add little to structure. The 4B and 0.6B models are tied, and both beat bge-m3.

### Contextual cross-encoder (Qwen3-Reranker-8B, rev 77d193c7) on the ranker's top 8 candidates

| variant (40 train files) | link F | VI | 1-1 | EM F1 |
|---|---|---|---|---|
| top 8, no reranker | 66.7 | 87.9 | 68.6 | 24.5 |
| + reranker, generic relevance instruction | 67.9 | 88.8 | 69.6 | 28.2 |
| + reranker, conversational-relation instruction | 68.7 | 89.3 | 70.5 | 31.0 |
| + both | 68.4 | 89.2 | 70.0 | 31.5 |
| reranker alone (conversation instruction) | 40.0 | 87.3 | 67.9 | 18.0 |

The cross-encoder does pick up conversational relations beyond relevance: the conversation instruction beats the
generic relevance instruction. Alone, it lacks time and turn-taking and is weak. Throughput was 56 pairs/s with
transformers on one GPU, about 2.4 hours for all pair files. Serving it through vLLM would be the fix if it were kept.

### Local LLM disentanglement (DLA+SC) and the ensemble

| run | link F | VI | merge | split | 1-1 | ARI | EM P | EM R | EM F1 | interrupted kept | wall |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Qwen4-35B-A3B, no thinking | 67.5 | 96.5 | 0.08 | 0.22 | 89.1 | 90.4 | 51.7 | 56.3 | 53.9 | 69.6 | 25 min |
| Qwen4-35B-A3B, thinking | 67.5 | 96.7 | 0.09 | 0.19 | 89.7 | 90.1 | 55.1 | 58.3 | 56.6 | 72.2 | 33 min |
| ensemble (thinking LLM + ranker for parents) | 71.6 | 96.7 | | | 89.8 | 90.2 | 55.3 | 58.6 | 56.9 | 71.9 | |
| retrieval-augmented Qwen4, thinking (`--retrieve`) | 68.0 | 97.3 | 0.08 | 0.15 | 91.6 | 91.8 | 59.6 | 61.4 | 60.5 | 77.1 | 81 min |
| retrieval-augmented ensemble | 71.9 | 97.3 | | | 91.6 | 91.8 | 59.8 | 61.7 | 60.7 | 76.8 | |
| GLM-5.3-Flash NVFP4, no thinking (both GPUs) | 67.1 | 95.6 | 0.05 | 0.33 | 85.6 | 85.0 | 45.2 | 50.1 | 47.5 | 55.6 | 66 min |
| ensemble (GLM + ranker, p >= 0.8) | 71.1 | 96.0 | | | 87.5 | 88.2 | 49.4 | 54.4 | 51.7 | | |

GLM-5.3 merges less than Qwen4 but fragments more (split 0.33 vs 0.19, singleton precision 76.5), and it needs
both GPUs. The ensemble repairs part of that fragmentation. Qwen4 with thinking is better on every conversation
metric, at a third of the GPU time.

Published on the same test set: Kummerfeld FF x10 vote link F 73.5, VI 91.5, 1-1 76.0, EM F1 38.0. Struct (best
trained model): VI 94.6, 1-1 84.2, EM F1 51.7. DLA+SC with GPT-4.1: EM F1 47.5. DLA+SC with Gemini 2.5 Pro: VI 97.2,
1-1 90.8, EM F1 61.3. Local Qwen4 is above every trained model on conversation metrics and below Gemini 2.5 Pro.

Runs used temperature 0, 40 previous and 5 subsequent messages, a JSON schema, dialogues capped at their last 30
messages, and one GPU through llama-swap. The 5,400 calls averaged 6.3k prompt tokens.

The ensemble rule: an explicit reply wins. Otherwise a ranker link with p >= 0.95 (threshold tuned on dev) wins.
Otherwise the LLM decides membership and the ranker picks the parent inside that conversation. This keeps the
LLM's partition and adds better reply edges (link F 67.5 to 71.6), plus the runner-up and bridge candidates used
for `uncertain` and overlap.

On Takada & Mori's 500-message dev subset (2005-06-27_12, 2005-08-08_01), Qwen4 without thinking gets VI 93.6,
1-1 85.6, EM F1 46.4. Their best open model, qwen3-32b DLA+SC with sub=5, got VI 94.6, 1-1 86.2, EM F1 46.9, so
this implementation lands where theirs does. Five subsequent messages beat ten (46.4 vs 44.4), as in the paper.
Thinking looked worse on this subset (40.6) but better on the full test set (56.6 vs 53.9); 500 messages is too few
to rank configurations. Greedy decoding is not reproducible under vLLM batching either: the same Qwen4 thinking
configuration scored 46.4 on the subset inside the full dev run and 40.6 when run alone.

Qwen3-32B (FP8, rev aa55da1e, vLLM) did not reproduce the paper's 46.9 on the same subset in this pipeline: 27.3
with thinking, 11.8 without. Qwen4 matches the paper's number there, so the gap is specific to this model under this
setup. Candidate causes, untested: schema-constrained JSON decoding (the paper used free JSON with retries), the
paper's Ollama Q4 build and its thinking behaviour, and the 30-message dialogue cap. GLM-5.3 on the subset: VI 93.5,
1-1 86.2, EM F1 38.4.

### Retrieval context quality (what Recall and Catch-up return around a hit)

Every test message in a gold conversation of 2+ messages is treated as a retrieval hit. The table gives precision
and recall of the unit returned around it against its gold conversation.

| unit | precision | recall | F1 |
|---|---|---|---|
| fixed window (20, stride 10) | 40.2 | 39.6 | 39.9 |
| silence session | 37.4 | 57.0 | 45.1 |
| ranker conversation | 84.3 | 62.3 | 71.6 |
| LLM conversation (Qwen4, thinking) | 95.6 | 87.5 | 91.4 |
| LLM conversation (GLM-5.3) | 97.3 | 79.3 | 87.4 |
| ensemble (GLM-5.3 + ranker) | 96.8 | 82.1 | 88.8 |
| LLM conversation (retrieval-augmented Qwen4) | 95.6 | 90.3 | 92.9 |

### Discord samples (no gold yet)

There are three pinned samples from one channel: 614 and 90 messages from single bursts, and sample3, 1,500
messages over 4 days (39 activity sessions, 3 overnight gaps over 6 hours, 11 authors, 324 explicit replies). They are scored by models and thresholds
calibrated only on IRC, with explicit Discord replies kept as hard links. Without labels these are descriptions,
not accuracy. Agreement between methods and every recovered conversation are in the private report.

- Silence sessions see each sample as one block. Explicit replies alone fragment sample1 into 93 conversations,
  325 standalone and 45 ambient messages.
- Qwen4 (thinking) finds 19 conversations in sample1, 7 of them non-contiguous. One spans about 300 of the 614
  messages, and the named topics of interest appear as subtopics inside it. The learned ranker splits the same span
  into conversations of 123, 122 and 70 messages, and some of those subtopics become separate conversations. Which
  reading is right is the main open question for the labels.
- GLM-5.3 also finds one dominant conversation in sample1 (219 messages). Agreement on sample1 (ARI): Qwen4 vs
  GLM 67.9, Qwen4 vs ranker 47.0, GLM vs ranker 51.1. Two different LLMs agreeing makes a genuinely long conversation
  more likely than single-model snowballing, but both could share the bias.
- Sample2 (90 messages) is 4 conversations under Qwen4 thinking.
- Topic names, titles and examples stay in the private report, because this repository is public.
- Sample3 (cross-session). Qwen4 thinking finds 40 conversations; 8 span more than one activity session and 1
  resumes across an overnight gap. The ensemble finds 42, with 10 and 3. The largest are 356, 247 and 230 messages,
  so very long conversations recur on a second sample. Agreement with the ranker is ARI 47, the same as on sample1.
- Explicit replies give a label-free check (`reply_check.py`): is each reply kept in its parent's conversation?

  | method | all | parent 41-200 back | parent >200 back | across a >6 h gap |
  |---|---|---|---|---|
  | ranker | 323/324 | 4/4 | 3/3 | 5/5 |
  | Qwen4 thinking alone | 316/324 | 0/4 | 0/3 | 1/5 |
  | ensemble (Qwen4 thinking + ranker) | 323/324 | 4/4 | 3/3 | 5/5 |

  The LLM sees only the dialogues active in the last 40 messages, so it cannot attach a message to a conversation
  from hours earlier. The explicit-reply override in the ensemble is therefore required, not optional. Resumption
  without an explicit reply is represented by `continues` relations (13 in sample3 under the ensemble), not merges.
- Cost at server volume. Over the last 30 days the server averaged 920 messages a day (median 872, busiest day
  1,742), and one channel carries 64%. Qwen4 thinking processed sample3 at 1,530 calls in 1,450 s (0.95 s per
  message, sequential within a channel; 4,355 prompt and 154 completion tokens per call, no retries). The busiest
  day's main channel is therefore about 18 minutes on one GPU; other channels run in parallel. The reranker scores
  about 56 pairs/s with 8 pairs per message, about 4 minutes for a busiest day. Titles for 289 conversations took
  330 s. A nightly batch fits in well under an hour of one GPU.

## Results (2026-12-16): implicit links, long-range recovery, conversational memory

Four more Discord windows (sample4 to sample7, 1,500 evaluated messages each, 1.3 to 3.4 days) were chosen with
`pick_windows.py longrange` because they contain many replies to messages more than 40 back. They are a challenge
set, not ordinary traffic, and every Discord number below is split into `natural` (sample1 to sample3) and
`challenge` (sample4 to sample7). In ordinary traffic only about 2% of replies reach more than 40 messages back.

### Explicit and implicit links are evaluated separately

Enforced links are not evidence: the ensemble keeps every explicit Discord reply by construction. Two evaluations
avoid that. On IRC gold, links are split by whether the child addresses the parent's author by name. On Discord,
`discord-masked` hides every reply (the link and its ping) and keeps it only as a label, so explicit replies become
a test of implicit recovery. "kept" is the share of gold links whose two messages end in the same conversation;
"ctrl" is the same rate for matched controls (IRC: messages from another gold conversation at the same distance;
Discord: nearby messages that nobody replied to, which may legitimately be in the same conversation, so ctrl there
is an upper bound on false merges, not a measurement of them).

IRC gold, kept % (ctrl %):

| method | addressed <=40 (1,503) | addressed >40 (16) | implicit <=40 (2,651) | implicit >40 (50) |
|---|---|---|---|---|
| ranker | 96.8 (10.0) | 18.8 (2.1) | 85.3 (8.7) | 8.0 (2.7) |
| Qwen4 thinking | 99.8 (1.0) | 31.2 (0.0) | 96.3 (1.5) | 20.0 (2.0) |
| ensemble | 99.7 (1.2) | 31.2 (0.0) | 96.2 (1.5) | 20.0 (0.7) |
| retrieval-augmented Qwen4 | 99.6 (0.8) | 75.0 (0.0) | 96.3 (1.6) | 60.0 (0.7) |
| retrieval-augmented ensemble | 99.5 (0.9) | 75.0 (0.0) | 96.2 (1.4) | 60.0 (0.0) |

Qwen4 is what recovers implicit links: 96% kept against the ranker's 85%, at a sixth of the ranker's false-merge
rate. Retrieval augmentation triples long-range implicit recovery (20 to 60%) without raising false merges.

Discord with replies hidden, kept % (ctrl %):

| method | natural <=40 (485) | natural >40 (4) | challenge <=40 (1,108) | challenge >40 (53) |
|---|---|---|---|---|
| ranker | 59.4 (45.0) | 1/4 | 52.7 (37.9) | 5.7 (6.3) |
| Qwen4 thinking | 96.5 (81.7) | 3/4 | 92.0 (65.0) | 15.1 (15.2) |
| ensemble | 96.3 (81.4) | 3/4 | 92.0 (64.9) | 15.1 (15.2) |
| retrieval-augmented Qwen4 | 97.9 (82.6) | 3/4 | 91.6 (66.7) | 18.9 (16.5) |
| retrieval-augmented ensemble | 97.7 (82.2) | 3/4 | 91.6 (66.6) | 18.9 (16.5) |

Within 40 messages Qwen4 keeps 92 to 97% of hidden replies with their parents. Beyond 40 messages no method does
better than its control on the challenge set. Retrieval augmentation moves challenge >40 from 8 to 10 of 53 kept,
with its control rising by about the same amount, so on Discord it is not a measurable gain (unlike IRC, where it
went from 20 to 60%). The ranker picks the exact hidden parent 10.3% of the time, the ensembles about 15%.

### Long-range assignment: retrieval failure or decision failure

`oracle.py` replays the plain run's dialogue state just before each long-range target and asks Qwen4 again with
a controlled candidate set: the recent window only, plus message-level retrieved candidates (`retrieval.py`), plus
the top 1, 3 or 5 historical conversations from the learned conversation ranker (`convmem.py`), or plus the correct
conversation among the retrieved distractors (oracle). Counts are correct assignments among targets whose correct
conversation was not in the recent window.

| set | targets needing history | retrieved (message level) | conversation top 1 | top 3 | top 5 | oracle |
|---|---|---|---|---|---|---|
| IRC (plain memory) | 50 | 24 | 33 | 29 | 29 | 34 |
| Discord challenge (replies hidden) | 31 | 1 | 0 | 0 | 0 | 1 |
| Discord natural (replies hidden) | 5 | 0 | 0 | 0 | 0 | 0 |

On IRC, conversation-level candidates reach the oracle ceiling (33 vs 34) and beat message-level retrieval (24).
More candidates cost a little (top 3 and top 5 add distractors). Of the 27 IRC failures under message-level
retrieval, 14 were retrieval failures and 13 decision failures.

On Discord the limit is the decision, not retrieval: with the correct conversation supplied, Qwen4 accepted it in 1
of 31 challenge cases. Even when the parent's conversation was still in the window (22 challenge targets), the plain
run kept the hidden reply there only 8 times.

### Why historical assignment stays near zero on Discord (`oracle.py diagnose`)

The probe above did not record what the model chose instead, so the oracle condition was rerun on the targets whose
correct conversation is not in the recent window, recording each choice and reason, under three prompts that
separate the model, the prompt and the representation of history:

- as_run: as in the runs (the parent plus the conversation's two latest lines; wording that asks for a clear
  continuation and says nearby messages are more likely);
- full: the earlier conversation rendered exactly like a recent one (up to 30 lines, parent included), neutral
  wording;
- forced: full, and the prompt states that the target continues one of the earlier dialogues.

Correct choices (what was chosen otherwise in brackets), with properties of the target messages:

| set, model | targets | median words in target | target names the parent's author | same author as parent | as_run | full | forced |
|---|---|---|---|---|---|---|---|
| IRC, Qwen4 thinking | 50 | 13 | 11 | 34 | 30 (17 new) | 36 (9 new) | 40 (4 new, 3 recent, 3 other earlier) |
| Discord challenge, Qwen4 thinking | 31 | 3 | 0 | 2 | 2 (19 recent, 10 new) | 4 (17 recent, 10 new) | 5 (17 recent, 9 new) |
| Discord challenge, GLM-5.3 | 31 | 3 | 0 | 2 | 0 (21 new, 10 recent) | 1 | 1 (17 new, 12 recent) |
| Discord natural, Qwen4 thinking | 5 | 0 (4 of 5 are attachments or 5 words or fewer) | 0 | 4 | 0 | 0 | 0 (5 recent) |

- Representation and prompt matter, but they are not the limit. On IRC, rendering history like a recent dialogue
  and neutral wording raise correct choices from 30 to 36 of 50, and the forced prompt to 40. On Discord the same
  changes move 2 to 4 and 5 of 31. The production prompt should still use the full rendering and neutral wording.
- The model is not the limit either: GLM-5.3, the better judge, does worse here (0 to 1 of 31) and mostly declares
  a new conversation.
- The limit is the information in the target. Hidden long-range Discord replies are short reactions and answers
  (26 of 31 have 5 words or fewer, median 3), never name whom they answer, and are mostly by someone other than the
  parent's author; IRC's long-range targets are full sentences that often name the addressee or continue the
  author's own earlier message. Without the reply link such a message fits a nearby conversation at least as well
  as the right one, and even when told the answer is among the earlier dialogues, Qwen4 picks a recent dialogue in
  17 of 31 cases. When it does pick an earlier dialogue under the forced prompt it is right every time (5 of 5),
  so this is a lack of evidence, not confusion between candidates.
- Consequence: for Discord the explicit reply edge is the evidence for long-range structure, which is why reply
  edges are kept as observations independent of membership. Implicit long-range reattachment should not be
  expected from the assigner.

The private report (section 2d) shows eight of these cases with both models' choices and reasons.

### Conversational memory retrieval (`convmem.py`)

The memory is the set of conversations that existed just before each long-range target (gold or predicted). Each
generator ranks the historical conversations (active in the last 7 days on Discord; IRC logs carry HH:MM only, so no
age cap there). Recall is of the correct conversation among targets that need history. All generators reuse the
existing Qwen3-Embedding-4B and Qwen3-Reranker-8B; no new model was added. The learned combination is gradient
boosting over the cheap features, trained on 668 IRC train targets with gold memory and never fitted on Discord.

R@1 / R@5 / R@10 (targets needing history; median candidates per target):

| generator | IRC gold memory (43; 38) | IRC predicted memory (50; 50) | Discord challenge (31; 46) | Discord natural (5; 45) |
|---|---|---|---|---|
| message-level semantic (raw message) | 39 / 42 / 42 | 44 / 48 / 49 | 5 / 10 / 11 | 1 / 4 / 5 |
| conversation centroid | 39 / 43 / 43 | 42 / 49 / 50 | 3 / 8 / 10 | 0 / 2 / 4 |
| conversation, last 5 members | 39 / 43 / 43 | 40 / 49 / 50 | 2 / 7 / 9 | 0 / 3 / 4 |
| representative member (medoid) | 34 / 41 / 41 | 33 / 45 / 47 | 2 / 5 / 11 | 0 / 2 / 2 |
| contextualised query, best member | 30 / 37 / 40 | 25 / 43 / 45 | 4 / 8 / 14 | 1 / 4 / 5 |
| contextualised query, centroid | 33 / 37 / 38 | 27 / 44 / 46 | 4 / 11 / 13 | 0 / 3 / 5 |
| author-activity query, best member | 42 / 43 / 43 | 45 / 50 / 50 | 8 / 10 / 12 | 0 / 4 / 4 |
| latest segment, embedded | 21 / 30 / 32 | 25 / 32 / 39 | 4 / 8 / 13 | 0 / 2 / 2 |
| latest segment, reranker | 26 / 36 / 39 | 27 / 41 / 45 | 1 / 8 / 15 | 0 / 1 / 5 |
| participant (author took part, most recent first) | 41 / 43 / 43 | 45 / 50 / 50 | 9 / 12 / 15 | 1 / 5 / 5 |
| temporal (most recently active first) | 6 / 22 / 34 | 4 / 23 / 39 | 8 / 20 / 27 | 0 / 1 / 5 |
| learned combination (IRC-trained) | 42 / 43 / 43 | 49 / 50 / 50 | 7 / 11 / 11 | 0 / 4 / 5 |
| union of top 5 (semantic, contextual, segment, participant, temporal) | 43 (pool 14) | 50 (pool 14) | 28 (pool 15) | 5 (pool 12) |

- IRC is easy at the conversation level: participation alone finds the conversation at R@5 for every target, and
  the learned combination is best at R@1 (49 of 50). Conversation-level retrieval fixes the message-level problem
  there (the parent message itself is in the message-level pool for 47 of 66 targets, in the kept top 3 for 35).
- Discord challenge is hard. Recency is the strongest single signal (R@5 20 of 31, against about 3 by chance), and
  every semantic representation is near chance. Contextualised queries do not help. The IRC-trained combination
  does not transfer (R@5 11, below recency). The union of five generators reaches 28 of 31 with a pool of about 15,
  which is the practical candidate set, but the oracle result above shows the decision, not the pool, is the limit.
- Gold versus predicted memory (IRC). Predicted memory fragments more, so more targets need history (50 vs 43).
  Earlier assignment errors barely hurt conversation retrieval: where the parent's predicted conversation matches
  its gold conversation (Jaccard >= 0.8, 29 targets) R@1 is 29 of 29; where it is already contaminated or split (21
  targets) R@1 is 20 of 21 and R@3 21 of 21.
- The recent-author signal does not hold up. On the Discord challenge set the parent's author spoke within the last
  40 messages for 48 of 53 targets, but that latest message was in the parent's conversation for only 8. On IRC: 31
  and 16 of 66. A recent message by the parent's author is usually in a different conversation.
- Reranker discrimination. Parents against plausible negatives (5 temporal neighbours of the parent by other
  authors and the 5 messages most similar to the target, none in the parent's conversation): IRC AUC 0.94, parent
  ranked first in 47 of 66, but 15% of negatives score P >= 0.5. On Discord the reranker has no per-query signal:
  among the ranker's top 8 candidates for ordinary (short-range) replies, the true parent ranks first 12% of the time
  with mean rank 4.5, exactly chance, in every stratum (adjacent replies, short and long messages). IRC on the same
  test: 39% and 2.6. Stored scores, pair files and metadata were rechecked (fresh rescoring correlates 1.0; 2,000 of
  2,000 sampled rows match), so this is the model on this server's chat, not a pipeline fault. The earlier "gold
  parent P about 0.995" covered only 5 parents already retrieved, 7 of 8 natural cases were near-identical text, so
  neither showed discrimination.

### Candidate pool size against retrieval recall and final assignment

Retrieval recall (correct conversation in the top K, from `convmem.py`) and final assignment (Qwen4 given the top K
conversations as earlier dialogues, from `oracle.py`), for targets whose conversation is not in the recent window:

| K | IRC predicted memory (50): participant / learned recall | IRC: assigned correctly | Discord challenge (31): participant / learned recall | Discord challenge: assigned correctly |
|---|---|---|---|---|
| 1 | 45 / 49 | 33 | 9 / 7 | 0 |
| 3 | 50 / 50 | 29 | 10 / 10 | 0 |
| 5 | 50 / 50 | 29 | 12 / 11 | 0 |
| 8 | 50 / 50 | | 13 / 11 | |
| 20 | 50 / 50 | | 26 / 19 | |
| oracle (correct conversation plus 2 distractors) | | 34 | | 1 |

On IRC recall saturates at K = 2 to 3 and assignment peaks at K = 1: more candidates only add distractors, so a
small pool from a good ranker is best. On Discord recall keeps rising with K (to 26 of 31 at K = 20) but assignment
stays at zero, so a larger pool buys nothing until the decision improves. The architecture therefore uses a small
pool (top 3 to 5 conversations), not the largest one that fits the prompt.

### Size, coherence and hierarchy

- Size is not error on IRC. Qwen4 conversations of 100+ messages are 98.1% pure (4), 30 to 99 messages 96.1%,
  10 to 29 messages 95.4%; the ranker's 30 to 99 are 79.3%. Context recall in Qwen4's large conversations is 89 to
  95%. Large conversations are kept.
- Label-free merge diagnostics (topic drift, weak cut links, subtopic separation) were validated on IRC and failed:
  none correlates with purity (|Spearman| <= 0.14), and the weak-link rule flags pure clusters slightly more often
  than impure ones. They are not used.
- Coherence judge (`judge.py`): two 8-message excerpts, same conversation or not. Validated on IRC gold (119 pairs:
  an early and a mid excerpt of one gold conversation, or excerpts of two concurrent ones):

  | judge | accuracy | recall same | recall separate | precision separate |
  |---|---|---|---|---|
  | Qwen4-35B-A3B thinking | 95.8 | 91.5 | 100.0 | 92.3 |
  | GLM-5.3-Flash, no thinking (independent) | 98.3 | 98.3 | 98.3 | 98.3 |
- The judges on Discord (retrieval-augmented ensemble, 48 conversations of 50+ messages, 165 boundaries between
  consecutive coarse subtopics or time thirds). Qwen4 judged 46 boundaries separate (27.9%), GLM-5.3 33 (20.0%).
  The two agree on 82.4% of boundaries (25 separate by both, 21 by Qwen4 only, 8 by GLM only). Their IRC
  false-separate rates (8.5% and 1.7%) predict about 14 and 3 by chance, so both see real signal and GLM, the
  better-validated and independent judge, is the one to trust on disagreements.

  | size | conversations | flagged by Qwen4 | flagged by GLM | flagged by both | separate boundaries (Qwen4 / GLM) |
  |---|---|---|---|---|---|
  | 50 to 149 | 36 | 10 | 10 | 6 | 11 / 11 of 68 |
  | 150+ | 12 | 12 | 10 | 10 | 35 / 22 of 97 |

  The largest conversations are partly over-merged: both judges flag 10 of the 12 conversations of 150+ messages.
  Most conversations of 50 to 149 messages hold up (26 of 36 unflagged by each judge, only 6 flagged by both).
  Only 10 of Qwen4's 12 flagged 150+ conversations come from the LLM itself (the ensemble's enforced replies add 2),
  and long-range explicit replies sit in 13 of the 22 Qwen4-flagged conversations and 11 of the 26 unflagged ones,
  so reply glue is a minor cause. The judged boundaries are shown in the private report as candidate split points;
  nothing is split automatically. GLM needed `GPU_MEMORY_UTILIZATION=0.975` in its llama-swap entry to start beside
  another user's small process on the second GPU (the preset's 0.985 failed); the failed attempt is logged.
- Splitting. On synthetic merges of two IRC gold conversations (209), the weak-link cut gets ARI 31.4 with 99.7%
  purity but 11 parts (it over-fragments); Leiden at resolution 0.02 gets ARI 15.9 with 2 parts; no split leaves
  67.1% purity. Splitting is therefore not used to enforce smaller conversations. Subtopics are a navigation layer
  inside a kept conversation: Leiden CPM at 0.02, 0.08 and 0.2 gives two to three levels, each with a title and
  description, and relations between subtopics stay inside the parent conversation.

### Cost (measured on the GPU host, one GPU for Qwen4 through llama-swap)

| component | measured | per message |
|---|---|---|
| Qwen4 DLA+SC thinking, Discord (8,341 calls, 5 concurrent) | 6,037 s wall; 4.5k prompt, 190 completion tokens per call | 0.72 s |
| retrieval-augmented Qwen4, Discord (8,351 calls, 3 concurrent, shared server) | 7,907 s wall; 5.3k prompt tokens per call (+18%) | 0.95 s |
| retrieval-augmented Qwen4, Discord replies hidden (8,366 calls, 4 concurrent, alone) | 5,230 s wall; 4.9k prompt, 240 completion tokens per call | 0.63 s |
| retrieval-augmented Qwen4, IRC test (5,403 calls) | 4,880 s wall; 6.7k prompt tokens per call | 0.90 s |
| message-level retrieval (embedding top 10 + Qwen3-Reranker-8B) | 81,592 pairs in 1,043 s for 8,204 targets | 0.13 s |
| conversation-level generators (participant, temporal, centroid, learned) | CPU, reuses the message embeddings | under 1 ms |
| ranker + reranker for reply edges | 65,583 pairs in 1,264 s | 0.15 s |

At the server's busiest day (1,742 messages), retrieval-augmented Qwen4 is about 28 minutes on one GPU, the
reranker paths about 4 minutes each. Everything fits a nightly batch.

### Architecture recommendation

Components that earn their place, by measured evidence:

1. Qwen4-35B-A3B DLA+SC with thinking decides membership. It is the only component that recovers implicit links
   (IRC implicit 96% vs ranker 85%; Discord hidden replies 92 to 97% within 40 messages vs 53 to 59%).
2. Explicit Discord replies are stored as reply edges in their own right, independent of conversation membership.
   They are observations, not a membership decision: a reply edge between two conversations does not merge them,
   and distance alone does not turn it into a `continues` relation. How a long-range reply relates the two
   conversations is decided from evidence (membership decision, judge, later corrections), and the edge is kept
   whatever is decided.
3. Conversation-level historical memory feeds the LLM's candidates: rank the conversations active in the last 7 days
   by participation and recency (free, CPU), plus the embedding of the author's recent activity, and present the top
   1 to 3 as earlier dialogues (the IRC probe used the IRC-trained learned ranker; on Discord participation and
   recency beat it, so the Discord path should not use it without refitting). In the oracle probe on IRC this
   assigned 33 of 50 history-needing targets correctly (oracle ceiling 34) against 24 for the message-level
   retrieval used in the retrieval-augmented runs, which already lifted long-range recovery from 20 to 60% at no
   false-merge cost. On Discord it is cheap insurance with no measured gain on hidden replies. Replacing the message-level retrieval in `llm_dla.py` with this ranker is the
   next build step; it has been probed but not run end to end.
4. Qwen3-Embedding (4B, or 0.6B which tied on ranker features) for recall, centroids, relations and subtopics.
5. Leiden subtopics and `continues`/`related_topic` relations for navigation inside and between large
   conversations. Large conversations are kept when the judge and size evidence support them.
6. A coherence audit of large conversations, surfaced as candidate split points rather than automatic splits.
   The 150-message threshold is an operational starting point taken from these samples (where flags concentrated),
   not a definition of coherence; it should be revisited as audits accumulate. GLM-5.3 is the better judge (98.3% on
   IRC gold vs 95.8%, far fewer false separations) but needs both GPUs, so the nightly audit can use Qwen4, with a
   periodic GLM pass when the GPUs are free.

Components that do not earn their place on Discord:

- Qwen3-Reranker-8B: chance-level on this server's chat for both reply parents and conversation retrieval. Keep it
  only for IRC-like English help channels; drop it from the Discord path (saving about 0.3 s per message).
- The learned ranker as a membership method (85% implicit, 8.7% false merges on IRC; 53 to 59% on Discord hidden
  replies). It may stay as a cheap parent picker inside LLM conversations, where it improves link F on IRC.
- The IRC-trained candidate combination: best on IRC, worse than recency on Discord.
- Message-level semantic retrieval as the primary historical mechanism; contextualised query embeddings (no gain
  anywhere); merge diagnostics; splitting to enforce size.

### Downstream views from one graph (`features.py`)

All six views are computed from the primary representation (retrieval-augmented ensemble) of the seven samples, and
rendered with real examples only in the private report. Each uses a different slice of the same graph:

| view | graph elements it reads | what it adds |
|---|---|---|
| Recall | conversation summaries and member-message embeddings; reply edges; subtopics; `continues`/`related_topic` | a hit is returned inside its reply thread and conversation, with subtopic and evidence quotes and links to earlier and later related conversations, not as an isolated message |
| Catch-up | membership over time, participants, reply edges, evidence | for the member with the longest absence in each multi-day sample (8 h+, 40+ missed messages), the conversations that moved while they were away: ones they were already in first, then by new messages, with replies to them counted |
| Chronicle | significant conversations (size x participants), titles, evidence | a dated, captioned record; captions are written by the local LLM under the style guide |
| Lore Evolution | conversation text by period | terms rising and falling by weighted log-odds with an informative Dirichlet prior (Monroe et al. 2008), with sparklines across periods |
| Culture Atlas | conversations across samples, participants, first messages | recurring topics as cross-sample clusters, a person by topic table, and who starts conversations |
| Weekly Observer | the period's largest conversations (titles, descriptions, participants, sittings) and its Lore terms | a digest per multi-day sample written by the local LLM, one paragraph per conversation, naming who carried it |

The report ends with one conversation followed through all six views. In this run: 3 recall probes (from the private
probe file), 35 Chronicle captions, 5 Weekly Observer issues, and the coherence judge's verdict and candidate split
points on each of the 48 audited conversations.

## Status and next steps

- Done: benchmark reproduction and metric validation; structural controls; three embedding models; reranker with
  two instructions; DLA+SC with Qwen4 (with and without thinking), GLM-5.3 and Qwen3-32B; ensembles; retrieval
  context measure; explicit vs implicit evaluation on IRC gold and hidden Discord replies; retrieval-augmented DLA;
  the oracle probe; the conversational memory study; size, coherence (two judges) and splitting; seven Discord
  samples (three natural, four long-range challenge windows); the six feature views in the private report.
- Recommended architecture: see "Architecture recommendation" above.
- Status: complete as a spike (2026-12-16). The production design starts from the
  [analysis core roadmap](../../docs/superpowers/plans/2026-12-16-analysis-core-roadmap.md).
- Blind human labels, the only Discord ground truth for false merges and fragmentation: prepared 2026-12-17, not
  yet labelled. See "Blind labelling exercise" below.
- Reproducing the Discord part: `pick_windows.py` (window choice, counts only), `data.py fetch` on each samples file,
  then `encode.py embed`, `retrieval.py pairs/collect`, `linkmodel.py stage1/stage2`, `llm_dla.py ... [--retrieve]`
  on `discord` and `discord-masked`, `graph.py build`, `analysis.py masked`, `convmem.py prep/eval`, `oracle.py` and `oracle.py diagnose`,
  `judge.py validate/discord/agree`, `titles.py`, `features.py prep`, `report.py`.

## Blind labelling exercise (prepared 2026-12-17, not yet labelled)

The admins label 120 messages (two stretches of 60, each with 30 messages of context before it) without seeing any
model output. This is spec 2's human evaluation. It is scored when labels exist, and implementation does not wait
for it.

`label_windows.py` chose the stretches from the Qwen4 thinking run's partition (counts only):

| stretch | messages | why |
|---|---|---|
| sample1 #485 to #544 | 60 | where the run's largest conversation (297 of 614 messages) holds closest to half the targets (29 of 60), so the long-conversation reading and a split differ most |
| sample3 #818 to #877 | 60 | seeded random (seed 0), ordinary traffic across activity sessions |

Sample1's stretch is chosen for disagreement, so its scores describe the hard case and are reported separately,
never pooled with sample3's.

On the GPU host, from `<lab>/code`, with the lab environment loaded:

```bash
python annotate.py --sample sample1 --start 485 --count 60 --context 30 --annotator <name> --mode blind
python annotate.py --sample sample3 --start 818 --count 60 --context 30 --annotator <name> --mode blind
ssh -L 8765:127.0.0.1:8765 <gpu-host>          # then open http://127.0.0.1:8765
```

For each target message, the labeller picks the earlier message or messages it continues, marks it as starting a new
conversation or as ambient, and marks uncertain cases. A stretch takes about 20 to 30 minutes, which is an estimate,
not a measurement. Labels are saved to `private/labels.<name>.json` (mode 0600). Two annotators labelling
independently give inter-annotator agreement.

Scoring: `report.py` section 2b scores every method on blind labels only (link F, VI with merge and split, 1-1, EM
F1, interrupted kept, singletons) and adds agreement when two annotators labelled the same messages. Once the stage
2 pipeline exists, it is scored on the same labels. Metrics are copied here, and examples stay in the private report.

## Production report (`prod_report.py`, 2026-12-17)

`prod_report.py` reads the production analysis tables through the GPU-host role and writes
`private/production.html` (mode 0600), the place to look at what the production graph understands. It shows:

- conversations by channel, with titles, descriptions, members and subtopics;
- explicit reply edges, including any between conversations;
- judged relations with the excerpts the judge saw and the messages it cited;
- sample1 laid out by spike conversation and by production conversation side by side, with differing messages
  highlighted and both runs' reasons;
- examples of the largest conversations, of fragmentation (adjacent conversations with shared people under 30
  minutes apart) and of ambiguous assignments (flagged, or joined from memory);
- audits and corrections.

It prints counts only.

```bash
cd <lab>/code && PYTHONPATH=<checkout> .venv/bin/python prod_report.py    # on the GPU host
```

Reply placement, checked while building it: explicit replies land in their parent's conversation because the
assigner chooses so. Nothing in the pipeline enforces it. The parent's conversation is always shown to the model,
and a different choice is only flagged `reply_elsewhere`. Observed: 1 of 21 replies elsewhere on sample2, 5 of 326
in the spike's sample3 run, and none in the two live windows.
