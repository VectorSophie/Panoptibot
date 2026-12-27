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

`observer drop|regenerate|edit|approve|refresh --week W [--item KEY] [--note TEXT]`.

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

## 6. Not yet

- Posting, a Discord preview command and publication scheduling, which need authorisation.
- Learned selection and learned interestingness, which need editorial feedback first.
- Chronicle significance, Culture Atlas roles, and Lore origins with adoption chains in the prose. The data for
  adoption is computed, but the narrator does not use it yet.
- Images beyond charts.
