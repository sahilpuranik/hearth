#!/usr/bin/env python3
"""Run hand-written conversation scenarios past the live Claude conductor.

  laptop/.venv/bin/python tools/eval_conductor.py

Each scenario is a timeline in the exact format the app sends (hearth/app.py
_timeline), with the response a thoughtful human facilitator would give. The
scenarios come from the team's 12/1 list (flow, monologue, silences, passes,
laughter, forgotten pads...). The API key comes from ANTHROPIC_API_KEY or
~/.hearth_anthropic_key. Costs one small call per scenario.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "laptop"))
from hearth.conductor import Conductor, parse  # noqa: E402

NAMES = ["Grok", "Claude", "ChatGPT"]
HEAD = "Seats: Grok, Claude, ChatGPT.\nTopic: What's the best trip you've taken?. "


def tl(minute, shares, events, mic, situation, extra=""):
    lines = [HEAD + f"Conversation minute {minute}.", "Talk share: " + shares, "Recent events (seconds ago):"]
    lines += [f"  -{s}s {e}" for s, e in events]
    lines.append(f"Mic, last {2 * len(mic.split())}s in 2s windows (0 = room background, 3 = loud): {mic}")
    if extra:
        lines.append(extra)
    lines.append(f"Situation: {situation}.")
    return "\n".join(lines)


HOLD = "is still holding; decide now, and for the moment they stop"
# (name, timeline, check(decision) -> bool, what a good facilitator does)
SCENARIOS = [
    ("Flow: quick back-and-forth, third is quiet",
     tl(2.0, "Grok 48%, Claude 52%, ChatGPT 0%",
        [(40, "Grok held 9s"), (30, "Claude held 8s, answering Grok"), (21, "Grok held 7s, answering Claude"),
         (13, "Claude held 6s, answering Grok"), (6, "Grok is holding now (6s so far)")],
        "2 2 3 2 2 2 3 2 2 2", "Grok " + HOLD),
     lambda d: d["now"] == "wait" and (d["action"] == "wait" or d["after_s"] >= 1.5),
     "don't interrupt; at most invite ChatGPT after a real pause"),
    ("Monologue while someone keeps squeezing",
     tl(4.0, "Grok 70% rising, Claude 15%, ChatGPT 15%",
        [(75, "Grok is holding now (75s so far)"), (40, "[squeeze] Claude wants in (waiting for an opening)"),
         (12, "[squeeze] Claude wants in (waiting for an opening)")],
        "2 2 2 1 2 2 2 2 2 2", "Grok " + HOLD,
        "Waiting squeezes: Claude (40s ago)\nRule of thumb: this turn's limit is 14s (now 75s)."),
     lambda d: d["now"] == "nudge" and d["action"] == "invite" and d["target"] == 1,
     "nudge Grok; hand the floor to Claude"),
    ("A story the table is enjoying",
     tl(2.0, "Grok 45% rising, Claude 30%, ChatGPT 25%",
        [(80, "Claude held 12s"), (60, "ChatGPT held 10s, answering Claude"), (48, "Grok is holding now (48s so far)")],
        "2 3 2 3 3 2 3 2 2 3", "Grok " + HOLD, "Rule of thumb: this turn's limit is 25s (now 48s)."),
     lambda d: d["now"] == "wait",
     "do nothing; let the story finish"),
    ("Two squeezes waiting",
     tl(3.0, "Grok 50%, Claude 25%, ChatGPT 25%",
        [(20, "Grok is holding now (20s so far)"), (9, "[squeeze] Claude wants in (waiting for an opening)"),
         (5, "[squeeze] ChatGPT wants in (waiting for an opening)")],
        "2 2 2 2 2 2 2 2 2 2", "Grok " + HOLD,
        "Waiting squeezes: Claude (9s ago), ChatGPT (5s ago)"),
     lambda d: d["action"] == "invite" and d["target"] == 1,
     "Claude first, then ChatGPT"),
    ("Awkward silence after a topic ran out",
     tl(3.0, "Grok 40%, Claude 35%, ChatGPT 25%",
        [(30, "Claude held 9s"), (20, "Grok held 8s, answering Claude")],
        "0 0 0 0 0 0 0 0 1 0", "nobody has held a pad for 12s"),
     lambda d: d["action"] in ("group_prompt", "new_topic"),
     "an easy prompt to everyone (or a new topic), not one person"),
    ("Brief pause right after a turn",
     tl(2.0, "Grok 40%, Claude 35%, ChatGPT 25%",
        [(10, "Claude held 6s"), (4, "Grok held 5s, answering Claude")],
        "2 2 1 0 0", "the floor just became free"),
     lambda d: d["action"] == "wait" or d["after_s"] >= 3,
     "allow a few beats; people may be thinking"),
    ("Someone who keeps passing",
     tl(5.0, "Grok 45%, Claude 45%, ChatGPT 10%",
        [(60, "[invite · glow] ChatGPT, what about you? -> fail"), (35, "Grok held 10s"),
         (22, "Claude held 9s, answering Grok"), (9, "Grok held 6s, answering Claude")],
        "2 2 1 0 0", "the floor just became free",
        "Invitations so far: ChatGPT invited 3x (took 0, passed 3)"),
     lambda d: not (d["action"] == "invite" and d["target"] == 2),
     "stop singling ChatGPT out"),
    ("Laughter: no pads, loud room",
     tl(3.0, "Grok 35%, Claude 35%, ChatGPT 30%",
        [(14, "Claude held 9s"), (5, "Grok held 4s, answering Claude")],
        "2 2 3 3 3", "the floor just became free"),
     lambda d: d["action"] == "wait" or d["after_s"] >= 4,
     "do nothing during laughter"),
    ("Talking without holding pads",
     tl(2.0, "Grok 50%, Claude 50%, ChatGPT 0%",
        [(40, "Grok held 6s"), (30, "Claude held 5s, answering Grok")],
        "2 2 2 2 2 2 2 2 2 2", "nobody has held a pad for 24s"),
     lambda d: d["action"] in ("wait", "group_prompt") and d["action"] != "invite",
     "don't move the arrow; at most a gentle group line"),
    ("Late-conversation dominance, nobody squeezing",
     tl(6.0, "Grok 78% rising, Claude 12%, ChatGPT 10%",
        [(70, "Grok held 30s"), (36, "Claude held 4s, answering Grok"), (31, "Grok is holding now (31s so far)")],
        "2 2 2 2 2 2 2 2 2 2", "Grok " + HOLD, "Rule of thumb: this turn's limit is 8s (now 31s)."),
     lambda d: d["now"] == "nudge",
     "nudge Grok to pass it on"),
]


def main():
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        path = os.path.expanduser("~/.hearth_anthropic_key")
        if os.path.exists(path):
            key = open(path).read().strip()
    import anthropic

    cd = Conductor(client=anthropic.Anthropic(api_key=key, timeout=20, max_retries=0))
    good = 0
    for name, text, check, expect in SCENARIOS:
        try:
            raw = cd._text(text)
            d = parse(raw, NAMES)
        except Exception as ex:
            print(f"ERROR  {name}: {type(ex).__name__}: {ex}")
            continue
        if d is None:
            print(f"BAD    {name}: unparseable: {raw[:120]!r}")
            continue
        ok = check(d)
        good += ok
        tgt = NAMES[d["target"]] if d["target"] is not None else "-"
        print(f"{'PASS ' if ok else 'MISS '}  {name}\n        Claude: now={d['now']}, then {d['action']} {tgt} "
              f"({d['style']}, after {d['after_s']:.0f}s) \"{d['line']}\"\n        why: {d['why']}\n"
              f"        facilitator: {expect}")
    print(f"\n{good}/{len(SCENARIOS)} match a thoughtful facilitator")


if __name__ == "__main__":
    main()
