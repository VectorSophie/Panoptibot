# Discoveries

Analytical families that look for things ordinary Discord analytics would not show. The code is
[`panoptibot/observer/findings.py`](../../panoptibot/observer/findings.py) (runtime: the minimal Weekly Observer offers
the publishable families as candidates); this directory runs every family over the whole archive and measures how
many findings each would produce by chance.

- `run.py` writes every finding (evidence ids, values, comparison, method) to `OBSERVER_DIR/discoveries.json` and a
  private browser page, `discoveries.html` (in the review bundle under Reports): per family the strongest findings
  and four random ones, with their original messages, a timeline and the statistics, and marks for the admins.
- `calibrate.py` reruns four families on shuffled copies of the archive (seeded, three repeats).

Every number below is an aggregate. The findings themselves, their messages and the admins' marks stay in private
storage. No family uses a generative model, and none of these results is a human judgement of interest: that is
what the marks on the browser page are for.

## Data

The families read the filtered views through `facts.History` (416,887 visible messages on 2026-12-30, from the
start of the archive, 2025-10-20), so they cover the whole archive, not only the periods with reconstructed
conversations. Families that would need conversations (links between distant conversations, recurring incidents
as conversation clusters) wait for stage 1 and 2 coverage; for now distant connections come from replies, links,
phrases and reposts.

## Families, 2026-12-30

| family | what is measured | comparison | findings | by chance | people | seconds |
|---|---|---|---|---|---|---|
| callback | a reply to a message 30+ days old (or a link to one 7+ days old) | explicit evidence | 55 (17 to their own message) | not needed | 15 | 0.1 |
| resurfaced | a rare phrase, used at least twice (two people, or revived by someone else), silent 90+ days with its rarest word near-absent, then back | the phrase's and the word's absence | 170 | not measured | 16 | 2.7 |
| habit | a member's expression in replies to one kind of situation (question, link, image, laughter, shouting, long message, being mentioned) | one-sided Fisher against their other replies, and the same situation's replies from everyone else | 36 (7 members) | 5, 4, 2 | 7 | 10.5 |
| ritual | an expression concentrated on one weekday, or the same fortnight of two years | binomial against the server's weekday mix | 25 | 4, 6, 5 | 17 | 18.2 |
| record | a new all-time record when it happens: echo chain, jinx, two-person rally | the previous record | 3 | 2, 2, 2 | 4 | 0.9 |
| attempt | repeated calls to do something together, with how many others posted in the next twenty minutes | earlier calls for the same thing | 6 | not measured | 10 | 0.4 |
| repost | the same link posted again 30+ days later | explicit evidence | 273 (180 by the same person) | not needed | 15 | 0.1 |
| reaction | an emoji one member gives one person far more than their habits predict | Poisson against reactor's emoji use times their share to that person | 25 | 0, 0, 0 | 11 | 0.0 |
| drift | the words around an expression, early half against late half of its uses | Jensen-Shannon against random splits (z of 6 or more) | 10 | in the method | 0 | 6.8 |
| prediction | a claim of having called it, linked to the same person's earlier forecast sharing two uncommon words | the person's forecasts in the window | 4 | not measured | 2 | 1.2 |
| shift | a member's month against their own earlier months: typical hour moved 3+ hours and further than any earlier month, a new home channel, more people replied to | the member's own earlier months | 14 (10 hour, 2 channel, 2 reach) | not measured | 9 | 1.8 |
| spread | an expression taken up more often by people who had seen it than by people who had not | the same comparison for common words, which cannot have been learned here | 1 (2,351 before the calibration) | built in | 7 | 10.7 |

By chance: findings on shuffled archives. Habits shuffle each member's reply targets among their own replies;
rituals move every message by a random -3 to +3 days; reactions shuffle each reactor's emoji; records shuffle message
order within each channel and day.

## What the numbers say

- Habits and rituals stand well above chance (36 against 2 to 5; 25 against 4 to 6), so most are real
  associations, though roughly one in ten habits and one in five rituals could be chance at these thresholds.
- Reaction habits are the strongest signal (25 against none) and the most personal: they describe a habit
  between two people, so they stay on the private page and get no card.
- Records also happen in shuffled data (2 a run): a record is a milestone, true by construction, not evidence of
  structure. That is fine for a card that says so.
- Spread is a negative result. Before calibration 2,351 expressions looked as if they spread by exposure; the same
  comparison on common words shows the pattern for almost everything, because people active where an expression
  circulates are more active in general. One expression clears the common-word bar. The Lore Evolution report's adoption and
  borrowing statistics should be read with this in mind.
- The first resurfaced rule kept 962 phrases; "someone present at the first use brought it back" was true for 85%
  of them, because in a small server nearly everyone is present. Requiring a phrase that was already shared before
  its silence keeps 170.
- Rituals at first counted bursts (one busy Friday); requiring four distinct weeks on the day and a binomial
  surprise cut 230 to 25.

## Safety and presentation

- Described behaviour only: what was said, when, in reply to what. No family infers feelings, character or
  relationships, and none reports a member's activity dropping.
- Evidence messages go through the same screen as every other candidate before anything is quoted.
- Not for cards: shifts (a change in one person's routine; shown privately for the admins to judge first),
  reaction habits (a habit between two people) and drift (often a change of topic, not of
  meaning). Repeated calls to do something together are offered only when one finally drew people; a list of
  unanswered calls could embarrass the caller.
- Per-person families (habit, prediction, callback) name a member; their captions state the counts and the
  comparison and nothing about why.

## Failure cases to watch

- Habit: situations correlate with channels (a links channel), so a habit may be a channel habit; copypasta and
  bot-like replies; an expression copied from the answered message is excluded, but a paraphrase is not.
- Ritual: an external weekly schedule (a show, a game reset) produces a real ritual with an outside cause.
- Resurfaced: a game or product name coming back with its topic; the near-absence of the rarest word during the
  gap catches most of these.
- Attempt: calls are matched by phrasing and grouped by their most uncommon word, which is not always the
  activity; "answered" means other people posted, not that they joined.
- Prediction: the person's own claim; whether the forecast came true is not checked.
- Callbacks need the reply feature; links to old messages found none in this archive.
