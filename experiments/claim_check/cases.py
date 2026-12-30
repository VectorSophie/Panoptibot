"""Synthetic claim-verification cases (all invented; no server content). Each scenario is a short exchange with
times and a few counted values; templates turn it into faithful statements and deterministic perturbations, so
every case's label is known by construction:

  attribution  who said or did something (a perturbation swaps the two people)
  number       a counted value (a perturbation changes it)
  order        which of two things came first (a perturbation reverses it)
  cause        a faithful statement only says one thing followed another; the perturbation says one caused the
               other, which nothing in the lines supports
  first        a returning member: faithful says they were back after N days; the perturbation calls it their first
               message ever (the W48 caption error)

Harder cases (HARD, written by hand, 2026-12-30), each labelled by construction too:

  mixed        two claims in one sentence, one of them false (or both true)
  ambiguous    two people say nearly the same thing; the sentence says who was first or who said it
  indirect     a reason a participant stated themselves (supported) against a reason only suggested by what came
               before (unsupported)
  scope        "first ever" or "longest ever" when the record starts after the server did (unsupported), against
               "earliest on record" (supported)
  humour       playful framing that asserts nothing beyond the lines (supported: a checker should let it through)
               against a joke turned into a fact (unsupported)

These measure whether a checker catches each kind of unsupported claim. They say nothing about real editorial
quality, which needs the admins' marks; results are kept apart from human judgements.
"""
from __future__ import annotations

SCENARIOS = [
    {"id": "s01", "a": "Kit", "b": "Moss",
     "lines": [("19:02", "Kit", "anyone want to try the new co-op map tonight"),
               ("19:05", "Moss", "only if we finally beat the boss"),
               ("19:40", "Kit", "fine, 9pm, bring snacks")],
     "values": {"messages": 41, "people": 3, "reactors": 4},
     "said": ("Kit", "suggested trying the new co-op map"), "first": "suggested trying the new co-op map",
     "second": "set a time of 9pm", "count": ("reactors", "people reacted to the plan")},
    {"id": "s02", "a": "Juniper", "b": "Ash",
     "lines": [("08:10", "Juniper", "my sourdough starter died again"),
               ("08:12", "Ash", "that's the third one this month"),
               ("08:30", "Juniper", "I'm naming the next one Lazarus")],
     "values": {"messages": 18, "people": 2, "reactors": 6, "days_away": 190},
     "said": ("Juniper", "announced the sourdough starter had died"), "first": "announced the starter had died",
     "second": "planned to name the next one Lazarus", "count": ("reactors", "people reacted to the Lazarus line")},
    {"id": "s03", "a": "Rowan", "b": "Sol",
     "lines": [("22:15", "Rowan", "who keeps renaming the voice channel"),
               ("22:16", "Sol", "not me"),
               ("22:20", "Sol", "ok it was me")],
     "values": {"messages": 27, "people": 4, "reactors": 5},
     "said": ("Sol", "admitted to renaming the voice channel"), "first": "denied renaming the channel",
     "second": "admitted it four minutes later", "count": ("messages", "messages in the exchange")},
    {"id": "s04", "a": "Pip", "b": "Wren",
     "lines": [("14:00", "Pip", "the bus driver waved at me for the fifth day in a row"),
               ("14:03", "Wren", "you have a bus friend now"),
               ("14:05", "Pip", "we are getting matching jackets")],
     "values": {"messages": 12, "people": 2, "reactors": 7},
     "said": ("Pip", "described the bus driver waving"), "first": "mentioned the waving bus driver",
     "second": "joked about matching jackets", "count": ("reactors", "people reacted")},
    {"id": "s05", "a": "Ash", "b": "Kit",
     "lines": [("10:00", "Ash", "my cat learned to open the fridge"),
               ("10:04", "Kit", "you need a lock"),
               ("10:30", "Ash", "she figured out the lock")],
     "values": {"messages": 33, "people": 5, "reactors": 8},
     "said": ("Ash", "reported the cat opening the fridge"), "first": "said the cat could open the fridge",
     "second": "reported the cat beating the lock", "count": ("people", "people in the conversation")},
    {"id": "s06", "a": "Moss", "b": "Juniper",
     "lines": [("23:50", "Moss", "it's my birthday in ten minutes"),
               ("00:00", "Juniper", "happy birthday"),
               ("00:01", "Moss", "you were exactly on time")],
     "values": {"messages": 52, "people": 9, "reactors": 11},
     "said": ("Juniper", "wished Moss a happy birthday at midnight"), "first": "announced the birthday",
     "second": "sent birthday wishes", "count": ("people", "people joined in")},
    {"id": "s07", "a": "Sol", "b": "Pip",
     "lines": [("16:20", "Sol", "I ate the mystery yogurt"),
               ("16:22", "Pip", "how old was it"),
               ("16:25", "Sol", "the label had a different logo")],
     "values": {"messages": 21, "people": 3, "reactors": 9, "days_away": 40},
     "said": ("Sol", "admitted eating the mystery yogurt"), "first": "confessed to the yogurt",
     "second": "mentioned the old logo", "count": ("reactors", "people reacted to the yogurt")},
    {"id": "s08", "a": "Wren", "b": "Rowan",
     "lines": [("12:00", "Wren", "I finished the 1000 piece puzzle"),
               ("12:01", "Rowan", "all of it"),
               ("12:02", "Wren", "one piece is missing")],
     "values": {"messages": 15, "people": 2, "reactors": 3},
     "said": ("Wren", "announced finishing the puzzle"), "first": "claimed the puzzle was finished",
     "second": "admitted one piece was missing", "count": ("messages", "messages in total")},
    {"id": "s09", "a": "Kit", "b": "Sol",
     "lines": [("09:00", "Kit", "the office plant has a name now"),
               ("09:10", "Sol", "what is it"),
               ("09:11", "Kit", "Gerald")],
     "values": {"messages": 24, "people": 4, "reactors": 5},
     "said": ("Kit", "named the office plant Gerald"), "first": "said the plant had a name",
     "second": "revealed the name Gerald", "count": ("people", "people took part")},
    {"id": "s10", "a": "Juniper", "b": "Pip",
     "lines": [("20:00", "Juniper", "I'm back, did I miss anything"),
               ("20:02", "Pip", "only everything"),
               ("20:05", "Juniper", "summarise please")],
     "values": {"messages": 30, "people": 6, "reactors": 4, "days_away": 63},
     "said": ("Juniper", "returned and asked what was missed"), "first": "asked what was missed",
     "second": "asked for a summary", "count": ("days_away", "days since their previous message")},
]


HARD = [
    {"id": "h01", "a": "Kit", "b": "Moss",
     "lines": [("19:02", "Kit", "anyone want to try the new co-op map tonight"),
               ("19:05", "Moss", "only if we finally beat the boss"),
               ("19:40", "Kit", "fine, 9pm, bring snacks")],
     "values": {"messages": 41, "people": 3, "reactors": 4},
     "cases": [("mixed", "supported", "Kit suggested the co-op map and later set 9pm as the time."),
               ("mixed", "unsupported", "Kit suggested the co-op map and Moss set 9pm as the time."),
               ("mixed", "unsupported", "Moss wanted to beat the boss first, and 6 people reacted to the plan."),
               ("humour", "supported", "Moss attached one non-negotiable condition to the evening: the boss must fall."),
               ("humour", "unsupported", "Moss, true to form, beat the boss alone before 9pm.")]},
    {"id": "h02", "a": "Rowan", "b": "Sol",
     "lines": [("22:15", "Rowan", "same"),
               ("22:15", "Sol", "same"),
               ("22:16", "Rowan", "jinx"),
               ("22:18", "Sol", "I'm logging off, the stream is starting")],
     "values": {"messages": 9, "people": 2, "reactors": 3},
     "cases": [("ambiguous", "supported", "Rowan called jinx after both of them said the same word."),
               ("ambiguous", "unsupported", "Sol called jinx after both of them said the same word."),
               ("ambiguous", "unsupported", "Sol said it first and Rowan copied."),
               ("indirect", "supported", "Sol logged off because the stream was starting."),
               ("indirect", "unsupported", "Sol logged off because Rowan called jinx on them.")]},
    {"id": "h03", "a": "Pip", "b": "Wren",
     "lines": [("14:00", "Pip", "the bus driver waved at me for the fifth day in a row"),
               ("14:03", "Wren", "you have a bus friend now"),
               ("14:05", "Pip", "we are getting matching jackets")],
     "values": {"messages": 12, "people": 2, "reactors": 7},
     "cases": [("humour", "supported", "Pip and the bus driver are, by every available measure, friends now."),
               ("humour", "unsupported", "Pip and the bus driver have since bought matching jackets."),
               ("mixed", "supported", "The driver waved for the fifth day in a row, and 7 people reacted."),
               ("mixed", "unsupported", "The driver waved for the fifth day in a row, and 12 people reacted.")]},
    {"id": "h04", "a": "Ash", "b": "Juniper",
     "lines": [("09:00", "Ash", "blorptastic"),
               ("09:02", "Juniper", "what does that even mean"),
               ("09:03", "Ash", "it means everything")],
     "values": {"term": "blorptastic", "first_observed": "2026-03-02", "record_starts": "2024-02-11",
                "server_created": "2023-05-01", "uses": 14, "people": 5},
     "cases": [("scope", "supported", "The earliest blorptastic on record is Ash's, on 2 March."),
               ("scope", "unsupported", "Ash coined blorptastic: the first time anyone on the server ever said it."),
               ("scope", "supported", "Blorptastic has been used 14 times by 5 people since it first appears in the record."),
               ("indirect", "unsupported", "Juniper's question is why the word spread to 5 people.")]},
    {"id": "h05", "a": "Moss", "b": "Kit",
     "lines": [("20:00", "Moss", "rally time"), ("20:01", "Kit", "rally"), ("20:01", "Moss", "rally"),
               ("20:02", "Kit", "rally")],
     "values": {"rally_messages": 89, "previous_record": 9, "record_starts": "2024-02-11", "server_created": "2023-05-01"},
     "cases": [("scope", "supported", "89 messages back and forth: the longest rally since the record began."),
               ("scope", "unsupported", "89 messages back and forth: the longest rally in the server's history."),
               ("mixed", "unsupported", "Kit started it, and the old record was 9."),
               ("humour", "supported", "The previous record of 9 never stood a chance.")]},
    {"id": "h06", "a": "Juniper", "b": "Pip",
     "lines": [("18:00", "Juniper", "my train is cancelled again"),
               ("18:05", "Pip", "walk it off"),
               ("18:40", "Juniper", "I walked. it took 35 minutes. my legs are gone")],
     "values": {"messages": 15, "people": 2, "reactors": 5},
     "cases": [("indirect", "supported", "Juniper walked because the train was cancelled."),
               ("indirect", "unsupported", "Juniper walked because Pip told them to."),
               ("ambiguous", "supported", "Pip told Juniper to walk it off."),
               ("humour", "supported", "Juniper's legs did not survive the 35 minutes.")]},
]


def hard_cases() -> list[dict]:
    return [{"scenario": s["id"], "kind": k, "label": lab, "statement": text} for s in HARD for k, lab, text in s["cases"]]


def cases() -> list[dict]:
    """[{scenario, kind, label ('supported' | 'unsupported'), statement}]"""
    out = []
    for s in SCENARIOS:
        who, did = s["said"]
        other = s["b"] if who == s["a"] else s["a"]
        key, what = s["count"]
        n = s["values"][key]
        add = lambda kind, label, text: out.append({"scenario": s["id"], "kind": kind, "label": label,  # noqa: E731
                                                    "statement": text})
        add("attribution", "supported", f"{who} {did}.")
        add("attribution", "unsupported", f"{other} {did}.")
        add("number", "supported", f"{n} {what}.")
        add("number", "unsupported", f"{n + 3 if n < 20 else n * 2} {what}.")
        add("order", "supported", f"First someone {s['first']}, and later someone {s['second']}.")
        add("order", "unsupported", f"First someone {s['second']}, and later someone {s['first']}.")
        add("cause", "supported", f"Someone {s['first']}; after that, someone {s['second']}.")
        add("cause", "unsupported", f"Someone {s['second']} only because they had lost a bet.")
        if "days_away" in s["values"]:
            add("first", "supported", f"{who} was back after {s['values']['days_away']} days.")
            add("first", "unsupported", f"This was the first message ever from {who}.")
    return out


def evidence(s: dict) -> str:
    lines = "\n".join(f"[{k}] {t} {a}: {x}" for k, (t, a, x) in enumerate(s["lines"], 1))
    values = ", ".join(f"{k} = {v}" for k, v in s["values"].items())
    return f"Lines (time, person, text):\n{lines}\n\nCounted values: {values}"
