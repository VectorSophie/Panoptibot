# Individual Wrapped: drawing

`panoptibot/wrapped/draw.py` draws one member's Wrapped from a row (numbers and ids) and live text, as a single
image 1080 px wide, with Pillow only. The design is in [architecture](../../docs/architecture.md#planned-individual-wrapped).

`sample.py OUT_DIR` draws an invented member's week, month and year in all ten themes, plus a quiet week. It reads
no server data.

## Palettes

Each palette is one hue, stepped per mode. The accent draws marks (hour bars, chips, ticks); text always uses the
text inks. The calendar uses four steps mixed from the panel towards the accent at 0.5, 0.66, 0.83 and 1.0, plus an
empty colour for days without messages.

Checked with the dataviz skill's `validate_palette.js` against the panel colour of each mode (dark `#1f2024`,
light `#ffffff`): every accent passes the lightness band, chroma floor and 3:1 contrast; every calendar ramp passes
the ordinal checks (one hue, monotone lightness, visible steps, light end at 2:1 or more).

| palette | dark accent | light accent |
|---|---|---|
| amber | `#d4891a` | `#b36200` |
| blue | `#4f9cf0` | `#2167c4` |
| green | `#3cb963` | `#1d7f37` |
| rose | `#ec6a98` | `#c2306b` |
| violet | `#9886ef` | `#6a4ce2` |

Colour-blind separation between palettes does not arise, since an image uses one palette.

## Type

Inter, with NanumGothic for Hangul, from `/usr/share/fonts`; Noto Sans and DejaVu Sans when those are missing.
There is no colour emoji font, so unicode emoji in quotes are dropped; custom emoji are drawn from their images.

## Review copies

`review.py` is the first rollout step: it builds every member's latest finished week, month and year with
`panoptibot/wrapped/build.py`, screens the quotes, and draws each member in every theme into a private folder with
an index page (`WRAPPED_MEMBERS_DIR`, all files 0600). Nothing is stored in the database and nothing is posted.
The local model reads each candidate expression once (is it known outside the server?) and screens each quote with
its neighbours; both are cached. With `--no-screen` every quote is left out.
