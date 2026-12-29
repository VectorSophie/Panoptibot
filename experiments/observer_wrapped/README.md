# Observer publication approaches (bounded experiment)

The admins reviewed the blind style comparison on 2026-12-29 and approved none of the eight versions. The plain
version came closest, but every version kept artificial writing, compressed transcripts and needless narration.
They asked for the editorial architecture to be investigated, not the style guide again:
- find the specific observation that makes a conversation worth including before anything is written, and reject
  candidates without one;
- consider a modular, Wrapped-like issue (single observations, original exchanges with minimal setup, charts with
  captions, historical comparisons, cultural developments, statistics, resurfaced messages, the occasional short
  narrative), where some items need no generated prose at all;
- stop retelling conversations in order, and use short display labels instead of full names;
- try substantially different approaches on the same weeks, with matched inputs where claimed.

This experiment does that. Nothing here changes production behaviour: the cards, pages and checks it needed are in
`panoptibot/observer` (`cards.py`, the formats and model pages in `compare.py`), and publishing stays disabled.

## Input, frozen

Every approach reads the candidates of the first drafts (`baselines/2026-12-27-first-drafts`): every conversation and
fact of the week, its screen verdict and its excerpt (median 30 lines, at most 54). The formats page checks that each
version's input fingerprint (candidate keys with their evidence and line ids) matches the original's. All 25 match.

## Discovery

`run.py discover` asks Qwen4 (local, reasoning on, temperature 0) of each publishable conversation: is there one
specific thing the friends would enjoy seeing again, what is it (one plain sentence, no quotation marks), which lines
show it, how should it be shown (exchange, sentence, narrative, distinction), which lines work as an exchange on
their own, and how strong is it (0 to 3). The prompt's two examples are synthetic. A second call checks the sentence
against the lines (supported, partly, unsupported), and production's verifier checks its names and numbers (numbers
in the lines count as grounded).

Results over the five weeks (254 conversations, 464 calls, 96 model-minutes):
- Worth including: 210. Usable (worth including, grounded, passing the checks): 162.
- Strength: 198 at 2, 11 at 1, 1 at 3, 42 at 0. The model's absolute ratings barely separate anything, which is
  why approach D compares candidates in pairs instead.
- The second call found 154 supported and 54 partly supported, none unsupported: a lenient check, and a model's.
- 48 failed the checks. 30 named a member who was not among the conversation's participants (12 of them members
  only mentioned in it, 18 not in it at all), 10 looked cut off, 7 had several exclamation marks, the rest numbers
  or banned style. The check stays strict: naming someone who was not there is how a recap starts talking about
  people behind their backs.
- Formats chosen: exchange 189, sentence 15, distinction 6, narrative never. Exchanges are 4 to 8 lines.
- Repeating discovery on ten frozen cases (the model comparison below) changed verdicts: Qwen4 now judged 2 of the 5
  conversations it had rejected in the main run worth including. Its verdicts are not stable at temperature 0.

## Approaches

| version | selection | presentation | generated prose (5 weeks) | everything a reader reads |
|---|---|---|---|---|
| A, minimal | the first drafts' (matched) | a conversation's observation and its exchange; facts as captions filled in from their values; no headline | 322 words | 1,207 words |
| B, discovery-driven | the strongest discoveries across all conversations (up to 4), plus one fact per type (chart, comparison, development, resurfaced message, statistic) | a format per card; setup only where the exchange needs it | 65 words | 1,041 words |
| C, casual editorial | the two strongest discoveries | a story of up to about 120 words each, written from its observation in the casual style guide, quotations by line number; one chart; a headline | 722 words | 782 words |
| D, ranked | pairwise comparisons, both orders, among the 6 best discoveries and the 6 best facts; kept if it wins at least half | as A | 583 words | 1,540 words |

All 137 cards passed the checks. Prose is asked for as plain text, and members' lines are referenced by number and
filled in by code, so every quotation is verbatim by construction. Short labels (the first word of a display name
when no other member's name starts with it) replace full names in what readers see; the evidence keeps full names.
Of 32 members, 17 already go by one word; of the 15 longer names, 10 get a short label, 4 keep the full name
because another member's name starts with the same word, and 1 because its first word is too short.

What the structure shows before anyone reads it:
- B and A are under 100 generated words a week (13 and 64), so an issue without much prose exists: whether it is
  enjoyable is the admins' call.
- Pairwise, Qwen4 prefers members' exchanges to fact cards almost every time: D's rebuilt issues are mostly
  exchanges. Its first build ranked a pool cut by incomparable prior scores and kept only facts in two weeks; that
  was my pool, not the judge, and was fixed.
- D's length does not yet follow the material: in a round-robin the mean win rate is 0.5 by construction, so a 0.5
  cut keeps about half the pool every week (6 or 7 cards). A real variable length needs an absolute anchor.

## Models (bounded comparison)

`models.py`: ten frozen conversations (per week, discovery's strongest find and one rejection the first drafts' editor
had rated entertaining), and for two weeks the casual-editorial stories written from Qwen4's observations, so every
model writes from the same input. Discovery and writing as above; Qwen4 then checked every model's observations (one
checker for all, lenient as noted). Scheduling: DeepSeek through llama-swap, whose launcher reserves both GPUs with
gpuq; GLM and MiMo as gpuq jobs of their own (`gpuq -G 2`, the same container image and preset as llama-swap's
entries, which bypass gpuq), stopped after their run. Nothing else was queued; each model was unloaded before the
next.

| model | worth including | failed calls | fact checks failed | checker: supported / partly | stories passing | story words | model seconds | completion tokens | load |
|---|---|---|---|---|---|---|---|---|---|
| Qwen4-35B-A3B | 7 of 10 | 0 | 1 | 5 / 2 | 4 of 4 | 265 | 80 | 16,252 | already loaded |
| DeepSeek-V4.1-Flash (IQ2_XXS, llama.cpp) | 6 of 8 | 2 | 1 | 6 / 0 | 4 of 4 | 190 | 940 | 42,522 | included in 642 s wall |
| GLM-5.3-Flash | 6 of 10 | 0 | 4 | 5 / 1 | 3 of 4 | 320 | 45 | 5,848 | 251 s |
| MiMo-V2.6-Flash | 6 of 10 | 0 | 3 | 6 / 0 | 3 of 4 | 246 | 47 | 9,684 | about 19 minutes (first kernel tuning) |

- They agree more than they differ on what is worth including: GLM and MiMo on 10 of 10, either with Qwen4 on 9,
  DeepSeek with the others on 6 or 7 of its 8; all four on 6 of 10. The rejections are not stable: each model calls
  2 or 3 of the 5 rejected cases worth including.
- None of the stories shows the counted habits (numbers, dashes, semicolons, punchline closers, fragments,
  personification are all zero); quotation rates are 3.2 to 4.2 per 100 words. With observation-first input and
  plain-text output the prose problems the regexes see are gone for every model, so the measurable gap between
  models here is small. Whether the stories read like a person is in the blind page for the admins.
- GLM and MiMo replied with few tokens (about 490 and 800 a call against Qwen4's 1,350), so their reasoning may not
  have engaged through this image; GLM and MiMo also failed the fact checks more often. DeepSeek was by
  far the slowest (12 times Qwen4's model time for the same work) and failed 2 of 10 structured calls.
- Memory: GLM about 94 GiB on each of the two GPUs, MiMo 85 GiB, DeepSeek 67 GiB; Qwen4 91 GiB on one GPU.
- Ten cases and four stories per model are a smoke test of fitness, not a ranking.

## The defects the admins found in the style comparison

- W51 version C, `11...11` and a sentence cut short: prose was generated inside a JSON string under constrained
  decoding. An unescaped quotation mark ends the string, so the paragraph stops where a quotation began, and the
  JSON stays valid. In a rewrite the model put `11` where the quotation marks belonged. The verifier did fail that
  paragraph (it read `11` as an unsupported number), but the comparison page still showed failed paragraphs, with a
  small badge.
- W51 version G, the abandoned sentence: the same cause. It was a rewrite (the first try had several exclamation
  marks), one sentence that stops before its quotation; nothing checked for completeness, so it passed.
- A synthetic probe confirms it (invented lines, Qwen4, 20 samples each way): as JSON, 5 of 20 paragraphs were cut
  off and none kept a straight quotation mark; as plain text, none were cut off, with 6 quotation marks each on
  average.
- W52's 7,345 messages against 6,703: different source snapshots. The original W52 was built on Sunday 27 December
  at 18:07 KST, six hours before the week ended; 631 messages arrived after. `headlines-v2` was a full rebuild on
  28 December, not only new headlines, and its candidates differ in every week, so it was never a matched-input
  comparison.
- Fixed: `LLM.text` for prose; the verifier fails a paragraph that stops without closing punctuation; the new pages
  hide failed cards and count them; both comparison pages show whether each version shares the original's input;
  `observer build` refuses a week that has not ended.

## Limits

One sample per approach and week, five weeks, one model for most of it. Every judgement above that is not a count
(worth including, strength, grounded, the pairwise preferences) is the local model's, not a human label. The excerpts
of large conversations are partial (54 lines at most), so discovery can miss what is outside them.
