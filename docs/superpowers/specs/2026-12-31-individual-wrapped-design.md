# Individual Wrapped: design

Status: design agreed with the admin on 2026-12-31; not implemented. Part of spec 3 (public surface).

## Goal

Every member can see their own Wrapped for the last finished week, month or year with `/wrapped`, privately,
drawn as one tall image in a theme they choose, and can share it to the server's wrapped channel if they want to.
The server-wide 2026 edition ([experiments/wrapped_2026](../../../experiments/wrapped_2026/README.md)) is
separate: a one-time post, previewed in the admin channel, posted publicly only on the admins' word.

## Decisions

| question | decision |
|---|---|
| Which periods | Only the latest finished week, month and year (option A). Older periods may come later as a picker. |
| When a period opens | When it has ended in the server's time zone (Monday 00:00, the 1st, 1 January) and its Wrapped has been built. |
| Quotes | Yes, the member's own messages only, screened like the Observer's (option A). Without a finished screen the Wrapped opens without quotes. |
| Sharing | A Share button posts the member's Wrapped to the wrapped channel (option B), only when the admins turn it on. |
| Shared form | One full tall image, the same image the member saw privately. |
| Themes | A palette (amber, blue, green, rose, violet) and a mode (dark, light), chosen per command; amber and dark by default. |
| Where things are drawn | The bot draws everything (Pillow), from stored numbers and ids and live quote text. Nothing drawn is stored. |

## Architecture

```
GPU host, nightly run (after existing work)          bot host
  for each period that closed since the last build:     /wrapped period palette mode
    numbers per member from the views (CPU)  ──┐          read the member's row (latest closed period)
    quote candidates, screened (gpuq, LLM)   ──┤          fetch quote text live from v_messages
                                               ▼          draw the tall image (Pillow, theme)
                                  analysis.wrapped  ───▶  reply only the member sees, plus Share
                                  (numbers and ids;       Share: draw again, post to the wrapped channel,
                                   no text, no images)           record the posted message id
```

### Building (GPU host)

A step at the end of the nightly run, `wrapped.build`, finds every period of each kind whose end has passed and
that has no rows yet, and builds one row per member with messages in it:

1. Numbers from `facts.load` (views only), computed on the CPU in seconds.
2. Quote candidates: the member's most reacted message of the period (at least two people reacting), for a year
   also their first message and their longest-delayed reply received; expressions for months and years.
3. Screening with `editor.screen`: neighbouring messages as context, two sampled repeats, the severe-dissent rule.
   A quote id is stored only if every line passed. Through gpuq; the model is unloaded afterwards if this step
   loaded it. Rows are written with numbers first and quote ids added when screening has run; a later night
   fills in what a busy GPU deferred.

### Storage

`analysis.wrapped` (new migration):

| column | content |
|---|---|
| member_id | the member |
| kind, period_start | week, month or year, and its first day |
| built_at, screened_at | when the numbers and the quotes were done |
| numbers | jsonb: counts, hours (24 values), days, emoji and sticker ids with counts, member ids with counts, the distinction's metric and value |
| quote_ids | bigint[]: screened message ids, in display order |
| expression_refs | bigint[]: for each expression, a screened message that contains it |

No message text, display name or expression is stored: names are member ids, expressions are references to
messages, read live. `analysis.forget` removes forgotten message ids from `quote_ids` and `expression_refs`; the
column classification test covers the table. Rows of a member who is no longer in `v_members` are never served and
are deleted by the next build. `/privacy optout` deletes the member's rows and their shared posts.

`wrapped_shares` (bot role): member_id, kind, period_start, channel_id, message_id, shared_at. One share per member
per period. Removed with the member's data on opt-out, after deleting the posted message.

## Contents

All text is fixed captions filled in from the row; no model writes prose.

| block | week | month | year |
|---|---|---|---|
| Numbers: messages, active days, busiest day | yes | yes | yes |
| Against the member's usual, only when above it | yes | yes | yes |
| Hours chart | yes | yes | yes |
| Days (calendar) | | yes | yes |
| Top custom emoji and sticker, with images | yes | yes | yes |
| Who they answered most, who answered them most | yes | yes | yes |
| Most reacted message | yes | yes | yes |
| Their expressions (used far more than the server does; same filters as the 2026 edition) | | yes | yes |
| Distinction among members active enough that period | | yes | yes |
| First message of the year, longest wait for a reply | | | yes |

- A thin period (under 20 messages in a week, 60 in a month) shows numbers and hours only.
- Nothing negative: no rank below first, no drop against the usual, no comparison that shows a member poorly.
- Other members appear only as names in "who they answered"; only the member's own messages are quoted.

## The command and the image

- `/wrapped period:<week|month|year> palette:<amber|blue|green|rose|violet> mode:<dark|light>`, gated with
  `enforce_user_command_access` (and `enforce_command_access` during the admin-only step of the rollout).
- Ephemeral reply: the image and "Only you can see this." When there is no row: "Your week opens in a few hours"
  (period not built yet) or "Not enough activity this week for a Wrapped".
- The image: about 1080 pixels wide, as tall as its blocks need; a header with the member's name and the period,
  the blocks stacked, quotes drawn as Discord-style quote blocks with custom emoji from their images, and a footer
  "PANOPTIBOT · WRAPPED · WEEK 2026-W53". Fonts: Inter, a Korean font and a colour emoji font, shipped in the bot
  image. Custom emoji and sticker images come from Discord's CDN by id, cached in memory.
- Themes: each palette has an accent, a dimmed accent and a sequential ramp for dark and for light surfaces,
  checked with the dataviz validator (contrast and colour-blind separation) on both surfaces before shipping.
- Share: shown only when `WRAPPED_CHANNEL_ID` and `WRAPPED_SHARE=1` are both set. It draws the image again (so
  anything withdrawn since stays out), posts it as "<name>'s Wrapped, week of <date>" with pings off, records it
  in `wrapped_shares`, and survives bot restarts (a persistent button keyed by kind and period).

## Testing

Synthetic histories only:
- the builder's numbers; no drop or low rank is ever written; thin periods; quote ids only after screening;
- no message text, display name or expression reaches a stored row;
- `analysis.forget` strips ids from `analysis.wrapped`, opt-out deletes rows and shares;
- the image renders for every palette and mode with synthetic quotes, Korean text and emoji;
- the command tells "opens later", "not enough activity" and "ready" apart;
- Share is absent without `WRAPPED_SHARE`, and a second share of the same period is refused.

## Rollout

Each step needs the admins' go-ahead:
1. Build rows on the GPU host for the latest week, December and 2026; render every member's image in every
   theme into a private review copy.
2. Deploy `/wrapped` admin-only.
3. Open it to members.
4. Turn on Share (`WRAPPED_SHARE=1`).

The bot image gains Pillow and the fonts; the GPU host gains the build step in the nightly run.
