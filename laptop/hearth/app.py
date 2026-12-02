"""HEARTH laptop brain: board I/O + engine + policy + prompts + dashboard.

  cd laptop && .venv/bin/python -m hearth                 # real board + sim seats
  cd laptop && .venv/bin/python -m hearth --no-board      # pure simulation
  open http://localhost:8000

Seats driven by real pads come from the board; any seat can also be driven
from the dashboard (click-and-hold a seat, or hold keys 1-4) to simulate
pads that aren't built yet.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .advisor import Advisor, summarize
from .conductor import Conductor
from .handoff import Handoff, StyleLearner
from .engine import Engine
from .policy import GOALS, Policy, PolicyConfig
from .prompts import PromptGen

HERE = os.path.dirname(__file__)
DATA = os.path.join(HERE, "..", "..", "data")

GOAL_RGB = {"connect": (255, 120, 20), "energize": (255, 30, 140), "decide": (20, 170, 255)}

# Where each seat sits around the table, in degrees from the servo's 0 position
# (0..270 reachable by the SG92R). See led_pos() for the ring mapping.
DEFAULT_BEARINGS = [0, 90, 180, 270]
# Three-seat demo layout (bench 12/1). 135 is the servo's center and points at
# seat 0 (Ana). Seat 1 (Ben) is at 225 and seat 2 (Cy) at 45, each 90 degrees
# to the side. The dashboard draws Ben on the right and Cy on the left.
HANDOFF_BEARINGS = [135, 225, 45]
# Ring calibration (bench 12/1, ring mounted under the servo): the seat at
# servo 135 (Ana) sits between LEDs 10 and 11 (1-based), i.e. position 9.5.
# Ben (225) faces LEDs 7-8, so the pixel index falls as the servo angle rises.
LED_CENTER = 9.5
LED_DIR = -1

# Squeeze to join: a press shorter than SQUEEZE_S by someone who isn't talking,
# while someone else holds the floor, means "I want in" rather than a turn.
# The request goes stale after REQUEST_TTL seconds.
SQUEEZE_S = 1.0
REQUEST_TTL = 30.0

# Long-turn nudge ("time to pass it on"): see nudge_limit(). The base is about
# twice the group's usual turn (NUDGE_MIN..NUDGE_MAX s, NUDGE_DEFAULT before any
# history). It never goes below NUDGE_FLOOR s.
NUDGE_MIN, NUDGE_MAX, NUDGE_DEFAULT, NUDGE_FLOOR = 15.0, 40.0, 25.0, 6.0
GRACE_MIN, PATIENCE_HALF_MIN = 1.0, 2.0
IDLE_TOPIC_S = 20.0       # nobody touches a pad this long: move to a new topic
# Escalation (bench 12/1): lights warn first, then the arrow acts.
# A heads-up blinks the speaker's side orange. When the speaker lets go, the
# arrow turns to the next person immediately. If they keep talking HEADS_UP_S
# past the heads-up, the arrow turns anyway.
HEADS_UP_S = 10.0         # playtest 12/1: 6 s gave too little time to wrap up
WANT_IN_WAIT = 5.0        # a squeeze waiting this long while someone talks: heads-up
EXCLUDE_BASE = 60.0       # a third person left out this long (shrinks later on): heads-up


def patience(minutes):
    """1 for the first GRACE_MIN minutes, then 1/(1 + extra/half): 0.5 at minute 3."""
    return 1.0 / (1.0 + max(0.0, minutes - GRACE_MIN) / PATIENCE_HALF_MIN)


def exclude_limit(minutes, base=EXCLUDE_BASE):
    """Seconds two people may keep the third out before a heads-up: 60 s early,
    about 40 s by minute 3, about 36 s late (demo mode starts at 25 s)."""
    return base * (0.6 + 0.4 * patience(minutes))


DEMO_TOPIC = "What did you do over Thanksgiving break?"
DEMO_EXCLUDE = 25.0       # demo mode: the left-out heads-up fits a 1-minute video


def nudge_limit(base, minutes, share, fair, trend):
    """Seconds the current turn may run before the blink (bench 12/1: friends
    wanted it lenient early and sharp later, especially for a dominant speaker).
      patience p: 1 for the first GRACE_MIN minutes, then 1/(1 + extra/half),
                  so 0.5 at minute 3 and 0.33 at minute 5
      excess:     0 at a fair share, 1 when one person has all the talk
      trend:      change in the speaker's share over the last minute (the
                  derivative); rising shortens the limit, falling relaxes it
    limit = base * (0.6 + 0.4p) * (1 - (1 - p) * excess) * clamp(1 - 2*trend)
    Examples, base 25 s: minute 1 at 90% -> 25 s; minute 5 balanced -> 18 s;
    minute 5 at 90% -> 8 s."""
    p = patience(minutes)
    excess = max(0.0, share - fair) / (1.0 - fair) if fair < 1 else 0.0
    limit = base * (0.6 + 0.4 * p) * (1.0 - (1.0 - p) * excess)
    if minutes > GRACE_MIN:                 # early on, everyone's share swings wildly
        limit *= min(1.3, max(0.6, 1.0 - 2.0 * trend))
    return max(NUDGE_FLOOR, limit)

# Start-button topics when Claude is unreachable.
TOPICS = [
    "What's the best trip you've ever taken?",
    "What's a food you could eat every week?",
    "What's something you learned recently that surprised you?",
    "What would your perfect Saturday look like?",
    "What's a small thing that always makes your day better?",
    "What's a skill you'd love to learn and why?",
    "What's the best concert or live event you've been to?",
    "If you could live anywhere for a year, where would it be?",
    "What's a show or book you'd recommend to anyone?",
    "What's the most memorable meal you've had?",
]


def led_pos(bearing):
    """Fractional ring position (0..12) facing a servo bearing."""
    return (LED_CENTER + LED_DIR * (bearing - 135) / 30) % 12


def paint(px, pos, color, spread=0.0, gain=1.0):
    """Light the pixels around a fractional position: full within half a pixel
    (so a seat between two LEDs lights both), fading over `spread` pixels."""
    for j in range(12):
        d = abs(j - pos) % 12
        d = min(d, 12 - d)
        w = 1.0 if d <= 0.5 + 1e-9 else (max(0.0, 1 - (d - 0.5) / spread) if spread else 0.0)
        if w > 0:
            px[j] = tuple(min(255, int(c * w * gain)) for c in color)


class Hub:
    def __init__(self, names, board=None, use_llm=True, bearings=None, topic="", handoff=False, persist=True,
                 demo=False):
        self.lock = threading.RLock()
        self.learner = StyleLearner(os.path.join(DATA, "handoff_state.json") if persist else None) \
            if handoff else None
        self.offer_log_id = None
        self.advisor = Advisor(use_llm=use_llm) if handoff else None
        self.handoff = Handoff(self.learner, self.advisor) if handoff else None
        self.board = board
        self.eng = Engine(names)
        self.pol = Policy(self.eng, PolicyConfig(state_path=None if handoff else os.path.join(DATA, "policy_state.json")))
        self.prompts = PromptGen(use_llm=use_llm and not handoff, topic=topic)
        self.bearings = bearings or (HANDOFF_BEARINGS if handoff else DEFAULT_BEARINGS[: len(names)])
        self.t0 = time.monotonic()
        self.prompt = None        # dict shown on dashboard
        self.topic = topic        # optional conversation theme, sent to Claude
        self.pending: dict[int, float] = {}    # presses held back: squeeze or turn?
        self.requests: dict[int, float] = {}   # seat -> when they squeezed to join
        self.recent_topics: list[str] = []
        self.demo = demo          # filming: fixed Start topic, quicker left-out heads-up
        self.exclude_base = DEMO_EXCLUDE if demo else EXCLUDE_BASE
        self.nudge = None         # {"seat", "turn", "name", "why", "next"} while a turn runs long
        self.share_hist: list[tuple[float, dict]] = []   # (t, talk shares) every 5 s, for trends
        self.topic_t = 0.0        # when the topic last changed
        self.topic_busy = False   # an idle-topic fetch is in flight
        # Claude conductor (conductor.py): judgment calls; the rules are the fallback.
        self.conductor = Conductor(client=self.advisor.client) if self.advisor else None
        self.conductor_on = bool(self.conductor and self.conductor.available)
        self.mic_hist: list[tuple[float, int | None]] = []   # (t, 0-3 level) every 2 s
        self.cd_last_ask = -1e9
        self.cd_req_n = 0
        self.cd_free_since = None  # when the floor last became free
        self.cd_key = None         # decision key for the current free stretch
        self.cd_plan = None        # {"d": decision, "at": when to act}
        self.cd_next_ask = None    # next silence check
        self.cd_silences = 0
        self.servo_deg = 135.0
        self.flash_until = 0.0
        self.log: list[dict] = []
        self.sim_held: set[int] = set()
        self.hw_seats: set[int] = set()
        self.events_path = os.path.join(DATA, f"session_{time.strftime('%m%d_%H%M%S')}.jsonl")
        os.makedirs(DATA, exist_ok=True)

    def now(self):
        return time.monotonic() - self.t0

    def record(self, event, **kw):
        try:
            with open(self.events_path, "a") as f:
                f.write(json.dumps({"t": round(self.now(), 2), "event": event, **kw}) + "\n")
        except OSError:
            pass

    # ---------------- inputs ----------------
    def pad(self, seat, on, source):
        with self.lock:
            t = self.now()
            if source == "hw":
                self.hw_seats.add(seat)
            self.record("pad", seat=seat, on=on, src=source)
            if self.handoff and self._squeeze(seat, on, t):
                return
            self.eng.pad(seat, on, t)

    def _squeeze(self, seat, on, t):
        """Hold back a press made while someone else talks. If it ends within
        SQUEEZE_S it was a squeeze: a request to join, never a turn. Returns True
        when the event was consumed here instead of going to the engine."""
        floor = self.eng.floor
        if on and seat not in self.pending and floor is not None and floor != seat:
            self.pending[seat] = t
            return True
        if not on and seat in self.pending:
            if t - self.pending.pop(seat) <= SQUEEZE_S:
                self._request(seat, t)
            return True
        return False

    def _request(self, seat, t):
        if seat in self.requests or self.eng.seats[seat].hand_on:
            return
        self.requests[seat] = t
        name = self.eng.seats[seat].name
        self.log.append({"id": len(self.log) + 1, "t": round(t), "kind": "squeeze",
                         "text": f"{name} wants in (waiting for an opening)", "src": "pad", "outcome": None})
        self.log = self.log[-30:]
        self.record("request", seat=seat)
        if self.advisor:            # let Claude prepare a welcoming line for them
            self.advisor.request(seat, summarize(self.eng, self.handoff, seat, t, self.topic, asked=True),
                                 urgent=True)

    def start(self):
        """The Start button: a fresh group with a fresh topic, from Claude when it
        answers in time, otherwise from the local list. Never holds the lock
        during the network call."""
        avoid = self.recent_topics[-6:]
        if self.demo:
            topic, src = DEMO_TOPIC, "demo"
        else:
            topic = self.advisor.topic(avoid) if self.advisor else None
            src = "claude" if topic else "local"
        if not topic:
            topic = random.choice([t for t in TOPICS if t not in avoid] or TOPICS)
        self.new_group()
        self.set_topic(topic)
        with self.lock:
            self.recent_topics.append(topic)
            self.topic_src = src
        return {"topic": topic, "src": src}

    def set_conductor(self, on):
        with self.lock:
            self.conductor_on = bool(on) and bool(self.conductor and self.conductor.available)
            self.record("conductor_mode", on=self.conductor_on)

    def set_topic(self, topic):
        with self.lock:
            self.topic = str(topic or "").strip()[:120]
            self.topic_t = self.now()
            self.prompts.topic = self.topic
            if self.advisor:
                self.advisor.reset()   # advice written before the topic changed is stale
            self.record("topic", topic=self.topic)

    def button(self, bid):
        with self.lock:
            t = self.now()
            if self.handoff:
                if bid == 0:
                    self.new_group()
                return
            if bid == 0:
                self.pol.cycle_goal(t)
                self.flash_until = t + 1.5
                self.record("goal", goal=self.pol.goal, src="button")
            elif bid == 1:
                self.feedback(False)

    def new_group(self):
        with self.lock:
            if self.handoff:
                self.eng = Engine([seat.name for seat in self.eng.seats])
                self.pol.eng = self.eng
                self.handoff = Handoff(self.learner, self.advisor)
                self.advisor.reset()
                self.prompt = None
                self.pending.clear()
                self.requests.clear()
                self.nudge = None
                self.share_hist.clear()
                self.cd_free_since = self.cd_plan = self.cd_key = self.cd_next_ask = None
                self.cd_silences = 0
                self.servo_deg = 135
                self.log.clear()
                self.record("new_group")

    def feedback(self, good):
        with self.lock:
            a = self.pol.feedback(good, self.now())
            if a and self.prompt and self.prompt.get("id") == a.id and not good:
                self.prompt = None   # dismiss a prompt the group didn't like
            self.record("feedback", good=good, action=a.id if a else None)

    def set_goal(self, g):
        with self.lock:
            self.pol.set_goal(g, self.now())
            self.flash_until = self.now() + 1.5
            self.record("goal", goal=g, src="ui")

    def set_names(self, names):
        with self.lock:
            for s, n in zip(self.eng.seats, names):
                s.name = (n or s.name)[:16]

    def set_active(self, seat, active):
        with self.lock:
            if 0 <= seat < len(self.eng.seats):
                self.eng.seats[seat].active = bool(active)

    # ---------------- main loop ----------------
    def run(self):
        """Never dies: a bug in one tick is logged and the loop carries on."""
        last_frame = [0.0]
        while True:
            try:
                self._tick(last_frame)
            except Exception:
                traceback.print_exc()
                time.sleep(0.5)
            time.sleep(0.02)

    def _tick(self, last_frame):
        if self.board:
            while not self.board.events.empty():
                ev = self.board.events.get()
                if ev[0] == "pad":
                    self.pad(ev[1], ev[2], "hw")
                elif ev[0] == "button":
                    self.button(ev[1])
                elif ev[0] == "mic":
                    with self.lock:
                        self.eng.mic(ev[1], self.now())
        with self.lock:
            t = self.now()
            if self.handoff:
                # A held-back press becomes a real turn once it outlasts a squeeze,
                # or once the speaker lets go (then they're simply taking the floor).
                for seat, t0 in list(self.pending.items()):
                    if t - t0 > SQUEEZE_S or self.eng.floor is None:
                        del self.pending[seat]
                        self.eng.pad(seat, True, t)
            self.eng.tick(t)
            if self.handoff:
                self._handoff_step(t)
            else:
                for a in self.pol.step(t):
                    self._execute(a, t)
            if self.prompt and t > self.prompt["until"]:
                self.prompt = None
        if self.board and time.monotonic() - last_frame[0] > 0.08:
            last_frame[0] = time.monotonic()
            self.board.servo(self.servo_deg)
            with self.lock:
                leds = self.render_leds()
            self.board.frame(leds)

    def _handoff_step(self, t):
        h = self.handoff
        n_before = h.seen
        done = h.observe(self.eng, t)
        if done:
            for e in self.log:
                if e.get("id") == self.offer_log_id:
                    e["outcome"] = "success" if done["taken"] else "fail"
            self.record("invitation_result", target=done["target"], style=done["style"], taken=done["taken"])
        self._sample_mic(t)
        use_cd = self._conductor_ready()
        if h.seen > n_before and not use_cd:   # a new counted turn: ask the advisor ahead
            nxt = min(self.requests, key=self.requests.get) if self.requests else h.candidate(self.eng, t)
            if nxt is not None and self.advisor:
                self.advisor.request(nxt, summarize(self.eng, h, nxt, t, self.topic, asked=nxt in self.requests))
        if use_cd:
            self._sample_shares(t)
            self._conductor_step(t)
        else:
            self._nudge_step(t)
        self._escalate(t)
        self._idle_step(t)
        for seat, ts in list(self.requests.items()):   # fulfilled or stale requests
            if self.eng.seats[seat].hand_on or self.eng.floor == seat or t - ts > REQUEST_TTL:
                del self.requests[seat]
                if t - ts > REQUEST_TTL:
                    self.record("request_expired", seat=seat)
        o = None
        if not use_cd:
            if self.requests and h.open is None and self.eng.cur is None and self.eng.floor is None:
                seat = min(self.requests, key=self.requests.get)     # earliest squeeze first
                o = h.request_invitation(self.eng, t, seat, self.requests.pop(seat))
            if o is None:
                o = h.invitation(self.eng, t)
        self._show_offer(o, t)
        # Clear once the offer resolves (taken, passed after MIN_OPEN, or expired),
        # not the instant anyone touches a pad: that cut off the servo mid-turn.
        # A group prompt has no offer behind it and simply times out.
        if self.prompt and ((h.open is None and not self.prompt.get("group")) or t > self.prompt["until"]):
            self.prompt = None
        # The arrow is a live "who has the floor" pointer: it follows the speaker,
        # turns to an invitee, and otherwise stays put (bench 12/1).
        p = self.prompt
        if p and p.get("target") is not None:   # any invite: the arrow turns to them;
            self.servo_deg = self.bearings[p["target"]]   # the style is in the light
        elif self.eng.floor is not None:
            self.servo_deg = self.bearings[self.eng.floor]

    def _show_offer(self, o, t):
        if o:
            name = self.eng.seats[o["target"]].name
            fallback = f"{name}, you wanted in, go ahead." if o.get("request") else f"{name}, want to jump in?"
            self.prompt = {"id": len(self.log) + 1, "kind": "invitation", "target": o["target"],
                           "style": o["style"], "why": o["why"], "src": o["src"], "t0": t,
                           "text": o["line"] or fallback, "until": o["until"]}
            self.log.append({"id": self.prompt["id"], "t": round(t), "kind": f"{'asked · ' if o.get('request') else ''}invite · {o['style']}",
                             "text": f"{self.prompt['text']} — {o['why']}", "src": o["src"], "outcome": None})
            self.log = self.log[-30:]
            self.offer_log_id = self.prompt["id"]
            self.record("invitation", target=o["target"], style=o["style"], why=o["why"], src=o["src"])

    # ---------------- Claude conductor ----------------
    def _conductor_ready(self):
        c = self.conductor
        if not (self.conductor_on and c and c.available):
            return False
        # Failing (offline, auth, bad replies) with nothing recent to go on: rules.
        return not (c.err and (c.decision is None or c.clock() - c.decision["t"] > 30))

    def _sample_mic(self, t):
        if self.mic_hist and t - self.mic_hist[-1][0] < 2:
            return
        e, lvl = self.eng, None
        if e.mic_db is not None and e.noise_floor_db is not None and t - e.mic_t < 3:
            rel = e.mic_db - e.noise_floor_db
            lvl = 0 if rel < 3 else 1 if rel < 8 else 2 if rel < 14 else 3
        self.mic_hist = (self.mic_hist + [(t, lvl)])[-15:]

    def _timeline(self, t, situation):
        """Everything Claude sees: names, timings, pad events, coarse mic levels,
        the topic. Never audio or words."""
        e = self.eng
        names = [s.name for s in e.seats]
        mins = (t - e.start_t) / 60 if e.start_t is not None else 0.0
        share = e.talk_share(t)
        def trend(i):
            d = self._trend(i, t)
            return " rising" if d > 0.03 else " falling" if d < -0.03 else ""
        out = [f"Seats: {', '.join(names)}.",
               f"Topic: {self.topic or 'none yet'}. Conversation minute {mins:.1f}.",
               "Talk share: " + ", ".join(f"{names[i]} {round(100 * share.get(i, 0))}%{trend(i)}"
                                           for i in range(len(names)))]
        ev = []
        for x in e.turns[-10:]:
            if not x.counted or x.end is None:
                continue
            ans = f", answering {names[x.responded_to]}" if x.responded_to is not None else ""
            ev.append((x.start, f"{names[x.seat]} held {x.end - x.start:.0f}s{ans}"))
        for g in self.log[-12:]:
            ev.append((g["t"], f"[{g['kind']}] {g['text']}" + (f" -> {g['outcome']}" if g.get("outcome") else "")))
        c = e.cur
        if c is not None and c.counted:
            ev.append((c.start, f"{names[c.seat]} is holding now ({e.current_turn_len(t):.0f}s so far)"))
        out.append("Recent events (seconds ago):")
        out += [f"  -{max(0, round(t - ts))}s {txt}" for ts, txt in sorted(ev)[-14:]] or ["  (nothing yet)"]
        lv = [("?" if v is None else str(v)) for _, v in self.mic_hist[-10:]]
        out.append(f"Mic, last {2 * len(lv)}s in 2s windows (0 = room background, 3 = loud): {' '.join(lv) or 'none'}")
        if self.requests:
            out.append("Waiting squeezes: " + ", ".join(f"{names[k]} ({t - v:.0f}s ago)"
                                                         for k, v in sorted(self.requests.items(), key=lambda kv: kv[1])))
        inv = [f"{names[i]} invited {len(o)}x (took {o.count(True)}, passed {o.count(False)})"
               for i, o in self.handoff.offers.items() if o]
        if inv:
            out.append("Invitations so far: " + "; ".join(inv))
        lo = self._left_out(t)
        if lo:
            out.append(f"Left out: {names[lo[0]]} hasn't held a pad for {lo[1]:.0f}s while others took "
                       f"{lo[2]} turns (rule of thumb: include after ~{exclude_limit(mins, self.exclude_base):.0f}s).")
        if c is not None and c.counted and e.floor == c.seat:
            lim = self._nudge_info(t)
            if lim:
                out.append(f"Rule of thumb: this turn's limit is {lim[0]:.0f}s (now {lim[1]:.0f}s).")
        out.append(f"Situation: {situation}.")
        return "\n".join(out)

    def _conductor_step(self, t):
        e, cd, c = self.eng, self.conductor, self.eng.cur
        names = [s.name for s in e.seats]
        if c is not None and c.counted and e.floor == c.seat:          # someone is talking
            self.cd_free_since = self.cd_plan = self.cd_next_ask = None
            self.cd_silences = 0
            key = ("turn", id(c))
            if t - self.cd_last_ask >= 8 or len(self.requests) != self.cd_req_n:
                if cd.ask(key, self._timeline(t, f"{names[c.seat]} is still holding; "
                                                 "decide now, and for the moment they stop"), names):
                    self.cd_last_ask, self.cd_req_n = t, len(self.requests)
            d = cd.get(key)
            if d and d["now"] == "nudge" and not (self.nudge and self.nudge["turn"] is c):
                inv = d["action"] == "invite"
                self._heads_up(c, t, d["target"] if inv else None, f"Claude: {d['why']}", "claude",
                               line=d["line"] if inv else None, style=d["style"])
            self._nudge_step(t, scale=1.5, long_turns=False)   # backstop: nobody stays out forever
            return
        free = (c is None and e.floor is None and not self.pending
                and self.handoff.open is None and not self.prompt)
        if not free:
            self.cd_free_since = self.cd_plan = self.cd_next_ask = None
            return
        last = e.last_counted
        if last is None:
            return                                   # nobody has talked yet
        if self.requests:                            # a squeeze always goes first (playtest
            seat = min(self.requests, key=self.requests.get)   # 12/1: Claude invited Grok
            d = cd.get(("turn", id(last)))           # while Claude-the-person waited)
            line = d["line"] if d and d["action"] == "invite" and d["target"] == seat else None
            o = self.handoff.request_invitation(e, t, seat, self.requests.pop(seat))
            if o and line:
                o["line"], o["src"] = line, "claude"
            self._show_offer(o, t)
            self.cd_free_since = self.cd_plan = None
            return
        if self.cd_free_since is None:               # the floor just became free
            self.cd_free_since = t
            self.cd_key = ("turn", id(last))         # the decision prepared during their turn
            self.cd_silences = 0
            if cd.get(self.cd_key) is None:
                cd.ask(self.cd_key, self._timeline(t, "the floor just became free"), names)
        if self.cd_plan is None:
            d = cd.get(self.cd_key)
            if d:
                base = self.cd_free_since if self.cd_key[0] == "turn" else t   # app clock
                self.cd_plan = {"d": d, "at": base + d["after_s"]}
            elif t - self.cd_free_since > 5 and self.cd_key[0] == "turn":
                self._rule_fallback(t)               # Claude too slow for this gap
                return
        if self.cd_plan and t >= self.cd_plan["at"]:
            d, self.cd_plan = self.cd_plan["d"], None
            self._cd_execute(d, t)
            self.cd_key = ("done", id(last), self.cd_silences)
            self.cd_next_ask = t + 8
        if self.cd_next_ask is not None and t >= self.cd_next_ask and self.cd_silences < 4:
            self.cd_silences += 1
            self.cd_key = ("silence", id(last), self.cd_silences)
            quiet = t - self.cd_free_since
            if cd.ask(self.cd_key, self._timeline(t, f"nobody has held a pad for {quiet:.0f}s"), names):
                self.cd_next_ask = None
            else:
                self.cd_next_ask = t + 2

    def _rule_fallback(self, t):
        self.cd_key = ("fallback", self.cd_free_since)
        self.cd_next_ask = t + 8
        h = self.handoff
        if self.requests:
            seat = min(self.requests, key=self.requests.get)
            self._show_offer(h.request_invitation(self.eng, t, seat, self.requests.pop(seat)), t)
            return
        target = h.candidate(self.eng, t)
        if target is not None:
            self._show_offer(h.open_offer(self.eng, t, target, self.learner.choose(), None, "local",
                                          "Claude was slow; rules decided"), t)

    def _cd_execute(self, d, t):
        e = self.eng
        act = d["action"]
        self.record("conductor", action=act, target=d["target"], why=d["why"])
        h = self.handoff
        if act == "invite" and d["target"] is not None:
            p = h.passes(d["target"])
            if (len(h.offers.get(d["target"], [])) >= h.MAX_OFFERS
                    or (p and t - h.last_offer_t.get(d["target"], -1e9) < h.PASS_COOLDOWN * p)):
                self.record("conductor_skipped", target=d["target"], why="passed recently")
                return                               # respect passes: no nagging
        if act == "invite" and d["target"] is not None and not e.seats[d["target"]].hand_on:
            asked = self.requests.pop(d["target"], None) is not None
            o = self.handoff.open_offer(e, t, d["target"], d["style"], d["line"] or None, "claude",
                                        f"Claude: {d['why']}", request=asked)
            self._show_offer(o, t)
        elif act == "group_prompt":
            text = d["line"] or "Anyone want to jump in?"
            self.prompt = {"id": len(self.log) + 1, "kind": "group", "target": None, "style": "glow",
                           "why": f"Claude: {d['why']}", "src": "claude", "t0": t, "text": text,
                           "until": t + 8, "group": True}
            self.log.append({"id": self.prompt["id"], "t": round(t), "kind": "group prompt",
                             "text": f"{text} ({d['why']})", "src": "claude", "outcome": None})
            self.log = self.log[-30:]
        elif act == "new_topic" and not self.topic_busy:
            self.topic_busy, self.topic_t = True, t
            if self.advisor and self.advisor.client:
                threading.Thread(target=self._idle_topic, daemon=True).start()
            else:
                self._idle_topic()

    def _nudge_info(self, t):
        """(limit, turn length) for the current speaker under nudge_limit()."""
        e, c = self.eng, self.eng.cur
        if c is None or not c.counted:
            return None
        done = [x.end - x.start for x in e.turns[-8:] if x.counted and x.end is not None]
        base = min(NUDGE_MAX, max(NUDGE_MIN, 2 * statistics.median(done))) if done else NUDGE_DEFAULT
        minutes = (t - e.start_t) / 60 if e.start_t is not None else 0.0
        share = e.talk_share(t).get(c.seat, 0.0)
        fair = 1.0 / max(1, len(e.active_seats()))
        return nudge_limit(base, minutes, share, fair, self._trend(c.seat, t)), e.current_turn_len(t)

    def _sample_shares(self, t):
        e, c = self.eng, self.eng.cur
        talked = any(x.counted for x in e.turns) or (c is not None and c.counted)
        if talked and (not self.share_hist or t - self.share_hist[-1][0] >= 5):
            self.share_hist.append((t, e.talk_share(t)))
            self.share_hist = [x for x in self.share_hist if t - x[0] <= 90]

    def _trend(self, seat, t):
        """Change in this seat's talk share over the last ~60 s (0 if too new)."""
        old = next(((ts, sh) for ts, sh in self.share_hist if t - ts <= 60), None)
        if not old or t - old[0] < 20:
            return 0.0
        return self.eng.talk_share(t).get(seat, 0.0) - old[1].get(seat, 0.0)

    def _nudge_step(self, t, scale=1.0, long_turns=True):
        """Local heads-up triggers. Rules mode: everything at scale 1. Conductor
        mode: a backstop. A waiting squeeze still gets its heads-up after
        WANT_IN_WAIT (the team wants that one fast); "left out" waits 1.5x; there
        is no long-turn rule (Claude judges stories vs. monologues)."""
        e, c = self.eng, self.eng.cur
        self._sample_shares(t)
        if c is None or not c.counted or e.floor != c.seat:
            return
        if self.nudge and self.nudge["turn"] is c:
            return
        names = [x.name for x in e.seats]
        minutes = (t - e.start_t) / 60 if e.start_t is not None else 0.0
        if self.requests:                                  # someone is waiting to get in
            seat, ts = min(self.requests.items(), key=lambda kv: kv[1])
            if t - ts >= WANT_IN_WAIT:
                return self._heads_up(c, t, seat, f"{names[seat]} wants in ({t - ts:.0f}s)", "local")
        lo = self._left_out(t)                             # a pair keeping the third out
        if lo and lo[1] >= exclude_limit(minutes, self.exclude_base) * scale:
            return self._heads_up(c, t, lo[0], f"{names[lo[0]]} left out for {lo[1]:.0f}s", "local")
        if not long_turns:
            return
        info = self._nudge_info(t)
        if info and info[1] >= info[0]:
            share = e.talk_share(t).get(c.seat, 0.0)
            why = (f"{info[1]:.0f}s turn >= limit {info[0]:.0f}s ({minutes:.1f} min in, "
                   f"{round(100 * share)}% share)")
            nxt = min(self.requests, key=self.requests.get) if self.requests else self.handoff.candidate(e, t)
            self._heads_up(c, t, nxt, why, "local")

    def _left_out(self, t):
        """(seat, seconds out, turns by others since) for whoever the others have
        kept out longest, while someone talks; None if nobody qualifies."""
        e, c = self.eng, self.eng.cur
        if c is None or e.start_t is None:
            return None
        best = None
        for st in e.active_seats():
            if st.idx == c.seat or st.hand_on:
                continue
            last = self.handoff.last_offer_t.get(st.idx, -1e9)
            if t - last < 30 * (1 + self.handoff.passes(st.idx)):
                continue                                   # just invited: don't nag
            ends = [x.end for x in e.turns if x.seat == st.idx and x.counted and x.end is not None]
            since = max(ends) if ends else e.start_t
            others = sum(1 for x in e.turns if x.counted and x.start >= since and x.seat != st.idx)
            if others >= 3 and (best is None or t - since > best[1]):
                best = (st.idx, t - since, others)
        return best

    def _heads_up(self, c, t, nxt, why, src, line=None, style=None):
        name = self.eng.seats[c.seat].name
        self.handoff.nudged_turn = c
        self.nudge = {"seat": c.seat, "turn": c, "name": name, "why": why, "next": nxt,
                      "t0": t, "line": line, "style": style, "src": src}
        nxt_name = f", {self.eng.seats[nxt].name} next" if nxt is not None else ""
        self.log.append({"id": len(self.log) + 1, "t": round(t), "kind": "heads-up",
                         "text": f"{name}, wrap up soon{nxt_name} ({why})", "src": src, "outcome": None})
        self.log = self.log[-30:]
        self.record("heads_up", seat=c.seat, why=why, next=nxt, src=src)

    def _escalate(self, t):
        """Heads-up -> handoff. When the speaker lets go, hand to the next person
        right away. If they keep going HEADS_UP_S past the heads-up, the arrow
        turns anyway (the final nail)."""
        hu, e, h = self.nudge, self.eng, self.handoff
        if not hu:
            return
        if e.floor != hu["seat"]:
            if e.floor is None and h.open is None and not self.prompt:
                self._hand_to_next(hu, t)
            self.nudge = None
        elif t - hu["t0"] >= HEADS_UP_S and not hu.get("nailed") and h.open is None and not self.prompt:
            hu["nailed"] = True
            self._hand_to_next(hu, t)

    def _hand_to_next(self, hu, t):
        e = self.eng
        nxt = min(self.requests, key=self.requests.get) if self.requests else hu.get("next")
        if nxt is None:
            nxt = self.handoff.candidate(e, t)
        if nxt is None or nxt == hu["seat"] or e.seats[nxt].hand_on:
            return
        asked = self.requests.pop(nxt, None) is not None
        line, style, src = hu.get("line"), hu.get("style"), hu["src"]
        if not line and self._conductor_ready():           # Claude's prepared words, if any
            d = self.conductor.get(("turn", id(hu["turn"])))
            if d and d["action"] == "invite" and d["target"] == nxt and d["line"]:
                line, style, src = d["line"], d["style"], "claude"
        if not line and self.advisor and not self._conductor_ready():
            a = self.advisor.get(nxt, t)
            if a:
                line, style, src = a["line"], a["style"], "claude"
        o = self.handoff.open_offer(e, t, nxt, style or "point", line or None, src,
                                    f"after heads-up: {hu['why']}", request=asked)
        self._show_offer(o, t)

    def _idle_step(self, t):
        """Nobody has touched a pad for IDLE_TOPIC_S: move on to a new topic."""
        e = self.eng
        if (not self.topic or self.topic_busy or self.prompt or self.requests or self.pending
                or e.cur is not None or e.floor is not None
                or t - max(e.last_activity, self.topic_t) < IDLE_TOPIC_S):
            return
        self.topic_busy = True
        self.topic_t = t
        if self.advisor and self.advisor.client:
            threading.Thread(target=self._idle_topic, daemon=True).start()
        else:
            self._idle_topic()

    def _idle_topic(self):
        try:
            avoid = self.recent_topics[-6:]
            topic = self.advisor.topic(avoid) if self.advisor else None
            src = "claude" if topic else "local"
            topic = topic or random.choice([x for x in TOPICS if x not in avoid] or TOPICS)
            self.set_topic(topic)
            with self.lock:
                t = self.now()
                self.recent_topics.append(topic)
                self.topic_src = src
                self.flash_until = t + 1.5            # the whole ring flashes: new topic
                self.log.append({"id": len(self.log) + 1, "t": round(t), "kind": "topic",
                                 "text": f"Quiet for {IDLE_TOPIC_S:.0f}s, new topic: {topic}", "src": src, "outcome": None})
                self.log = self.log[-30:]
        finally:
            self.topic_busy = False

    def _execute(self, a, t):
        names = [s.name for s in self.eng.seats]
        self.record("action", kind=a.kind, goal=a.goal, target=a.target, other=a.other, id=a.id)
        if a.kind == "wrap_up":
            if self.board:
                self.board.vibrate(a.target, 2)
            self.log.append({"id": a.id, "t": round(t), "kind": a.kind, "who": names[a.target],
                             "text": f"(private buzz in {names[a.target]}'s pad)"})
            return
        if a.target is not None:
            self.servo_deg = max(0, min(270, self.bearings[a.target]))
        entry = {"id": a.id, "t": round(t), "kind": a.kind, "goal": a.goal,
                 "who": names[a.target] if a.target is not None else "group",
                 "text": "…", "src": None, "outcome": None}
        self.log.append(entry)
        self.log = self.log[-30:]
        self.prompt = {"id": a.id, "kind": a.kind, "target": a.target, "text": "…", "until": t + 25}
        stats = self._stats_line(t)

        def work():
            text, src = self.prompts.generate(a.kind, a.goal, names, a.target, a.other, stats)
            with self.lock:
                a.prompt, a.prompt_source = text, src
                entry["text"], entry["src"] = text, src
                if self.prompt and self.prompt["id"] == a.id:
                    self.prompt.update(text=text, src=src)
            self.record("prompt", id=a.id, text=text, src=src)

        threading.Thread(target=work, daemon=True).start()

    def _stats_line(self, t):
        e = self.eng
        sh = e.talk_share(t)
        parts = [f"{s.name}: {round(100 * sh.get(s.idx, 0))}% of talk, answered {s.responses_received}x, "
                 f"unanswered {s.unanswered}x" for s in e.active_seats()]
        return "; ".join(parts) + f". Pace {e.pace(t):.1f} turns/min."

    # ---------------- outputs ----------------
    def render_leds(self):
        """12 RGB pixels. Base: goal color breathing (faster when energy is low
        in energize mode). Floor holder: warm white pixel toward them.
        Active prompt: target pixel pulses; group prompts spin."""
        t = self.now()
        if self.handoff:
            return self._handoff_leds(t)
        g = GOAL_RGB[self.pol.goal]
        bal = self.eng.balance(t)
        speed = 1.2 + (2.0 if self.pol.goal == "energize" else 0.0)
        breath = 0.25 + 0.15 * math.sin(t * speed)
        base = 0.4 + 0.6 * bal            # unbalanced group -> dimmer, moodier ring
        px = [tuple(int(c * breath * base) for c in g) for _ in range(12)]
        if t < self.flash_until:          # goal just changed: full-ring flash
            return [g] * 12

        def pix(seat):
            return round(led_pos(self.bearings[seat])) % 12

        if self.eng.floor is not None:
            px[pix(self.eng.floor)] = (255, 200, 120)
        p = self.prompt
        if p:
            if p["target"] is not None and p["kind"] != "roundup":
                k = 0.5 + 0.5 * math.sin(t * 6)
                i = pix(p["target"])
                px[i] = tuple(int(c * (0.3 + 0.7 * k)) for c in g)
                px[(i + 1) % 12] = px[(i - 1) % 12] = tuple(int(c * 0.3 * k) for c in g)
            else:
                head = int(t * 10) % 12
                for d in range(4):
                    px[(head - d) % 12] = tuple(int(c * (1 - d / 4)) for c in g)
        return px

    def _handoff_leds(self, t):
        """One light vocabulary (bench 12/1: the old mix was confusing):
        calm warm breathing; white = talking; blue = wants in; orange blink on
        the speaker = heads-up, wrap up soon; bright warm pulse + the arrow =
        your turn; soft whole ring = a prompt for everyone or a new topic."""
        warm = (255, 120, 20)
        if t < self.flash_until:                    # new topic: the whole ring flashes
            return [tuple(int(c * 0.8) for c in warm)] * 12
        breath = 0.12 + 0.08 * math.sin(t * 1.2)
        px = [tuple(int(c * breath) for c in warm) for _ in range(12)]

        def at(seat):              # seats sit between two LEDs: both light up
            return led_pos(self.bearings[seat])

        p = self.prompt
        for seat in self.requests:     # squeezed to join: a calm blue "seen you"
            if not (p and p["target"] == seat):
                k = 0.5 + 0.5 * math.sin(t * 1.5)
                paint(px, at(seat), (40, 140, 255), gain=0.3 + 0.25 * k)
        if self.eng.floor is not None:
            paint(px, at(self.eng.floor), (255, 200, 120))
            if self.nudge and self.nudge["seat"] == self.eng.floor:   # time to pass it on
                paint(px, at(self.eng.floor), (255, 50, 10), gain=1.0 if int(t * 4) % 2 else 0.12)
        if p and p.get("group"):                    # a prompt for everyone: soft whole ring
            k = 0.5 + 0.5 * math.sin(t * 2.0)
            return [tuple(int(c * (0.25 + 0.35 * k)) for c in warm)] * 12
        if p:                                       # your turn: one light, whatever the style
            i = at(p["target"])
            k = 0.5 + 0.5 * math.sin(t * 5)
            paint(px, i, warm, spread=1.0, gain=0.3 + 0.2 * k)
            paint(px, i, (255, 170, 60), gain=0.55 + 0.45 * k)
        return px

    # ---------------- dashboard state ----------------
    def state(self):
        with self.lock:
            t = self.now()
            snap = self.eng.snapshot(t)
            for s in snap["seats"]:
                s["bearing"] = self.bearings[s["idx"]]
                s["hw"] = s["idx"] in self.hw_seats
            for e in self.log:
                a = next((h for h in self.pol.history if h.id == e["id"]), None)
                if a:
                    e["outcome"] = a.outcome
            return {
                **snap, "handoff": self.handoff is not None,
                "goal": self.pol.goal, "goals": GOALS,
                "monologue_s": round(self.pol.monologue_s()),
                "prompt": self.prompt and {k: self.prompt.get(k) for k in ("id", "kind", "target", "text", "style", "why", "src")},
                "servo": self.servo_deg,
                "leds": ["#%02x%02x%02x" % c for c in self.render_leds()],
                "led_center": LED_CENTER, "led_dir": LED_DIR,
                "log": list(reversed(self.log[-12:])),
                "learn": self.pol.stats()[self.pol.goal],
                "board": None if not self.board else {
                    "connected": self.board.connected, "caps": self.board.caps},
                "llm": {"on": self.prompts.client is not None, "err": self.prompts.llm_error} if not self.advisor else
                       {"on": self.advisor.client is not None, "err": self.advisor.err,
                        "calls": self.advisor.calls, "ok": self.advisor.ok},
                "styles": self.learner.summary() if self.learner else None,
                "topic": self.topic, "topic_src": getattr(self, "topic_src", None),
                "conductor": None if not self.conductor else {
                    "on": self.conductor_on, "available": self.conductor.available,
                    "active": self._conductor_ready(), "calls": self.conductor.calls,
                    "ok": self.conductor.ok, "err": self.conductor.err,
                    "last": self.conductor.decision and {k: self.conductor.decision[k]
                                                         for k in ("now", "action", "why")}},
                "nudge": self.nudge and {**{k: self.nudge[k] for k in ("seat", "name", "why", "next")},
                                         "next_name": None if self.nudge.get("next") is None
                                         else self.eng.seats[self.nudge["next"]].name},
                "requests": [{"seat": k, "name": self.eng.seats[k].name, "age": round(t - v)}
                             for k, v in sorted(self.requests.items(), key=lambda kv: kv[1])],
            }


def make_handler(hub: Hub):
    page = os.path.join(HERE, "static", "index.html")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with open(page, "rb") as dashboard:
                    b = dashboard.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            elif self.path == "/api/state":
                self._json(hub.state())
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json({"error": "bad json"}, 400)
            p = self.path
            if p == "/api/start":
                return self._json({"ok": True, **hub.start()})
            if p == "/api/new-group":
                hub.new_group()
            elif p == "/api/pad":
                hub.pad(int(body["seat"]), bool(body["on"]), "sim")
            elif p == "/api/goal":
                hub.set_goal(body["goal"])
            elif p == "/api/conductor":
                hub.set_conductor(body.get("on", True))
            elif p == "/api/topic":
                hub.set_topic(body.get("topic", ""))
            elif p == "/api/names":
                hub.set_names(body["names"])
            elif p == "/api/active":
                hub.set_active(int(body["seat"]), body["active"])
            elif p == "/api/feedback":
                hub.feedback(bool(body["good"]))
            elif p == "/api/button":
                hub.button(int(body["id"]))
            elif p == "/api/calibrate" and hub.board:
                hub.board.recalibrate()
            else:
                return self._json({"error": "not found"}, 404)
            self._json({"ok": True})

    return H


def main():
    ap = argparse.ArgumentParser(prog="python -m hearth")
    ap.add_argument("--names", default=None, help="comma-separated seat names")
    ap.add_argument("--port", default=None, help="serial port (default $HEARTH_PORT or wchusbserial210)")
    ap.add_argument("--no-board", action="store_true", help="simulation only")
    ap.add_argument("--no-llm", action="store_true", help="offline prompt bank only")
    ap.add_argument("--experimental", action="store_true", help="run the original multi-goal policy")
    ap.add_argument("--topic", default="", help="optional context for prompts, e.g. 'ECE M119 demo day'")
    ap.add_argument("--http", type=int, default=8000)
    ap.add_argument("--demo", action="store_true",
                    help="filming: Start always gives the Thanksgiving topic; left-out heads-up after ~25 s")
    args = ap.parse_args()

    default_names = "Ana,Ben,Cy,Dee" if args.experimental else "Grok,Claude,ChatGPT"
    names = [n.strip() for n in (args.names or default_names).split(",") if n.strip()]
    if not 1 <= len(names) <= 4 or (not args.experimental and len(names) != 3):
        ap.error("use three names for the demo, or one to four with --experimental")
    board = None
    if not args.no_board:
        from .board import Board

        board = Board(args.port) if args.port else Board()
    hub = Hub(names, board=board, use_llm=not args.no_llm, topic=args.topic, handoff=not args.experimental,
              demo=args.demo)
    threading.Thread(target=hub.run, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", args.http), make_handler(hub))
    print(f"HEARTH running: http://localhost:{args.http}   (Ctrl-C to quit)")
    if hub.advisor:
        print(f"Claude advisor: {'on' if hub.advisor.client else 'OFF (local decisions only)'}"
              + (f" ({hub.advisor.err})" if hub.advisor.err else ""))
    else:
        print(f"LLM prompts: {'on' if hub.prompts.client else 'OFF (offline bank)'}"
              + (f" ({hub.prompts.llm_error})" if hub.prompts.llm_error else ""))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
