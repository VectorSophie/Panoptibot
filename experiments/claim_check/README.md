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
