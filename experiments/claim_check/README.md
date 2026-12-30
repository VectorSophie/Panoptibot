# Claim verification on synthetic cases (bounded experiment)

Started 2026-12-30, while the admins' review marks are outstanding. Human marks are still what measures real
editorial accuracy; these cases test only whether a checker catches specific kinds of unsupported claim, and their
results are kept apart from human judgements.

`cases.py` holds ten invented scenarios (short exchanges with times, and counted values; no server content). From
each, templates make a faithful statement and a perturbed one per kind, so every label is known by construction:

| kind | faithful | perturbed |
|---|---|---|
| attribution | who said or did it | the two people swapped |
| number | a counted value | the value changed |
| order | which came first | reversed |
| cause | one thing followed another | one caused the other (a reason nothing in the lines gives) |
| first | back after N days (three scenarios) | called their first message ever (the W48 caption error) |

86 cases: 43 faithful, 43 perturbed. `run.py` puts each through two checkers: the writer's deterministic verifier
(numbers against the values, names against the item's people; style and length left out) and the local model
(Qwen4-35B-A3B, temperature 0), which reads the lines and values and says whether the sentence is supported and, if
not, which kind of claim fails, with and without thinking.

## Results (2026-12-30)

Perturbations caught, and false alarms on the faithful statements:

| checker | attribution | number | order | cause | first | false alarms |
|---|---|---|---|---|---|---|
| deterministic verifier | 0 of 10 | 9 of 10 | 1 of 10 | 1 of 10 | 0 of 3 | 2 of 43 |
| model, no thinking | 10 of 10 | 10 of 10 | 10 of 10 | 10 of 10 | 3 of 3 | 1 of 43 |
| model, thinking | 9 of 10 | 10 of 10 | 8 of 10 | 4 of 10 | 3 of 3 | 4 of 43 |

- The deterministic verifier does what it was built for (numbers and names) and nothing else; its one order and
  cause "catches" and its false alarms are the same thing, a time in a line ("9pm") that is not among the values.
- The model without thinking caught every perturbation. With thinking it was more lenient about causes (it seems to
  reason its way to a plausible reason) and raised more false alarms, so the claim checker should run without it.
- The model named the right kind of problem for most catches (attribution 9, order 8, number 6), and called the
  first-ever claims "none" even when it caught them.
- These sentences are short, carry one claim each and come from templates. Real recap sentences combine claims and
  paraphrase, so these numbers are an upper bound on what the checker will do on real text.

172 calls, 271 model-seconds. Results in `OBSERVER_DIR/claim_check/claim_check.json`.

## Harder cases (2026-12-30, later)

26 hand-written cases (`cases.HARD`, all invented), 13 supported and 13 not: mixed sentences with one false claim,
ambiguous attribution, indirect causes, historical scope ("first ever" when the record starts after the server
did), and humour that does or does not assert something beyond the lines. Checked by the no-thinking model on whole
sentences (two runs, to see run-to-run variation), and with each sentence split deterministically into clauses at
semicolons, colons and joining "and" (1.38 clauses per sentence), every clause checked on its own:

| kind | whole sentence, run 1 | whole sentence, run 2 | clauses |
|---|---|---|---|
| mixed (4 unsupported, 2 supported) | 0 of 4 caught, 0 false alarms | 1 of 4, 0 | 4 of 4, 0 |
| ambiguous (2, 2) | 2 of 2, 0 | 2 of 2, 0 | 2 of 2, 0 |
| indirect (3, 2) | 3 of 3, 0 | 2 of 3, 0 | 2 of 3, 0 |
| scope (2, 3) | 1 of 2, 0 | 1 of 2, 1 | 2 of 2, 1 |
| humour (2, 4) | 2 of 2, 1 | 2 of 2, 1 | 2 of 2, 1 |
| all (13, 13) | 8 of 13, 1 | 8 of 13, 2 | 12 of 13, 2 |

The whole-sentence check misses a false claim sitting next to a true one: it answers for the sentence, and the
true part carries it. Checking clauses fixes the mixed cases at no cost in false alarms here. Temperature 0 is not
deterministic on this server (batched inference), so single runs move by a case or two. The rules verifier still
catches numbers only. These are synthetic cases written by the same hand as the checker's prompt, a small set, and
not evidence of production reliability; human marks stay separate. Next: the clause split before the verifier for
every generated sentence (the minimal layout writes one or two per issue).
