#!/bin/sh
# The nightly analysis run, then the approved historical expansion stage with what is left of the same budget.
# STAGE_FROM (set only by an approved stage, in a systemd drop-in on the GPU host) is the stage's --from date; the
# stage is skipped when it is unset, when ~/.panoptibot-stage-paused exists, when the nightly run failed, or when
# less than 15 minutes of the budget remain. Once a stage is complete, further nights find nothing to do in it.
set -u
BUDGET_H=${BUDGET_H:-3}
RUN=${RUN:-"uv run --frozen --no-dev --extra analysis panoptibot-analysis"}
start=$(date +%s)
$RUN nightly --budget "$BUDGET_H" --backfill a
status=$?
[ -n "${STAGE_FROM:-}" ] || exit $status
if [ -e "$HOME/.panoptibot-stage-paused" ]; then echo "stage paused"; exit $status; fi
if [ $status -ne 0 ]; then echo "nightly run failed: no stage tonight"; exit $status; fi
left=$(( BUDGET_H * 3600 - ($(date +%s) - start) ))
if [ $left -lt 900 ]; then echo "no budget left for the stage"; exit 0; fi
$RUN backfill --budget "$(awk "BEGIN { printf \"%.2f\", $left / 3600 }")" --phases ab --from "$STAGE_FROM"
