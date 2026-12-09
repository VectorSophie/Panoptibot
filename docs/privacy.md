# Privacy

What Panoptibot keeps about the server and its members, written for members. The binding version is
[spec 1, section 7](superpowers/specs/2026-12-09-panoptibot-2-foundation-design.md#7-data-scope-and-privacy-the-gate);
once 2.0 runs, `/privacy show` prints the live policy from `scope.toml`.

## Today (v1)

v1 is down and stores nothing new. While it ran, it kept message metadata (author, channel, time, length, emoji,
replies, mentions, reactions) in a Neo4j graph, extracted words and phrases into daily log files, and approximate
online sessions from presence updates. It stored message text only for members who switched on Copycat history.
Logs were deleted after 30 days.

## 2.0 (gate code implemented, not yet deployed)

The gate and the filtered views described here are implemented and tested, but not yet deployed. Until the bot
runs, none of it applies to real data.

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

**One enforcement point.** Analysis, search indexing and training read only filtered database views that apply
all of the above. The read-only account used for training can read nothing else.
