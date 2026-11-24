"""Decides WHEN to intervene and HOW, given the active goal.

Goals change what "success" means and which interventions are allowed:
  connect   - everyone heard, everyone linked: balance + connectedness
  energize  - fast back-and-forth, no dead air: pace, short silences
  decide    - converge: every voice once, then wrap up; no monologues

Interventions (each produces an Action the outputs layer executes):
  spotlight   point at the most-unheard person, prompt addressed to them
  bridge      pick two people who haven't exchanged; prompt the talker to ask the quiet one
  spark       dead air / low pace: quick group question, ring spins
  hot_seat    point at whoever gets the most reactions, ask them to kick it off
  roundup     decide mode: one sentence each, starting with the least-heard
  wrap_up     private vibration in the monologuing speaker's pad (always on)

Learning: each (goal, intervention) has a Beta(a, b) success estimate.
Eligible interventions are chosen by Thompson sampling. Success is judged
AUTOMATICALLY from the sensors (did the target take the floor? did people
respond?) and can be overridden by the feedback button (thumbs up/down).
Thresholds adapt to the group's own pace (median turn length).
"""
from __future__ import annotations

import json
import os
import random
from dataclasses import dataclass, field

GOALS = ("connect", "energize", "decide")

ALLOWED = {
    "connect": ("spotlight", "bridge", "spark"),
    "energize": ("spark", "hot_seat", "spotlight"),
    "decide": ("roundup", "spotlight"),
}

# Base monologue thresholds (s); actual = max(base, 2.5 x group median turn), capped.
MONOLOGUE_BASE = {"connect": 40.0, "energize": 30.0, "decide": 30.0}


@dataclass
class PolicyConfig:
    warmup_s: float = 25.0
    cooldown_s: float = 25.0
    same_target_cooldown_s: float = 60.0
    unheard_threshold: float = 0.45
    silence_s: float = 8.0
    judge_window_s: float = 25.0
    wrap_repeat_s: float = 20.0
    state_path: str | None = None


@dataclass
class Action:
    kind: str                     # intervention name
    goal: str
    t: float
    target: int | None = None     # seat the pointer turns to / prompt is addressed to
    other: int | None = None      # second seat (bridge)
    group: bool = False
    id: int = 0
    outcome: str | None = None    # "success" | "fail" | None (pending)
    judged_by: str | None = None
    prompt: str | None = None
    prompt_source: str | None = None
    baseline_turns: dict = field(default_factory=dict)


class Policy:
    def __init__(self, engine, cfg: PolicyConfig | None = None, rng=None):
        self.eng = engine
        self.cfg = cfg or PolicyConfig()
        self.rng = rng or random.Random()
        self.goal = "connect"
        self.goal_since = 0.0
        self.last_action_t = -1e9
        self.last_target_t: dict[int, float] = {}
        self.history: list[Action] = []
        self._next_id = 1
        self.wrap_sent_t: float | None = None
        self.wrap_turn_start: float | None = None
        self.beta = {g: {k: [1.0, 1.0] for k in ALLOWED[g]} for g in GOALS}
        self._load()

    # ---------------- goal ----------------
    def set_goal(self, goal: str, t: float):
        if goal in GOALS:
            self.goal = goal
            self.goal_since = t

    def cycle_goal(self, t: float):
        self.set_goal(GOALS[(GOALS.index(self.goal) + 1) % len(GOALS)], t)

    # ---------------- adaptive thresholds ----------------
    def monologue_s(self) -> float:
        return min(90.0, max(MONOLOGUE_BASE[self.goal], 2.5 * self.eng.median_turn_s()))

    # ---------------- main step ----------------
    def step(self, t: float) -> list[Action]:
        """Call ~10x/s. Returns new actions to execute (usually none)."""
        out = []
        self._judge_pending(t)
        w = self._maybe_wrap_up(t)
        if w:
            out.append(w)
        if (self.eng.start_t is None or t - self.eng.start_t < self.cfg.warmup_s
                or t - self.last_action_t < self.cfg.cooldown_s):
            return out
        cands = self._eligible(t)
        if not cands:
            return out
        kind = max(cands, key=lambda k: self.rng.betavariate(*self.beta[self.goal][k]))
        a = cands[kind]
        a.id = self._next_id
        self._next_id += 1
        a.baseline_turns = {s.idx: s.turns for s in self.eng.seats}
        self.history.append(a)
        self.last_action_t = t
        if a.target is not None:
            self.last_target_t[a.target] = t
        out.append(a)
        return out

    def _maybe_wrap_up(self, t: float) -> Action | None:
        e = self.eng
        if e.floor is None or not e.cur or not e.cur.counted:
            return None
        if self.wrap_turn_start != e.cur.start:
            self.wrap_turn_start, self.wrap_sent_t = e.cur.start, None
        L = e.current_turn_len(t)
        due = (self.wrap_sent_t is None and L > self.monologue_s()) or (
            self.wrap_sent_t is not None and t - self.wrap_sent_t > self.cfg.wrap_repeat_s)
        if not due:
            return None
        self.wrap_sent_t = t
        return Action("wrap_up", self.goal, t, target=e.floor)

    def _eligible(self, t: float) -> dict[str, Action]:
        e, g, cfg = self.eng, self.goal, self.cfg
        act = [s.idx for s in e.active_seats()]
        if len(act) < 2:
            return {}
        unheard = e.unheard_scores(t)
        free = [i for i in act if t - self.last_target_t.get(i, -1e9) > cfg.same_target_cooldown_s
                and i != e.floor]
        top = max(free, key=lambda i: unheard[i], default=None)
        quiet_floor = e.floor is None or e.current_turn_len(t) > 0.8 * self.monologue_s()
        c: dict[str, Action] = {}
        allowed = ALLOWED[g]

        if "spotlight" in allowed and top is not None and unheard[top] >= cfg.unheard_threshold and quiet_floor:
            c["spotlight"] = Action("spotlight", g, t, target=top)

        if "bridge" in allowed and top is not None and quiet_floor:
            # the most talkative person who has NOT exchanged with `top`
            shares = e.talk_share(t)
            partners = [i for i in act if i != top and not e.edges.get((i, top)) and not e.edges.get((top, i))]
            if partners and unheard[top] >= cfg.unheard_threshold * 0.8:
                other = max(partners, key=lambda i: shares[i])
                c["bridge"] = Action("bridge", g, t, target=top, other=other)

        sil = e.silence_s(t)
        if "spark" in allowed and (sil > cfg.silence_s or (g == "energize" and e.pace(t) < 3 and e.floor is None)):
            c["spark"] = Action("spark", g, t, group=True)

        if "hot_seat" in allowed and sil > cfg.silence_s:
            recv = {i: e.seats[i].responses_received for i in free}
            if recv and max(recv.values()) > 0:
                c["hot_seat"] = Action("hot_seat", g, t, target=max(recv, key=recv.get))

        if "roundup" in allowed and t - self.goal_since > 90 and quiet_floor:
            if not any(h.kind == "roundup" and t - h.t < 120 for h in self.history):
                order = sorted(act, key=lambda i: -unheard[i])
                c["roundup"] = Action("roundup", g, t, target=order[0], group=True)
        return c

    # ---------------- learning ----------------
    def _judge_pending(self, t: float):
        for a in self.history:
            if a.outcome is not None or a.kind == "wrap_up":
                continue
            ok = self._succeeded(a)
            if ok:
                self._reward(a, True, "sensors")
            elif t - a.t > self.cfg.judge_window_s:
                self._reward(a, False, "sensors")

    def _succeeded(self, a: Action) -> bool:
        e = self.eng
        new_turns = {s.idx: s.turns - a.baseline_turns.get(s.idx, 0) for s in e.seats}
        if a.kind in ("spotlight", "bridge", "hot_seat"):
            return new_turns.get(a.target, 0) > 0
        if a.kind == "spark":
            return sum(1 for v in new_turns.values() if v > 0) >= 2
        if a.kind == "roundup":
            act = len(e.active_seats())
            return sum(1 for v in new_turns.values() if v > 0) >= max(2, act - 1)
        return False

    def feedback(self, good: bool, t: float) -> Action | None:
        """Thumbs up/down applies to the most recent intervention (within 60 s)."""
        for a in reversed(self.history):
            if a.kind != "wrap_up" and t - a.t < 60:
                self._reward(a, good, "button", override=True)
                return a
        return None

    def _reward(self, a: Action, good: bool, by: str, override=False):
        ab = self.beta[a.goal].get(a.kind)
        if ab is None:
            return
        if a.outcome is not None:
            if not override or a.judged_by == "button":
                return
            # undo the sensor verdict, button wins
            ab[0 if a.outcome == "success" else 1] -= 1
        ab[0 if good else 1] += 1
        a.outcome, a.judged_by = ("success" if good else "fail"), by
        self._save()

    def stats(self):
        return {g: {k: {"a": v[0], "b": v[1], "p": round(v[0] / (v[0] + v[1]), 2)}
                    for k, v in d.items()} for g, d in self.beta.items()}

    def _load(self):
        p = self.cfg.state_path
        if p and os.path.exists(p):
            try:
                saved = json.load(open(p))
                for g in GOALS:
                    for k in ALLOWED[g]:
                        if k in saved.get(g, {}):
                            self.beta[g][k] = list(saved[g][k])
            except (OSError, ValueError):
                pass

    def _save(self):
        p = self.cfg.state_path
        if p:
            try:
                os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
                json.dump(self.beta, open(p, "w"))
            except OSError:
                pass
