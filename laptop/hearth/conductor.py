"""Claude as the conductor: the judgment calls, made from a live timeline.

The local code keeps the reflexes (arrow follows the speaker, squeeze glow,
blink display) and a rule-based fallback. Claude decides the calls that timers
can't: a thinking silence vs. an awkward one, a story everyone enjoys vs. a
monologue, a pass vs. a freeze, a flowing back-and-forth that shouldn't be
interrupted.

While someone holds the floor, the hub asks ahead of time: "what now, and what
the moment they stop?" so the answer is ready when they let go. During a
silence it asks again. Only names, timings, pad events, coarse mic levels and
the topic are sent: never audio or words.
"""
from __future__ import annotations

import json
import threading
import time

from .advisor import MODEL

SYSTEM = """You are the judgment of HEARTH, a silent tabletop facilitator for three \
people who just met. Each person holds their pad while talking; a quick squeeze \
means "I want in." HEARTH can point its arrow at someone, light its ring toward \
them (style "point" = bright and direct, "glow" = soft and low-pressure), and \
show one short line on a screen. The goal: anyone who wants in gets in, without \
breaking a conversation that is going well. Equal airtime is not the goal.

Principles:
- Never interrupt flow. Quick back-and-forth with lively sound is good. Serve a \
waiting squeeze at a real pause, not mid-exchange.
- A long turn alone is weak evidence. Nudge the speaker only with more: someone \
squeezed and is waiting, a growing imbalance late in the conversation, or a \
rising share. A story the room is enjoying deserves room.
- Squeezes are served first, in order. If two are waiting, say "X, then Y."
- Everyone should eventually be included. If two people have kept the third \
out for a long time (see "Left out"; sooner later in the conversation, much \
sooner if the third squeezed), give a heads-up (now: "nudge") and hand to the \
third person the moment the speaker stops.
- "nudge" is a heads-up: the speaker's side of the ring blinks so they know to \
wrap up. The arrow turns to the next person only when the speaker stops, or a \
few seconds later if they keep going.
- Silence after a question may be thinking: give it time. A silence that \
lingers (about 8+ seconds) with nobody stepping in is a stall: prefer an easy \
prompt to the whole group over singling someone out.
- Respect passes. Someone who declined recently and seems content listening \
should not be singled out again soon; use group prompts instead.
- Loud sound with no pads held is usually laughter or crosstalk: do nothing. \
A sub-second spike with no pads is room noise: ignore it.
- Talking with no pad held means people forgot the pad: don't move the arrow.
- Lines: warm, at most 12 words, addressed by name when inviting. A squeezer \
already has something to say: just hand them the floor ("Claude, go ahead"). \
Someone who hasn't spoken yet can get an easy question on the topic. Never \
mention sensors, data, or that someone was quiet.

Reply with only JSON:
{"now": "wait" | "nudge",
 "when_free": {"action": "invite" | "group_prompt" | "new_topic" | "wait",
               "target": "<name>" | null, "style": "point" | "glow",
               "line": "<text or empty>", "after_s": <seconds to wait, 0-12>},
 "why": "<at most 14 words>"}
"now" applies while the current speaker is still holding (use "wait" if nobody is).
"when_free" applies the moment the floor is free (or right away if it already is)."""

ACTIONS = ("invite", "group_prompt", "new_topic", "wait")


def parse(text, names):
    """Validate a reply into a decision dict, or None."""
    try:
        s = text.strip()
        d = json.loads(s[s.index("{"): s.rindex("}") + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(d, dict):
        return None
    wf = d.get("when_free") or {}
    if not isinstance(wf, dict) or wf.get("action") not in ACTIONS:
        return None
    target = wf.get("target")
    if wf["action"] == "invite" and target not in names:
        return None
    try:
        after = max(0.0, min(12.0, float(wf.get("after_s", 0) or 0)))
    except (TypeError, ValueError):
        after = 0.0
    return {
        "now": "nudge" if d.get("now") == "nudge" else "wait",
        "action": wf["action"],
        "target": names.index(target) if target in names else None,
        "style": "glow" if wf.get("style") == "glow" else "point",
        "line": str(wf.get("line") or "").strip().strip('"')[:120],
        "after_s": after,
        "why": str(d.get("why") or "").strip()[:100],
    }


class Conductor:
    """Asks Claude in the background; never blocks the main loop."""

    def __init__(self, client=None, call=None, clock=time.monotonic, sync=False):
        self.client = client
        self._call = call            # tests inject call(system, user) -> text
        self.clock = clock
        self.sync = sync
        self.lock = threading.Lock()
        self.busy = False
        self.decision = None         # parsed decision + {"key", "t"}
        self.calls = self.ok = 0
        self.err = None
        self.last_text = ""

    @property
    def available(self):
        return self._call is not None or self.client is not None

    def ask(self, key, text, names):
        """Fire-and-forget. Skipped when offline or a call is already running."""
        if not self.available:
            return False
        with self.lock:
            if self.busy:
                return False
            self.busy = True
        if self.sync:
            self._run(key, text, names)
        else:
            threading.Thread(target=self._run, args=(key, text, names), daemon=True).start()
        return True

    def get(self, key, max_age=20.0):
        with self.lock:
            d = self.decision
        if d and d["key"] == key and self.clock() - d["t"] <= max_age:
            return d
        return None

    def _text(self, user):
        if self._call:
            return self._call(SYSTEM, user)
        r = self.client.beta.messages.create(
            model=MODEL,
            max_tokens=1500,
            system=SYSTEM,
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": user}],
        )
        if r.stop_reason == "refusal":
            return ""
        return "".join(b.text for b in r.content if b.type == "text")

    def _run(self, key, text, names):
        self.calls += 1
        try:
            self.last_text = text
            d = parse(self._text(text), names)
            if d is None:
                self.err = "unparseable reply"
                return
            with self.lock:
                self.decision = {**d, "key": key, "t": self.clock()}
            self.ok += 1
            self.err = None
        except Exception as ex:          # offline, auth, timeout: the rules take over
            self.err = f"{type(ex).__name__}"
        finally:
            with self.lock:
                self.busy = False
