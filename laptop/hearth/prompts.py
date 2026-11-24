"""Turns an intervention into one short spoken-style line addressed to a person.

Two sources, always in this order of trust:
  1. OFFLINE bank: instant, always works. Used if the LLM is unavailable,
     slow (> timeout), errors, or refuses.
  2. LLM (Claude): personalized to names, goal, and the live response graph.

The network WILL fail at some point in a crowded demo room, so the caller
gets a result from generate() within `timeout_s`, no matter what.
No conversation content is ever sent, only names, goal, and graph stats.
"""
from __future__ import annotations

import os
import random
import threading

MODEL = os.environ.get("HEARTH_MODEL", "claude-opus-5-5")

BANK = {
    "spotlight": [
        "{T}, we haven't heard your take yet. What do you think?",
        "{T}, what's something you'd add to this?",
        "Quick check-in with {T}: agree, disagree, or somewhere in between?",
        "{T}, what's the best thing that happened to you this week?",
        "{T}, if you could steer this conversation anywhere, where would it go?",
    ],
    "bridge": [
        "{O}, ask {T} something you're curious about.",
        "{O}, what would you want to know about {T}?",
        "{O} and {T}, you two haven't talked yet. Find one thing you have in common.",
        "{O}, turn to {T}: what's their hot take on this?",
    ],
    "spark": [
        "Lightning round: what's a small thing that made you happy recently? Go around!",
        "Everyone: what's an underrated food? One word each.",
        "Hands up if you've ever... been lost in a new city. Stories?",
        "Quick one: what's the last thing you got way too into?",
        "Pick one: mountains or ocean? Defend it in ten seconds.",
    ],
    "hot_seat": [
        "{T}, people love your stories. Kick off the next one?",
        "{T}, you've got the room. Start us off with something unexpected.",
    ],
    "roundup": [
        "Time to decide. One sentence each, starting with {T}: what's your pick?",
        "Let's land this. {T} first: what's your vote and why, in one line?",
    ],
}

SYSTEM = (
    "You write ONE line that a table centerpiece shows to a small group of "
    "strangers to improve their conversation. It is read on a screen in a loud "
    "room, so: at most 20 words, warm, playful, concrete, never judgmental, "
    "never mention sensors, data, or that someone was quiet or ignored. "
    "Address people by name. Output only the line, no quotes."
)

TASK = {
    "spotlight": "Invite {T} to speak with an easy, open question.",
    "bridge": "Get {O} to ask {T} something, so these two connect.",
    "spark": "Dead air. Give the whole group a fast, fun question everyone can answer.",
    "hot_seat": "Ask {T}, who people respond to most, to kick off a new thread.",
    "roundup": "The group must decide. Ask for one sentence each, starting with {T}.",
}

GOAL_DESC = {
    "connect": "help everyone get heard and connect with each other",
    "energize": "raise the energy: quick back-and-forth, laughter, no dead air",
    "decide": "help the group converge on a decision with every voice counted",
}


def _fill(tmpl, names, target, other):
    T = names[target] if target is not None else "everyone"
    O = names[other] if other is not None else "someone"
    return tmpl.replace("{T}", T).replace("{O}", O)


def offline(kind, names, target=None, other=None, rng=random):
    return _fill(rng.choice(BANK.get(kind, BANK["spark"])), names, target, other)


class PromptGen:
    def __init__(self, use_llm=True, timeout_s=4.0, topic: str = ""):
        self.timeout_s = timeout_s
        self.topic = topic
        self.recent: list[str] = []
        self.client = None
        self.llm_error = None
        if use_llm:
            try:
                import anthropic

                self._anthropic = anthropic
                self.client = anthropic.Anthropic(timeout=timeout_s, max_retries=0)
            except Exception as ex:  # SDK missing or no credentials
                self.llm_error = f"{type(ex).__name__}: {ex}"

    def generate(self, kind, goal, names, target=None, other=None, stats=""):
        """Returns (text, source). Blocks at most ~timeout_s."""
        result = {}
        if self.client:
            th = threading.Thread(target=self._llm, args=(kind, goal, names, target, other, stats, result),
                                  daemon=True)
            th.start()
            th.join(self.timeout_s + 0.5)
        text = result.get("text")
        if text:
            src = "llm"
        else:
            text, src = offline(kind, names, target, other), "offline"
        self.recent = (self.recent + [text])[-8:]
        return text, src

    def _llm(self, kind, goal, names, target, other, stats, out):
        a = self._anthropic
        user = (
            f"Group goal: {GOAL_DESC.get(goal, goal)}.\n"
            f"People at the table: {', '.join(names)}.\n"
            + (f"Topic/context: {self.topic}\n" if self.topic else "")
            + f"Group stats: {stats}\n"
            f"Your job: {_fill(TASK.get(kind, TASK['spark']), names, target, other)}\n"
            f"Don't repeat any of these recent lines: {self.recent[-5:]}"
        )
        try:
            r = self.client.beta.messages.create(
                model=MODEL,
                max_tokens=2000,
                system=SYSTEM,
                output_config={"effort": "low"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                messages=[{"role": "user", "content": user}],
            )
            if r.stop_reason == "refusal":
                self.llm_error = "refusal"
                return
            txt = "".join(b.text for b in r.content if b.type == "text").strip().strip('"')
            if 3 <= len(txt) <= 200:
                out["text"] = txt
        except a.AuthenticationError:
            self.llm_error = "auth: set ANTHROPIC_API_KEY or run `ant auth login`"
            self.client = None   # stop trying; offline from now on
        except a.APIConnectionError:
            self.llm_error = "network"
        except a.APIStatusError as ex:
            self.llm_error = f"api {ex.status_code}"
        except Exception as ex:
            self.llm_error = f"{type(ex).__name__}: {ex}"
