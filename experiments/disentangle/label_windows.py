"""Choose the stretches of the blind labelling exercise (spec 2, section 9). Counts only.

  python label_windows.py

Two stretches of COUNT target messages, each after CONTEXT messages of context:
- sample1: the stretch where the largest conversation of the Qwen4 thinking run holds closest to half the targets,
  which is where its long-conversation reading and a split into several conversations differ most;
- sample3: a seeded random stretch (ordinary traffic across sessions).
Prints the annotate.py commands. The choice uses the model's partition only, never message text.
"""
from __future__ import annotations

import json
import random
from collections import Counter

from data import PRIVATE_DIR

COUNT, CONTEXT, SEED = 60, 30, 0
RUN = "llm.Qwen4-35B-A3B.discord.prev40.subs5.think.json"


def main() -> None:
    decisions = json.loads((PRIVATE_DIR / RUN).read_text())["decisions"]

    dialogue = {int(i): d["dialogue"] for i, d in decisions["sample1"].items()}
    largest, size = Counter(dialogue.values()).most_common(1)[0]
    starts = range(CONTEXT, max(dialogue) + 2 - COUNT, 5)
    share = lambda s: sum(dialogue[i] == largest for i in range(s, s + COUNT)) / COUNT  # noqa: E731
    s1 = min(starts, key=lambda s: (abs(share(s) - 0.5), s))
    n3 = len(decisions["sample3"])
    s3 = random.Random(SEED).randrange(CONTEXT, n3 - COUNT + 1)

    print(f"sample1: largest conversation {size} of {len(dialogue)} messages; stretch #{s1}..#{s1 + COUNT - 1} "
          f"holds {share(s1) * COUNT:.0f} of it")
    print(f"sample3: {n3} messages; seeded stretch #{s3}..#{s3 + COUNT - 1}")
    for name, start in (("sample1", s1), ("sample3", s3)):
        print(f"python annotate.py --sample {name} --start {start} --count {COUNT} --context {CONTEXT}"
              f" --annotator <name> --mode blind")


if __name__ == "__main__":
    main()
