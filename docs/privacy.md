# Privacy

What Panoptibot keeps about the server and its members, written for members. The binding version is
[spec 1, section 7](superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md#7-data-scope-and-privacy-the-gate);
once 2.0 runs, `/privacy show` prints the live policy from `scope.toml`.

## Today (v1)

v1 is down and stores nothing new. While it ran, it kept message metadata (author, channel, time, length, emoji,
replies, mentions, reactions) in a Neo4j graph, extracted words and phrases into daily log files, and approximate
online sessions from presence updates. It stored message text only for members who switched on Copycat history.
Logs were deleted after 30 days.

## 2.0 (live since 2026-12-10)

The gate and the filtered views described here have applied to real data since 2026-12-10, when the bot was
deployed and the admins' approved scope opened the gate.

**Collected**, only in the channels listed in `scope.toml`: messages, edits, deletions, reactions, replies,
mentions, attachment metadata (files are not downloaded), and channel and member metadata.

**Never collected:** DMs, voice, presence, channels outside the list, the text of bot messages, and the text of anyone
who opted out.

**No text until the gate opens.** Until both admins approve `scope.toml` and the bot has posted it and waited
the notice period (set in the scope as `notice_days`; `/privacy show` prints the live policy), only metadata is stored. The database refuses message text for any message not
cleared for it.

**Where it goes.** The bot host and the admins' GPU machine, over a private Tailscale network.
No external APIs. Models are downloaded, never uploaded, and trained weights are never published.

**Opting out** with `/privacy optout` removes the text of all your messages, removes them from search, and leaves
you out of every per-person output (awards, digest, profiles, the social graph). Message metadata (who, where, when) stays in the database but is excluded from
every analysis view. Mentions of you in other people's messages remain, because those messages are theirs.
`/privacy optin` turns collection back on. A model that was already trained on your messages is not
untrained; it is replaced at the next retrain.

**Deleted messages** are removed within one weekly verify cycle, or immediately if the bot sees the delete.

**Derived data** (spec 2, in use since 2026-12-17). Panoptibot groups messages into conversations and keeps titles,
short descriptions and search vectors made from them. These follow the messages they came from: when a message is
deleted, withheld after an opt-out, or its channel leaves scope, its derived rows are removed in the same database
transaction that purges its text, the titles and model explanations of its conversation are cleared, and its search
vector is deleted within minutes. An edit clears what was generated from the old text and it is regenerated the
next night. Model explanations are deleted after 30 days in any case, and the models' internal reasoning is never
stored. Admin corrections and audit proposals hold message ids only. `/recall` sends an admin's query to the GPU
host to be embedded there (it is never logged or stored), and its results quote messages live from the filtered
views, so anything deleted or withheld since indexing never appears.

**What may be published** (in development, nothing is published yet). Panoptibot separates what it stores, what it
may analyse, what admins may review privately, and what may be published. The Weekly Observer is drafted privately
on the analysis machine. Before anything can be quoted, a local model screens it, conservatively. Exchanges about
health, grief, family, romance, conflicts between members, personal disclosures or anything humiliating are left
out, not softened. Only admins see drafts. Nothing is posted without an admin's approval, and posting itself is not
switched on. When a message is deleted or withheld, any draft section resting on it is withdrawn and its text
removed. Statistics never report a person's activity dropping.

**One enforcement point.** Analysis, search indexing and training read only filtered database views that apply
all of the above. The read-only account used for training can read nothing else.

## This repository is public

The code is public; nothing about the server may enter it. That covers message text and paraphrases of it, member,
channel and topic names, draft headlines and observations, admins' queries and feedback, message ids, and figures
about an identifiable member. Tests and documentation use synthetic examples (placeholder names, invented words),
labelled as such. Private regression cases, observations, ids, quotations and editorial feedback stay in private
storage on the analysis machine, outside tracked files.

Private details did reach the public history three times (2026-12-28 and twice on 2026-12-30). The branch they
were on was rewritten on 2026-12-30; commits that are no longer on any branch can stay readable by their hash on
the hosting service until it purges them, and existing clones keep them until they are re-cloned. Since then
three checks run before anything leaves a machine:

- `dev/privacy_check.py`, installed as the pre-commit and pre-push hooks (`git config core.hooksPath dev/hooks`) and
  run by `dev/check.sh`. Generic rules catch Discord ids, message links, webhooks, tokens, keys, addresses, home
  directories and private files. Private lists, built on the analysis machine by `dev/privacy_build.py`, catch member
  and channel names, server vocabulary, any phrase from the archive, the generated titles and the private lab files
  (stored only as hashes), and figures that appeared in draft facts. Pre-push checks every commit being pushed and its
  message, not just the final state. Findings print as file, line and category, never the matched text.
- `dev/privacy_review.py`, a local model reading every outgoing line for what lists cannot catch, such as a
  paraphrase of a conversation. Pre-push runs it when the model is loaded and blocks on a flag; a skip is logged.
- The check is separate from the code that wrote the change, and a false positive is cleared only by a private
  allow-list entry with a reason.
