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

## After the admins chose approach A (2026-12-30)

The admins preferred approach A (minimal) and made it the default direction; it is now `observer build`'s default
layout (`panoptibot/observer/minimal.py`). The four variants above stay as they were reviewed.

Captions. The W48 minimal draft called a member's return after several months their first message ever: the templates
were keyed on a fact's kind, and kind "people" holds a newcomer, a return or a surge. Captions now live in
`cards.caption`, keyed on the fact's identity, with a synthetic case for every identity `facts.py` can produce. The
audit of every fact candidate in the five weeks found the old templates wrong or silent on six: the W48 return
(shown), a surge (would have read "first message ever"; not selected), four first replies between two members and
one server milestone (dropped because their fields did not fit), and one `year_ago` whose cited message was the
first use of a rising term, older than the week (the fact now cites only messages from that week). The archive
covers the server from its first day (153 of 166 channels have their first archived message within a day of their
creation, the rest within 30; one five-day gap, in October 2025), so "first" and "in N days" claims are real
history, limited only by excluded channels and withheld members.

Selection without absolute scores (`rank.py`, the five frozen weeks, 6,880 short calls). Every candidate was shown
the same way (members' lines, or a fact's caption), with controls: four synthetic mundane exchanges and two dull
synthetic statistics, the same every week, and per week the two duller conversations the discovery step rejected.

| week | pool | absolute (strength 2+) | listwise, majority of 3 | Bradley-Terry vs controls, 0.8 | calibrated bar | beats the admins' example both ways |
|---|---|---|---|---|---|---|
| W48 | 83 | 37 | 13 | 56 | 8 | 6 |
| W49 | 65 | 26 | 7 | 47 | 14 | 3 |
| W50 | 89 | 40 | 22 | 75 | 53 | 6 |
| W51 | 55 | 17 | 8 | 34 | 10 | 2 |
| W52 | 81 | 33 | 13 | 58 | 36 | 5 |

- Absolute ratings follow the pool's size, and approach D's rule (win half the comparisons) keeps 38 to 73.
- Bradley-Terry strengths against the synthetic controls keep most of every pool: almost anything beats "brb
  dinner". The controls are too weak to be a bar, and calibrating one bar on that scale (fitted, week left out, to
  separate listwise picks from rejected conversations) swings from 8 to 53, so the scale is not stable across weeks.
- Listwise choice kept no control in any week, but it picks a steady 11 to 25 percent of whatever it is shown: on a
  pool of only ordinary items (13 to 17, controls and rejected conversations) it still picked 2 to 4. Its picks
  agree only partly between shuffles (Jaccard 0.37 to 0.57). That is a habit of proportion, not abstention.
- Pairwise answers depend on order: the same pair shown both ways agreed 62 to 70 percent of the time. Asking both
  orders cancels the bias on average and adds noise.
- The admins' two W51 examples: a local model found the first among the candidates (the second only on a
  wider search, see below). Absolute ratings kept the first example; listwise and the calibrated bar did not.
- Compared with the first example in both orders, a candidate counted as above the bar when it won both: 2 to 6 a
  week, varying with the week, and no control passed (winning one order instead let 2 to 4 controls through). That
  is the only bar here a person chose, and it is one example; it is the production rule until the admins' marks
  give more (`references.json`, private, message ids). A wider search found the second example too (publishable, its
  observation had failed a check); with two references a conversation is chosen when it beats at least half.
- The rebuilt drafts (fresh builds after the screening fix, so not the frozen input above): 4, 0, 5, 3 and 7
  conversations for W48 to W52, 11, 4, 9, 7 and 9 cards, 91, 0, 95, 62 and 138 generated words. W49 has no
  conversation above the bar; whether that is right is for the admins' marks.
- Facts in production: statistical interest at or above the floor, not featured in the last four issues, at most
  one per family of fact (an expression card, a people card, a pairs card...), so the number follows how many different kinds of thing happened.

Screening (`screen_check.py`). The screen names lines by their number in the context it saw, and a fact's context
numbers its quoted message and four neighbours either side 1 to 9, while the fact's own lines start at 1. The
numbers were applied to the fact's own lines, so a screen that excluded the quoted message itself (usually line 5)
excluded nothing. In the original drafts 13 facts kept a message their screen had excluded, and four sections
quoted it word for word: W50 section 6, and W52 sections 3, 6 and 7, which includes two of the admins' three
cases. The 2026-12-29 audit missed this because it used the same numbers. Fixed in `editor.screen`
(`unsafe_ids`, from the screen's own context) and everywhere downstream; older stores fall back to excluding all of
a fact's lines. A second route: the editor's read saw every line of an excerpt, screened-out ones included, and its
hook went to the writer, as did the conversation's title and description, which are written from the whole
conversation. Over the 33 original sections whose item had screened-out lines, the local model judged that 8
reveal screened-out content (the four quotations and four paraphrases: W48 section 8, W49 section 8, W50 section 7,
W51 section 10) and that the title, description or hook carried it in 12; in none did the screen's written reason
ask for more than its structured fields. Those are a model's readings, not ground truth; every flagged section is
on the private screening cases page for a person to read. The read and the writer now see neither screened-out
lines nor generated titles and descriptions; the minimal layout never gave them the latter.

The admins' three cases, resolved: W49 section 8 (a conversation): no quotation of a screened-out
line, but the model judges the text alludes to them and the title, description or hook carried them, which is the
description route. W52 sections 6 and 7 (most-reacted messages): each
quoted the very message its screen excluded, the numbering bug. In all three the screen's written reason and its
structured fields agree; the leak was downstream of the screen.

Disagreements between screening runs (the second, sampled opinion on 273 candidates of the original drafts). The
61 disagreements counted on 2026-12-29 are all one direction: the main screen kept the item out and a repeat would
have published it. A reject-on-any-disagreement rule changes none of those. It would add 12 exclusions, items the
main screen let through and a repeat did not, and all 12 were selected in the drafts. By the main screen's own
categories, 8 of them touch a severe area (self-harm, mental health, health, private details, grief, trauma, illegal
activity) and 4 are editorial judgement calls (humiliation, romance, personal disclosure). Whether any of the 12 is
a false exclusion needs a person: the draft review pages mark each with a badge ("a second screening said
not publishable"). Not adopted. Recommended: keep
out on any dissent only where the main screen names a severe category (8 items in five weeks), and decide editorial
ones by the main screen with the review marks.

## Reference sensitivity, the screening policy and discoveries (2026-12-30, after the approvals)

The two W51 references are temporary anchors. `refsens.py` reran the production rule on the drafts' usable
conversations (40, 31, 42, 22 and 43 in W48 to W52) with different reference sets:

| reference set | chosen per week | Jaccard with the same rule's rerun |
|---|---|---|
| both (production) | 5, 2, 4, 3, 5 | 1.0 by definition |
| first example only | 6, 1, 3, 2, 2 | 0.57, 0.0, 0.4, 0.67, 0.4 |
| second example only | 3, 1, 2, 3, 5 | 0.33, 0.5, 0.5, 0.5, 0.43 |
| first plus an ordinary W51 conversation | 2, 2, 5, 2, 5 | 0.4, 0.33, 0.5, 0.25, 0.43 |
| two conversations chosen in other weeks | 1, 1, 1, 1, 1 | 0.2, 0.0, 0.0, 0.33, 0.2 |

The rerun with the production references itself agreed with the drafts' choice at 0.8, 0.0, 0.5, 0.67 and 0.5
(W49: none chosen in the drafts, two in the rerun). So the rule is noisy from run to run: with one discrete answer
per order and a win required in both, a close call flips. Swapping a reference changes the choice about as much as
rerunning does, an ordinary reference did not lower the bar measurably, and references from other weeks (the
model's own earlier picks) made it strictest. W49's empty draft was partly chance. `rejected.html` (bundle, Audit)
lists, per week, every usable conversation left out with its wins, observation and exchange, and every unusable one
with its reason, for the admins to judge whether the rule is too strict. `pairprob.py` tested whether averaging the
answer probabilities over both orders is steadier than discrete wins, two runs each on the rebuilt drafts:

| week | usable | discrete: chosen, run-to-run Jaccard | averaged probability: chosen, run-to-run Jaccard |
|---|---|---|---|
| W48 | 38 | 4 and 3, 0.40 | 25 and 26, 0.89 |
| W49 | 28 | 2 and 1, 0.00 | 19 and 19, 0.81 |
| W50 | 34 | 2 and 2, 0.33 | 21 and 21, 0.91 |
| W51 | 20 | 2 and 4, 0.20 | 12 and 14, 0.86 |
| W52 | 37 | 0 and 0, (both empty) | 20 and 19, 0.70 |

Averaged over both orders, the model prefers most candidates to the references (55 to 70 percent clear 0.5 against
both), and the averaged choice is steady. The discrete rule's strictness therefore comes mostly from requiring two
close calls to fall the same way, not from a stable bar, and the two rules barely agree (Jaccard 0.0 to 0.17). The
production default is unchanged, as asked; a calibrated margin on the averaged probability (a threshold set from
the admins' marks, with abstention) is the candidate replacement once marks exist.

The second reference example has no card because of a style check, not grounding: its observation passed the
grounding check ("supported", strength 2) but ended without punctuation, which the verifier reads as cut off. With
thinking on, the reasoning shares the token budget, so it may really have been cut off; finish reasons were not
recorded then and are now (`discovery.finish`). The check stays as it is.

Screening policy (approved 2026-12-30, in production): every candidate the main screen passes is screened twice more,
sampled; a repeat that finds it not publishable while it or the main screen names a severe category (health, mental
health, self-harm, grief, trauma, private details, illegal activity) excludes it, and a repeat that excludes lines
under a severe category excludes those message ids. Other disagreements stay with the main screen and are recorded
and badged on the review page. The two defects that leaked material are regression tests now
(`tests/test_observer_screen_audit.py`), with an auditor that rebuilds the excluded set from the prompts and answers
alone and a stand-in model that repeats whatever it reads; reintroducing either defect makes them fail. Every draft
built before the fix (both earlier baselines and all 16 variants, 90 issues) is marked as a contaminated historical
baseline: a banner, a bundle label, never approvable, never selection history.

Discovery families ([experiments/discoveries](../discoveries/README.md)) are offered to the minimal layout as optional
candidates; the rebuilt drafts and the comparison with the previous ones are below.

Rebuilt W48 to W52 with the discovery families, the dissent rule and clause-level grounding (the previous minimal
drafts are frozen as `2026-12-30-minimal-drafts`, in the bundle under Earlier drafts):

| week | conversations, before / now (still chosen) | cards before / now | discovery cards | generated words before / now |
|---|---|---|---|---|
| W48 | 4 / 4 (2) | 11 / 9 | 0 | 91 / 85 |
| W49 | 0 / 2 (0) | 4 / 8 | 2 (resurfaced, ritual) | 0 / 37 |
| W50 | 5 / 6 (1) | 9 / 12 | 2 (ritual, repost) | 95 / 122 |
| W51 | 3 / 5 (1) | 7 / 12 | 3 (callback, resurfaced, ritual) | 62 / 101 |
| W52 | 7 / 1 (0) | 9 / 6 | 3 (callback, ritual, prediction) | 138 / 22 |

Discovery candidates per week were 2 to 10 (the families' events in that week, and patterns first crossing their
threshold); 1 to 4 a week were screened out. Of the 19 conversations the previous drafts chose, 4 are still chosen;
7 lost the reference comparison on rerun, 4 had no usable observation this time, 3 fell to a severe dissent and 1 to
the main screen. Most of the churn is the comparison's run-to-run noise, not the new material. Each build took
about 8 to 10 minutes, of which the families about 110 s (computed twice, before and after the week).

## Limits

One sample per approach and week, five weeks, one model for most of it. Every judgement above that is not a count
(worth including, strength, grounded, the pairwise preferences) is the local model's, not a human label. The excerpts
of large conversations are partial (54 lines at most), so discovery can miss what is outside them.
