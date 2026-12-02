"""Offer the third seat an optional opening after a quick A-to-B handoff.

The invitation adapts instead of following a fixed script:
  * WHEN: waits about as long as this group usually pauses between turns
    (learned from their own response gaps), and holds a little longer if
    the mic says the room is still talking.
  * WHO: the seat outside the exchanging pair that is most unheard. A seat that
    passed is backed off (longer cooldown, needs to be more unheard) and is
    re-offered at most twice per group.
  * HOW: "point" (servo turns to them + bright pulse) or "glow" (servo stays
    centred, soft pulse toward them). Chosen by Thompson sampling on how often
    each style was taken, persisted across groups; softened after a pass; and
    overridable by the Claude advisor (advisor.py) when its advice is fresh.
Every offer carries a one-line `why` so the operator console can explain it.
"""
from __future__ import annotations

import json
import os
import random
import statistics

STYLES = ("point", "glow")


class StyleLearner:
    """Beta(taken, passed) per style; survives new groups and restarts."""

    def __init__(self, path=None, rng=random):
        self.path = path
        self.rng = rng
        self.ab = {s: [1.0, 1.0] for s in STYLES}
        if path:
            try:
                with open(path) as f:
                    for s, v in json.load(f).items():
                        if s in self.ab and len(v) == 2:
                            self.ab[s] = [float(v[0]), float(v[1])]
            except (OSError, ValueError, TypeError):
                pass

    def choose(self):
        return max(STYLES, key=lambda s: self.rng.betavariate(*self.ab[s]))

    def update(self, style, taken):
        if style not in self.ab:
            return
        self.ab[style][0 if taken else 1] += 1
        if self.path:
            try:
                with open(self.path, "w") as f:
                    json.dump(self.ab, f)
            except OSError:
                pass

    def summary(self):
        return {s: {"taken": round(a - 1), "passed": round(b - 1)} for s, (a, b) in self.ab.items()}


class Handoff:
    MIN_DELAY, MAX_DELAY = 1.0, 3.0   # s after the turn ends
    MIC_HOLD = 1.8                     # extra s the mic can defer an offer
    WINDOW = 3.0                       # s after the delay in which an offer may start
    OFFER_S = 5.0                      # how long an offer stays open
    MAX_OFFERS = 3                     # per seat per group
    PASS_COOLDOWN = 15.0               # s per previous pass before re-offering
    MIN_OPEN = 3.0                     # s an offer stays up even if someone else talks

    def __init__(self, learner=None, advisor=None):
        self.learner = learner or StyleLearner()
        self.advisor = advisor
        self.gaps: list[float] = []
        self.offers: dict[int, list[bool | None]] = {}
        self.last_offer_t: dict[int, float] = {}
        self.open: dict | None = None
        self.offered_for = None        # turn object an offer was already made for
        self.seen = 0                  # engine.turns already observed

    # ---------------- learning from the group ----------------
    def delay(self):
        if not self.gaps:
            return 2.0
        return max(self.MIN_DELAY, min(self.MAX_DELAY, 1.2 * statistics.median(self.gaps[-8:])))

    def observe(self, engine, now):
        """Learn gaps from new counted turns; close an open offer. Returns a
        finished offer dict (with `taken`) when one resolves."""
        while self.seen < len(engine.turns):
            c = engine.turns[self.seen]
            prev = engine.turns[self.seen - 1] if self.seen else None
            self.seen += 1
            if c.responded_to is not None and prev is not None:
                self.gaps.append(max(0.0, c.start - prev.end) if prev.end is not None else 0.0)
        o = self.open
        if not o:
            return None
        seat = engine.seats[o["target"]]
        if seat.hand_on and seat.hand_since >= o["t"] - 0.2:
            taken = True
        elif (engine.floor is not None and engine.floor != o["target"]
              and now - o["t"] >= self.MIN_OPEN):
            # Someone else took the floor instead. Not before MIN_OPEN: the servo
            # needs ~1.5 s to arrive, and bench 12/1 withdrew an offer after 1 s.
            taken = False
        elif now > o["until"] + 2.0:
            taken = False
        else:
            return None
        self.open = None
        self.offers[o["target"]][-1] = taken
        if not o.get("request"):       # asked-for invites say nothing about style
            self.learner.update(o["style"], taken)
        return {**o, "taken": taken}

    def passes(self, idx):
        return sum(1 for x in self.offers.get(idx, []) if x is False)

    def candidate(self, engine, now):
        """Most-unheard seat outside the last exchange that may be offered."""
        turn = engine.last_counted
        if not turn or turn.responded_to is None:
            return None
        pair = {turn.seat, turn.responded_to}
        unheard = engine.unheard_scores(now)
        best, best_score = None, -1.0
        for s in engine.active_seats():
            i = s.idx
            if i in pair or s.hand_on or len(self.offers.get(i, [])) >= self.MAX_OFFERS:
                continue
            p = self.passes(i)
            if p and now - self.last_offer_t.get(i, -1e9) < self.PASS_COOLDOWN * p:
                continue
            need = 0.0 if s.turns == 0 else 0.35 + 0.15 * p
            score = unheard.get(i, 0) + (1.0 if s.turns == 0 else 0.0)
            if unheard.get(i, 0) >= need and score > best_score:
                best, best_score = i, score
        return best

    # ---------------- deciding ----------------
    def invitation(self, engine, now):
        """Returns an offer dict {target, style, why, line, src, t, until} or None."""
        turn = engine.last_counted
        if self.open or engine.cur or not turn or turn.end is None or turn.responded_to is None:
            return None
        if self.offered_for is turn:
            return None
        age = now - turn.end
        d = self.delay()
        if age < d or age > d + self.WINDOW:
            return None
        if age < d + self.MIC_HOLD and now - engine.mic_t < 0.5 and engine.speaking_now():
            return None
        target = self.candidate(engine, now)
        if target is None:
            return None
        self.offered_for = turn
        s = engine.seats[target]
        p = self.passes(target)
        why = []
        why.append("hasn't spoken yet" if s.turns == 0 else f"{round(100 * engine.talk_share(now).get(target, 0))}% of talk")
        why.append(f"waited {age:.1f}s to match the group's pace")
        advice = self.advisor.get(target, now) if self.advisor else None
        if advice:
            style, line, src = advice["style"], advice["line"], "claude"
            if advice.get("why"):
                why.append(advice["why"])
        else:
            style, line, src = self.learner.choose(), None, "local"
            if p:
                style = "glow"
                why.append(f"softer after {p} pass{'es' if p > 1 else ''}")
            else:
                why.append(f"{style}: {self._rate(style)}")
        self.offers.setdefault(target, []).append(None)
        self.last_offer_t[target] = now
        self.open = {"target": target, "style": style, "why": "; ".join(why), "line": line,
                     "src": src, "t": now, "until": now + self.OFFER_S}
        return dict(self.open)

    def request_invitation(self, engine, now, target, asked_at):
        """Invite someone who squeezed to join, at the first opening. They asked,
        so the default is to point straight at them; fresh Claude advice wins."""
        if self.open:
            return None
        why = [f"squeezed to join {now - asked_at:.0f}s ago", "served at the first opening"]
        advice = self.advisor.get(target, now) if self.advisor else None
        if advice:
            style, line, src = advice["style"], advice["line"], "claude"
            if advice.get("why"):
                why.append(advice["why"])
        else:
            style, line, src = "point", None, "local"
        self.offered_for = engine.last_counted   # don't also offer the pair invite
        self.offers.setdefault(target, []).append(None)
        self.last_offer_t[target] = now
        self.open = {"target": target, "style": style, "why": "; ".join(why), "line": line,
                     "src": src, "t": now, "until": now + self.OFFER_S, "request": True}
        return dict(self.open)

    def _rate(self, style):
        a, b = self.learner.ab[style]
        n = round(a + b - 2)
        return f"taken {round(a - 1)}/{n} before" if n else "trying it out"
