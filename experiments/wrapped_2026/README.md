# 2026 Wrapped (special edition)

The admins asked on 2026-12-31 for an annual retrospective, built quickly from the existing infrastructure and
reviewed privately before anything is posted. This directory builds and posts it; nothing here is imported by
runtime code. The public edition went to the wrapped channel at 22:00 KST on 31 December 2026.

## What it builds

`build.py` reads the views through `facts.load` (plus sticker and attachment counts from `v_messages`) and writes a
private edition to `WRAPPED_DIR` on the GPU host:

- about ten Discord messages (`messages.json`, `messages.md`), each under 2,000 characters, with their charts;
- the charts as PNG files (`charts.py`: one dark card style, one amber accent, about 1080 pixels wide with text
  sized for a phone);
- `wrapped.html`, a self-contained review copy: a Discord-like preview of each message beside its exact text and
  chart downloads, an evidence section per card (method, quoted lines, the screen's verdicts and the context the
  screen saw), coverage and limits, a supplement of tables, every candidate the screen left out, and provenance.

The cards: the year in numbers with the monthly chart and the first messages of the year; a calendar of every day;
the clock (weekday by hour, and the first quarter against the last); custom emoji and stickers with their images;
the server's own vocabulary and the expressions that arrived or went quiet; who answers whom; records set during the
year; the most reacted messages; one distinction per member; the longest wait for a reply; the closing card.

## How it decides

- Statistics come from the whole observation archive, not the conversation graph, whose reconstruction is partial.
- Rankings compare rates, not totals, among members with enough messages and active days, so members present for
  part of the year are not ranked on their absence. Each distinction states the member's value and the server's,
  and claims first place only when it is first.
- Vocabulary: expressions used by several members, at least a set number of times, and rare in general use
  (`lore.rarity`). "New" needs a first use after the archive's first months; "went quiet" compares the last quarter
  with the first per word used. Emoji and member names are excluded.
- Records, callbacks and answer pairs reuse `findings.py` (records, callbacks, `responding_to`).
- Reactions are counted per message as distinct reacting members. Backfilled reactions have no time, so nothing is
  derived from when a reaction was given.

## Privacy

Every quoted message, and three random uses of every expression shown, goes through the Observer's screen
(`editor.screen`: the main screen and two sampled repeats, with the severe-dissent rule) with up to four neighbouring
messages either side. A candidate is quoted only if every one of its lines passed. All text is fixed captions
filled in from computed values: no model writes prose, so no description can reintroduce excluded material.
Mentions are rewritten as plain names (no pings), `@everyone` and `@here` are defused, and links are wrapped so
they do not embed. Screens are cached by candidate and line ids.

Custom emoji and sticker images are fetched once from Discord's own CDN by id and cached privately. Animated
(Lottie) stickers have no image there and show as a placeholder.

`--synthetic` builds the same edition from generated data (twelve made-up members, invented words), with no
database, model or network, and labels every card. That version exists so the layout and charts can be checked by
anyone, including in a public context.

## Refresh at the cutoff

Before midnight KST on 31 December the edition says it is provisional and states its cutoff. After 00:10 KST on
1 January 2027, run the same command again on the GPU host:

```bash
cd ~/panoptibot && ANALYSIS_ENV_FILE=.env.analysis WRAPPED_DIR=<private dir> \
  .venv/bin/python experiments/wrapped_2026/build.py
```

The cutoff is detected from the clock. The provisional notes go, the last messages of the year are screened and the
closing card uses them; cached screens are reused, so only new candidates reach the model. `--asof ISO` reproduces
an earlier cutoff.

## Posting

`post.py <edition dir> --target admin|wrapped` posts an edition as the bot, with pings off. The admin channel
gets any edition, marked as a preview. The wrapped channel takes only a final edition or one built with
`--public`, which words a pre-cutoff edition plainly ("figures run to 22:00 KST on 31 December") instead of
promising a refresh. `--no-screen` builds from cached screens only, so a scheduled rebuild needs no GPU and leaves
out anything not screened yet.
