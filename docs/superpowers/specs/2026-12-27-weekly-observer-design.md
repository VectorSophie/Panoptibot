# The Weekly Observer: design (spec 3, first part)

Status: implemented as private drafts on the GPU host (2026-12-27). Not deployed to Discord, and nothing is posted.
Publishing needs a separate authorisation. This document records the design. Measured results are in the DEVLOG.

## 1. Purpose

The Weekly Observer is Panoptibot's main recurring experience: a weekly account of the server that someone who was
there enjoys reading, and that tells someone who missed it what happened. It should get better as coverage and the
analytical products (Chronicle, Lore Evolution, Culture Atlas) mature. This first version uses only what exists
already: the filtered views, the conversation graph with its subtopics and judged relations, and lore statistics.

Priorities, in the admins' order: entertainment, accuracy, originality, usefulness, intelligence. Accuracy is a
precondition for any factual claim. Entertainment decides which substantiated observations are chosen and how
they are told.

## 2. Four classes of information

Being able to see something does not make it publishable. The design keeps four classes apart:

| class | what | where |
|---|---|---|
| stored | what the foundation records under the scope gate | Postgres, behind the views |
| analysed | what the local pipeline may compute over | GPU host, local models only |
| private review | issue drafts with quotations, screen verdicts, scores, reasons | `OBSERVER_DIR` on the GPU host (0700/0600) |
| publication | an approved issue | nowhere yet: posting is not implemented |

A candidate moves from analysed to private review only through the sensitivity screen. It moves from private review
to publication only after an admin approves, and only once posting is authorised.

## 3. Pipeline

`panoptibot-analysis observer build --week YYYY-Www`. A week runs from Monday 00:00 to the next Monday 00:00 in
`SERVER_TZ`.

1. Facts (`observer/facts.py`) are computed deterministically from the views and the graph. Each fact carries the
   exact values a writer may state, the people and messages it rests on, and a sentence on how it was computed.
   Baselines use only earlier weeks.
   - Volume against the server's whole history (rank among all weeks) and the 8 weeks before. The clock (busiest
     hour and day, night share, the longest server-wide silence).
   - Newcomers and returns after 21 days or more (an inactivity gap, because lurkers read without posting).
   - Rises in a member's own activity. Drops are never reported, because someone going quiet is their business.
   - Most-reacted messages, the busiest reply pair, first-ever replies between two people, and milestones (the
     server's 50,000th messages and a member's 10,000th).
   - Lore terms. One year ago this week.
2. Lore (`observer/lore.py`): terms (words, word pairs, emoji) whose uses in the week exceed what the server's past
   predicts. The prediction is the posterior rate from past uses, with wordfreq's general frequency as the prior
   (spec 1, section 11). The score is the Poisson tail. Specificity (server rate over general rate) separates the
   server's own expressions from ordinary words used more. Origins are always "first observed".
3. Incidents: conversations active in the week with at least 15 messages inside it. Conversations of 150 or more
   messages are presented by their level-1 subtopics. The coherence audit found most of them to be long single
   sessions that drift between topics, and subtopics are the decided navigation layer.
4. The sensitivity screen (`observer/editor.py`). The local model (Qwen4, thinking) reads each incident's excerpt,
   or each quoted message with its neighbours. It excludes exchanges centred on health, mental health, self-harm,
   grief, trauma, family, romance or sex, real conflict between members, personal disclosures, private details,
   humiliation or illegal activity, and it can strike single lines from an otherwise publishable exchange. A failed
   call counts as not publishable.
5. The entertainment read: the local model rates each publishable incident from 0 to 3, gives a one-line hook and
   picks up to four lines worth quoting.
6. Selection, a provisional heuristic recorded per candidate. It combines statistical interest and the read with
   novelty against the last four issues, diversity (budgets per kind and per featured person) and a floor. A quiet
   week therefore gets a short issue instead of padding. The volume and clock facts always open the issue as the
   ledger.
7. The narrator (`observer/writer.py`): a dry, seemingly omniscient, mildly unimpressed observer. The prison and
   Panopticon origin appears at most once an issue. It may exaggerate for an obvious joke and may not invent.
8. The verifier enforces this:
   - every number in a section must be one of its item's values;
   - every quotation must be a line the screen allowed;
   - every member named must be one of the item's people;
   - banned constructions, em dashes, emoji and exclamation marks fail.

   A failing section is rewritten once with its problems listed, then dropped.
9. Rendering (`observer/render.py`):
   - plain statistical charts (messages per day against the usual range, the clock against the usual clock, the
     featured terms over the whole history);
   - the Discord messages (at most 2000 characters each);
   - a review page with the evidence beside every section (values, method, quoted lines, screen verdict, read,
     score), everything considered and left out with the reason, coverage, provenance and the review log.

## 4. Review workflow

`observer drop|regenerate|edit|notes|approve|refresh --week W [--item KEY] [--note TEXT]`.

The review pages record marks, all optional (an unmarked item is not approval):
- the issue as a whole: captures the week, narrator and humour (0 to 3), the screen kept out too much, incidents
  worth including that are not there at all;
- per section: keep, drop or edit; funny; accurate; uninteresting; repeats earlier issues; facts right but
  interpretation wrong; should not be featured (missed by the screen); a note. Each section also lists the kinds
  of claim it makes that the verifier cannot check;
- screened-out candidates, ten first: those where a second, sampled screening disagreed (`observer
  second-opinion`, a model opinion stored apart from labels), then judgement-call categories only, then a single
  category; right or wrong;
- near misses: the publishable candidates that came closest, with "should have been in".

Lore, Chronicle and Atlas pages take marks too (an expression's reading, an event's importance, a page note). The
marks stay in the browser until saved as a file; `panoptibot-analysis notes --file F --who NAME` stores them, with
the issue or beside the report. A privacy withdrawal removes notes about withdrawn material, and report runs prune
notes whose item left the views. `observer snapshot --name N` freezes the drafts as a baseline, and `observer build
--variant N` writes improved variants beside them; both are covered by the privacy refresh and shown read-only. A
private index (`index.html` in `OBSERVER_DIR`) links everything.

- Drop removes a section. Regenerate rewrites it with the editor's note. Edit replaces it with the editor's text,
  which is still checked, with the problems shown, though the editor decides.
- Approve records an approval after a final privacy check and posts nothing.
- Every action is logged with its note. The notes are the beginning of editorial supervision, and a few weeks of
  them are not enough to train anything.

Privacy follows the source. Every observer command first re-checks the evidence of every stored draft against
`v_messages`. A section or candidate whose evidence was deleted, withheld after an opt-out, or left scope is
withdrawn: its text, title, quotations and reasons are removed from the stored draft, and approval is refused until
the issue has been reviewed again. Drafts are private files, not analysis tables. If they move into the database
when publishing is designed, their columns join `analysis.forget` like every other derived text.

## 5. Acceptance criteria

Automated, measured on every build:

- every published number, quotation and name is traceable (verifier pass rate, sections dropped);
- the sensitivity screen ran on every quotable candidate, and its exclusions are listed;
- a deleted evidence message withdraws its section (tested);
- files are private (tested);
- cost: time and LLM calls per issue.

Only human review can judge these, and model judgements are not a substitute:

- whether the issue captures the week, and whether members would recognise it;
- whether the humour works without invented context;
- whether the most interesting material was surfaced;
- whether the screen let anything through that should not appear (false negatives), or kept out harmless material;
- whether repetition across weeks is under control.

## 6. Review of the pipeline (2026-12-28)

What the first five drafts (2026-W48 to W52) show about the pipeline itself, before anyone has judged their humour.

Why nine items and similar lengths. The selection has fixed budgets: 4 incidents and 5 facts, at most 2 facts of a
kind and 3 appearances per featured person, plus the ledger. A week has 190 to 300 candidates, so after the screen
both budgets fill above the floor (0.35): every issue but W50 had 9 items (W50 had 8 because only 3 incidents
cleared the read). The writer is asked for 40 to 120 words per section and the verifier accepts 20 to 160; 10
sections of about 80 words give the 750 to 870 words observed. Artificial constraints, then:

- the budgets are constants, not a response to the week, and the floor rarely binds because fact interest and
  incident scores are on different, hand-set scales (each fact kind computes its own interest; the incident score
  weights the read at 0.45 and size, people, reactions and laughter at the rest);
- the per-kind and per-person caps and the repeat penalty (x0.3 within 4 issues) are taste, not measurement;
- section length is set by the prompt, not by how much there is to say.

These are the right knobs to set from the review notes, not before them.

What the checker verifies. It checks form, not meaning: digits against the item's values, double-quoted text against
the allowed lines, member display names against the item's people, and banned styles. It does not check:

- claims about relationships or causes ("replied", "started", "because", "after which"), mental states, or
  historical interpretation ("again", "for the first time", "since");
- superlatives and totals ("most", "nobody", "the only");
- numbers in words ("two", "twice", "half"), names other than display names (nicknames, first names), attribution
  of a correct quotation to the wrong person, or single-quoted and paraphrased quotations.

A lexical count over the passing sections of the five drafts (a proxy, not an error rate): of 254 sentences, 81
contain nothing the checker examines; 102 contain cue words for an unchecked claim type (40 superlatives or totals,
40 spelled-out numbers, 24 relational verbs, 21 historical markers, 5 mental-state verbs). Whether those claims are
true is for the review to say. The next step, after the review gives a reference set, is a claim-level check: split
a section into atomic claims and have the local model mark each as supported by the item, an evident joke, or
unsupported, measured against the reviewer's accuracy marks before it gates anything. Deterministic additions first:
spelled-out numbers, attribution of quotations, and superlatives needing a supporting value.

W48's first pass. In the five-week rebuild, W48's whole-issue reply covered only the first 3 of its 10 items; the
other 7 were written one at a time, which counted as first-pass failures (2 then failed again and were dropped).
Eight repeats of the same call on 2026-12-28 returned all 10 sections every time (4 without thinking, 4 with), so
the short reply did not reproduce. Two of eight thinking replies under the old 12,000-token cap hit it (thinking
used 8,300 to 12,000 tokens), which sends the writer to its fallback, so the cap is now 24,000. The writer now
records each whole-issue call's finish reason, token count and sections returned and matched, so a recurrence will
say what happened.

Structural repetition (preliminary admin feedback, 2026-12-28: the five headlines follow one formula, W49 and W50
most alike). Measured on the frozen baseline with content words masked: all five headlines are three-part lists
(two commas and an "and"); the ledger section opens "N things in N" in three issues; 86 of 255 sentences begin with
"the", "this" or "it"; 21 four-word phrases recur in three or more issues and 4 in all five. Cause: the writer is
given nine items and asked for one headline, and it saw earlier issues' openings but never their headlines. The
writer now sees earlier headlines, is asked for a headline about one thing, and list headlines are flagged
(`headline_lists`). Variants are built beside the frozen baseline (`variants/headlines-v2`) for comparison; the
narrator's voice is otherwise unchanged until the review.

Editorial correction (admins, 2026-12-29, after their own reading). The drafts read as AI-written, overproduced and
too long, and the earlier assessment was too generous. The admins want a casual, occasionally sarcastic recap by
someone who knows the server, about 200 to 400 words for an ordinary week (some weeks much shorter). Members' own
wording should carry the humour, and the charts should carry the statistics. The full list of habits to drop is in
the [style experiment](../../../experiments/observer_style/README.md). Its comparisons on the five frozen weeks
point at three causes:
- the voice prompt (a theatrical, omniscient warden who treats trivia with disproportionate seriousness, with one
  number-and-reversal example sentence);
- the structure (nine fixed items, each a headed 40 to 120-word section asked to say why it was funny, opened by a
  ledger of numbers the charts already show);
- the editor's hook, which the writer was told to use, so jokes arrive pre-explained.

Reasoning mode is not a cause: without it the writer breaks the fact checks and still shows the habits. A cohesive
recap from the selected material, under a style guide with no example passage, cut the model-judged share of
paragraphs with a listed habit from 93% to 38% (14% for the understated version), and numbers in prose from 9.5 to
about 2.5 per 100 words. These are proxies. The admins choose from a blind comparison of eight versions per week
in the review bundle. Production keeps the old writer until then; the baseline is unchanged.

Review of the comparison (admins, 2026-12-29). None of the eight versions is approved; the plain one is the closest
start. All of them still write artificially, compress transcripts and narrate needlessly. The admins asked for the
architecture to change rather than the style guide: establish the specific observation that makes a conversation
worth including before anything is written (an interesting conversation needs no summary), reject candidates without
one, and build the issue from independent pieces in the format each suits, some with no generated prose at all,
toward the original ambition of a weekly community Wrapped. The [publication experiment](../../../experiments/observer_wrapped/README.md)
tries this with four approaches on the same frozen input (minimal, discovery-driven, casual editorial, and ranked by
pairwise comparison), as cards rendered for review and as Discord messages. It also traced the comparison's defects
(paragraphs cut off at a quotation, `11` as quotation marks) to prose generated inside JSON strings, and the W52
message count difference to a draft built before the week ended. Production still keeps the old writer, and the
originals and every earlier variant are kept.

Choice of approach (admins, 2026-12-30). Approach A (minimal) is the default direction: minimal generated prose,
short contextual introductions, the members' original exchanges, statistical observations and historical
comparisons, charts, compact cards that read on their own, short names where unambiguous, a restrained presentation
that lets discoveries speak for themselves. Selection is to improve independently of the presentation, without
inheriting the first drafts' fixed quotas, toward more analytical discoveries over time: historical callbacks,
individual habits, cultural developments, unusual interactions, changes against earlier behaviour. Implemented the
same day as `observer build`'s default layout (`panoptibot/observer/minimal.py`, the experiment's
[follow-up](../../../experiments/observer_wrapped/README.md#after-the-admins-chose-approach-a-2026-12-30)): the
selection compares conversations with the admins' own reference examples, since absolute ratings, listwise choice
and pairwise strengths against synthetic controls did not give a stable bar; facts are chosen by interest, novelty
and one per family. The W48 caption error the admins found (a return after several months called a first message) was a
template keyed on the fact's kind; captions are now keyed on the fact's identity. The first drafts' prose remains
available as `--layout sections` and in the baselines.

Screening, found 2026-12-30. For a fact quoting a single message the screen saw the message with its neighbours, and
the line numbers it excluded were applied to the fact's own numbering, so excluding the quoted message itself
excluded nothing; four draft sections quoted such a message, two of them among the admins' three cases. Separately,
the editor's read saw screened-out lines and its hook went to the writer, as did generated titles and descriptions
written from the whole conversation; the local model reads four more draft sections as paraphrasing screened-out
lines through that route. Exclusions are now recorded and applied by message id, and no step that writes published
text sees screened-out lines or text generated from material the screen did not see.

## 7. Analytical reports: limits and changes (2026-12-28)

Lore Evolution.
- Ours or everyone's: specificity compares the server with wordfreq, whose data predates 2022, so recent internet
  slang, new game and show names and elongated spellings all look like the server's own. Each expression now carries
  origin evidence (an elongated general word; several first users within 14 days, suggesting it arrived from
  outside; or one or two first users and later spread), and `lore --classify` adds the local model's reading of
  whether it is known outside the server (only the expression is sent; a model judgment). Of 1,077 qualifying
  expressions the model read 490 as internet slang or memes, 126 as names of media, products, people or places, 102
  as general words, 93 as foreign words, and 266 as unknown to it, the likeliest to be the server's own.
- Order is not influence: the "likely seen from" column became "last earlier user in that channel", and the report
  compares adoption rates of exposed and unexposed active members (exposed: it was used by someone else in a channel
  they posted in during the previous two weeks). Pooled over all expressions, 2.08 against 0.79 adoptions per 100
  person-weeks (2.6 times). That is consistent with spread inside the server but observational. "Whose uses came
  just before" now shows the count expected from each member's share of uses beside the raw count.

Chronicle.
- Unequal horizons: significance now counts only evidence within 14 days of a conversation's last message;
  conversations whose horizon has not passed (886 of 2,443 on 2026-12-28) are shown but not ranked or correlated.
  Spearman between prominence and significance over the 1,557 complete ones: 0.24.
- The sleepers: the four of 2026-12-27 and the three under the fixed horizon were all 3-message conversations whose
  significance rested on a single model-judged `references` relation (confidence low or medium). 90 of the 100
  conversations with any evidence have exactly one piece. A sleeper now needs at least two independent pieces, which
  leaves none today: the honest answer until the graph covers more history. The report shows each sleeper's cited
  messages on both sides.
- Two objectives: prominence is observable when a conversation ends, significance only after its horizon. Their
  weak correlation says they measure different things, so they can be separate targets: an immediate-interest model
  for the Observer (labels: editorial review marks) and a significance forecast (labels: evidence within a fixed
  horizon, features as of the conversation's end, training and test separated in time; proposal 3.3 in the model
  program). They should not share a label.

Culture Atlas.
- Raw reply weight mostly measures activity. Each month now lists the ties most above expectation (lift: observed
  weight over what both members' total sending and receiving would give at random, shown from a weight of 5).
- Changes are now measured against each member's own earlier months (robust z on the median and MAD, at least 4
  earlier months with 50 or more messages, |z| at least 2.5): 53 such member-months over the history. They describe a
  change, not its reason, and a member's quiet month is never reported in the Observer.

## 7a. Discovery families, the screening policy and reference sensitivity (2026-12-30)

Discovery families (`findings.py`, measured in [experiments/discoveries](../../../experiments/discoveries/README.md))
are explicit computations over the whole archive, each with its evidence, comparison and method. The minimal
layout offers the publishable ones as candidate facts: computed on the history before the week's end, an event
(a callback, a record) counts in its week and a standing pattern (a reply habit, a ritual) in the week it first
crosses its threshold, at a strength floor of 0.5; their evidence is screened like any fact, captions are
deterministic, and the usual rules apply (one per family, novelty against the last four issues, no quotas).
Reaction habits, drift and shifts stay on the private discoveries page; repeated calls to do something together
are offered only when one finally drew people.

Screening: every candidate the main screen passes is screened twice more, sampled. A repeat that dissents while it
or the main screen names a severe category (health, mental health, self-harm, grief, trauma, private details,
illegal activity) excludes the candidate, or the lines it names; editorial disagreements stay with the main screen
and are flagged for review. An independent regression audit covers both 2026-12-30 leak mechanisms. Drafts built
before the fix are contaminated historical baselines: never approvable, never selection history.

References: the two W51 examples remain temporary anchors. The rule is noisy from run to run (a rerun agreed with
the drafts at Jaccard 0.0 to 0.8 per week), so a single week's choice, or an empty week, is weak evidence on its
own; [details](../../../experiments/observer_wrapped/README.md#reference-sensitivity-the-screening-policy-and-discoveries-2026-12-30-after-the-approvals).

## 8. Not yet

- Posting, a Discord preview command and publication scheduling, which need authorisation.
- Learned selection and learned interestingness, which need editorial feedback first.
- Chronicle significance, Culture Atlas roles, and Lore origins with adoption chains in the prose. The data for
  adoption is computed, but the narrator does not use it yet.
- Images beyond charts.
