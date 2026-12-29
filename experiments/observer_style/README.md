# Observer style (bounded experiment)

The admins' correction of 2026-12-29: the first drafts read as AI-written, overproduced and too long. They asked
for a casual recap written by someone who knows the server, at about 200 to 400 words for an ordinary week, and
named the habits to drop: contrast setups and reversals, default lists of three, dramatic declarations,
personification, bureaucratic comedy, a punchline per paragraph, explained jokes, generic observations, artificial
suspense, self-reference, ornamental punctuation, dramatic fragments, formulaic openings and closings, and needless
transitions. This experiment asks which part of the pipeline produces those habits, and puts genuinely different
versions in front of the admins.

## Method

`run.py generate` rewrites the five frozen first drafts (`baselines/2026-12-27-first-drafts`, W48 to W52) from
their own selected items, so selection is fixed and only the writing varies. Model Qwen4-35B-A3B (local, through
llama-swap and gpuq), temperature 0.7, unseeded, reasoning on with a 24,000-token budget unless stated. Each
version's prompt hash, model and code version are in its `variant.json`. Numbers, quotations and names are checked
paragraph by paragraph against the items the paragraph cites (production's verifier), with one rewrite on failure.

| version | voice prompt | structure | reasoning |
|---|---|---|---|
| original | production `VOICE` | a headed section per item, 40 to 120 words each, ledger first | on |
| headlines-v2 | production, plus earlier headlines | same | on |
| style-sections | new style guide | same | on |
| style-oldvoice-recap | production `VOICE` | one cohesive recap, 200 to 400 words | on |
| style-recap | new style guide | one cohesive recap, 200 to 400 words | on |
| style-recap-nothink | new style guide | one cohesive recap | off |
| style-plain | new style guide | understated, almost no narrator, 100 to 250 words | on |
| style-quotes | new style guide | built around the members' own lines | on |

The new style guide (`STYLE` in `run.py`) follows the admins' list and the `write-like-a-person` skill. It has no
example passage, so there is no template to copy. It also gives the writer more of the members' lines than
production does (up to 12 screened lines per item rather than 4), marks the editor's hook as a private note not to
restate, and tells the writer that readers see the charts.

Two measures, neither a quality score:
- `measure`: regular-expression counts (`habits.py`), the same for every version.
- `judge`: the local model marks each paragraph for each listed habit. This is a model's reading, from the same
  model family as the writer, and is not a human label.

The admins' judgement comes from the blind comparison page (in the review bundle), which this does not replace.

## Results (2026-12-29)

Totals over the five weeks; rates per 100 words of passing text.

| version | words per issue | numbers in prose | quotations | regex: bureaucratic words | model: paragraphs with any listed habit | model: contrasts | model: forced punchlines | paragraphs failing checks |
|---|---|---|---|---|---|---|---|---|
| original | 751 | 9.5 | 0.3 | 0.99 | 93% | 0.54 | 0.94 | 2 of 49 |
| headlines-v2 | 771 | 9.9 | 0.7 | 1.04 | 96% | 0.29 | 0.70 | 0 of 50 |
| style-sections | 321 | 7.7 | 1.5 | 0 | 45% | 0.44 | 0.31 | 3 of 48 |
| style-oldvoice-recap | 361 | 13.7 | 1.4 | 1.05 | 86% | 0.39 | 0.67 | 2 of 24 |
| style-recap | 281 | 2.6 | 3.8 | 0 | 38% | 0.14 | 0.21 | 3 of 27 |
| style-recap-nothink | 132 | 1.5 | 0 | 0 | 77% | 0.15 | 0.30 | 14 of 27 |
| style-plain | 169 | 2.4 | 1.8 | 0 | 14% | 0.12 | 0 | 6 of 28 |
| style-quotes | 243 | 3.5 | 2.0 | 0 | 46% | 0.25 | 0.25 | 2 of 28 |

What the comparisons isolate (on these five weeks, by these proxies):
- The voice prompt is the largest single cause. With the cohesive structure held fixed, the production voice gives
  86% of paragraphs with a listed habit against 38% for the new guide, and bureaucratic wording at the original's
  rate. The prompt asked for a "theatrical", "seemingly omniscient" warden and archivist who treats trivia with
  "disproportionate seriousness". Its one example sentence was a number followed by a reversal punchline.
- The per-item structure makes the prose restate statistics and keeps the contrasts. With the new guide held fixed,
  headed sections carry 7.7 numbers per 100 words against 2.6, contrasts at 0.44 against 0.14, and fewer quotations.
  Nine fixed sections of 40 to 120 words also set the length (751 words). Asking each section to say "why it was
  funny" turns every section into a joke that is then explained.
- Reasoning is not what makes it overproduced. Without it the writer broke the checks in 14 of 27 paragraphs
  (invented numbers, exclamation marks, emoji), quoted nobody, and the model still read 77% of its paragraphs as
  showing a habit. Reasoning stays on.
- The plain version is the only one the model reads as nearly free of the listed habits (14%). It also has the
  most check failures among the reasoning versions (6 of 28, mostly numbers). Whether it is too flat is for the
  admins to say.
- The quote-led version quoted little on its first run. Asked again for the members' words verbatim, it quotes
  more, but still less than the recap. The cause, found later the same day: see the correction below.
- The regular expressions find no "It's not X. It's Y." forms in any version, while the model finds contrasts in
  every version. The drafts phrase their reversals in ways a pattern does not catch.

A verifier bug found on the way: style checks counted exclamation marks and dashes inside quoted member lines, so
quoting members verbatim could fail a section. Fixed in production (`writer.verify` now checks only the writer's
words).

## Limits

- Five weeks, one sample per version, unseeded, so differences of a few points are noise.
- Both measures are proxies. The model judge shares the writer's blind spots, and its marks are not labels.
- The 2-GPU models in llama-swap (GLM, MiMo, DeepSeek) start outside gpuq. They were not loaded, so model choice
  was not tested beyond reasoning on and off.
- Production is unchanged. A new voice in production waits for the admins' marks on the comparison page.

## Correction (2026-12-29, after the admins' review)

Every version here asked for its prose inside a JSON string under constrained decoding. When the model writes a
plain double quote as a quotation mark, the grammar takes it as the end of the string: the text stops there and the
JSON is still valid. A synthetic probe (invented lines, Qwen4, 20 samples each way) cut 5 of 20 JSON paragraphs
off where a quotation began and kept no straight quotation marks at all, against 0 of 20 cut off and 6 quotation
marks per paragraph as plain text. So the quotation counts above are depressed for every version, the quote-led
version most, and some passing paragraphs end mid-sentence (the checks did not look for that). In one rewrite the
model wrote `11` where the quotation marks belonged; the checks failed it as an unsupported number, but the
comparison page still showed failed paragraphs, with a badge. The regex and model habit measures are not affected
by this, but the length figures are slightly low. Later experiments ask for prose as plain text with members' lines
referenced by number and filled in by code (`LLM.text`, `experiments/observer_wrapped`).
