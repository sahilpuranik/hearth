"""Claude as a background advisor for the next invitation.

After each counted turn the app asks Claude, in a background thread, how to
invite the seat most likely to be offered next: "point" (servo turns, bright
pulse) or "glow" (servo stays put, soft pulse), plus a short console line and
a reason. The invitation itself NEVER waits for the network. If fresh advice
for that seat is ready it is used, otherwise handoff.py decides locally.

Only seat names and turn statistics are sent: never audio or transcripts.
Any failure (no SDK, no key, offline, slow, refusal, bad JSON) leaves the
advice empty and the local learner takes over.
"""
from __future__ import annotations

import json
import os
import threading
import time

MODEL = os.environ.get("HEARTH_MODEL", "claude-opus-5-5")
FRESH_S = 45.0       # advice older than this is ignored
MIN_GAP_S = 6.0      # at most one request in flight / per this many seconds

SYSTEM = (
    "You advise a tabletop centerpiece that helps three strangers take turns "
    "talking. After two people exchange turns it may invite the third person "
    "with a silent physical gesture: its pointer turns to them and its light ring "
    "reaches toward them. Styles: \"point\" (bright, fast pulse: direct) or "
    "\"glow\" (soft, slow glow: gentle, low pressure). Pick the style that fits this person and "
    "group, write a warm console line of at most 12 words addressed to them by "
    "name (never mention sensors, data, or that they were quiet), and give a "
    "reason of at most 10 words. If the person squeezed their pad to ask to join, "
    "they already have something to say: do not ask a question, just hand them the "
    "floor warmly in a few words. If they have not spoken yet and a conversation "
    "topic is given, make the line a short, easy question about it. If they have "
    "spoken before, ask a short 'what about you' question on the topic from a "
    "fresh angle. "
    "Reply with only JSON: "
    "{\"style\": \"point\"|\"glow\", \"line\": \"...\", \"why\": \"...\"}"
)


TOPIC_SYSTEM = (
    "You pick a conversation topic for three people who just met, sitting around a "
    "small table. Give one warm, easy, specific question anyone can answer from their "
    "own life, at most 12 words. No politics, religion, money, or anything heavy. "
    "Reply with only the question."
)


def parse(text):
    """Validate a model reply into {style, line, why} or None."""
    try:
        s = text.strip()
        s = s[s.index("{"): s.rindex("}") + 1]
        d = json.loads(s)
    except (ValueError, TypeError):
        return None
    if not isinstance(d, dict) or d.get("style") not in ("point", "glow"):
        return None
    line = str(d.get("line", "")).strip().strip('"')
    why = str(d.get("why", "")).strip()
    if not 3 <= len(line) <= 120:
        return None
    return {"style": d["style"], "line": line, "why": why[:80]}


class Advisor:
    def __init__(self, use_llm=True, timeout_s=6.0, clock=time.monotonic):
        self.clock = clock
        self.timeout_s = timeout_s
        self.client = None
        self.err = None
        self.advice = None        # {target, style, line, why, t}
        self.busy = False
        self.last_req = -1e9
        self.calls = self.ok = 0
        self.lock = threading.Lock()
        if use_llm:
            try:
                import anthropic

                self._a = anthropic
                self.client = anthropic.Anthropic(timeout=timeout_s, max_retries=0)
            except Exception as ex:   # SDK missing or no credentials
                self.err = f"{type(ex).__name__}: {ex}"

    def topic(self, avoid=()):
        """A fresh conversation topic from Claude, or None (offline, slow, refused).
        Blocking: called once when a group presses Start, never in the loop."""
        if not self.client:
            return None
        try:
            ask = "Give one topic."
            if avoid:
                ask += " Make it different from: " + "; ".join(avoid)
            r = self.client.beta.messages.create(
                model=MODEL,
                max_tokens=400,
                system=TOPIC_SYSTEM,
                output_config={"effort": "low"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                messages=[{"role": "user", "content": ask}],
            )
            if r.stop_reason == "refusal":
                return None
            text = "".join(b.text for b in r.content if b.type == "text").strip().strip('"')
            return text if 5 <= len(text) <= 120 else None
        except Exception as ex:
            self.err = f"topic: {type(ex).__name__}"
            return None

    def reset(self):
        with self.lock:
            self.advice = None

    def get(self, target, now):
        """Fresh advice for this seat, else None. `now` is the app clock;
        freshness uses this advisor's own clock, so callers can't skew it."""
        with self.lock:
            a = self.advice
        if a and a["target"] == target and self.clock() - a["t"] <= FRESH_S:
            return a
        return None

    def request(self, target, summary, urgent=False):
        """Fire-and-forget. Skipped if offline, busy, or asked too recently.
        `urgent` (someone squeezed to join) skips the minimum gap, not `busy`."""
        if not self.client or target is None:
            return False
        with self.lock:
            if self.busy or (not urgent and self.clock() - self.last_req < MIN_GAP_S):
                return False
            self.busy, self.last_req = True, self.clock()
        threading.Thread(target=self._run, args=(target, summary), daemon=True).start()
        return True

    def _run(self, target, summary):
        a = self._a
        self.calls += 1
        try:
            r = self.client.beta.messages.create(
                model=MODEL,
                max_tokens=2000,
                system=SYSTEM,
                output_config={"effort": "low"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                messages=[{"role": "user", "content": summary}],
            )
            if r.stop_reason == "refusal":
                self.err = "refusal"
                return
            d = parse("".join(b.text for b in r.content if b.type == "text"))
            if not d:
                self.err = "unparseable reply"
                return
            with self.lock:
                self.advice = {**d, "target": target, "t": self.clock()}
            self.ok += 1
            self.err = None
        except TypeError as ex:      # SDK raises this when no credentials exist at all
            self.err = ("auth: set ANTHROPIC_API_KEY or run `ant auth login`"
                        if "authentication" in str(ex) else f"TypeError: {ex}")
            if "authentication" in str(ex):
                self.client = None
        except a.AuthenticationError:
            self.err = "auth: set ANTHROPIC_API_KEY or run `ant auth login`"
            self.client = None     # stop trying; local decisions from now on
        except a.APIConnectionError:
            self.err = "network"
        except a.APIStatusError as ex:
            self.err = f"api {ex.status_code}"
        except Exception as ex:
            self.err = f"{type(ex).__name__}: {ex}"
        finally:
            with self.lock:
                self.busy = False


def summarize(engine, handoff, target, now, topic="", asked=False):
    """The only thing sent to Claude: names, turn statistics, and the optional
    topic the operator typed. Never audio or transcripts."""
    share = engine.talk_share(now)
    lines = []
    for s in engine.active_seats():
        offers = handoff.offers.get(s.idx, [])
        lines.append(
            f"- {s.name}: {s.turns} turns, {round(100 * share.get(s.idx, 0))}% of talk time, "
            f"invited {len(offers)}x (took {offers.count(True)}, passed {offers.count(False)})")
    gap = f"{statistics_median(handoff.gaps):.1f}s" if handoff.gaps else "unknown yet"
    styles = ", ".join(f"{k}: taken {v['taken']}, passed {v['passed']}"
                       for k, v in handoff.learner.summary().items())
    return (
        "People at the table:\n" + "\n".join(lines) + "\n"
        f"Typical pause before someone answers: {gap}.\n"
        f"Across earlier groups: {styles}.\n"
        + (f"Conversation topic: {topic}.\n" if topic else "")
        + f"The next invitation, if any, goes to {engine.seats[target].name}"
        + (", who squeezed their pad to ask to join." if asked else ".")
    )


def statistics_median(xs):
    import statistics

    return statistics.median(xs[-8:])
