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
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .advisor import Advisor, summarize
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
    def __init__(self, names, board=None, use_llm=True, bearings=None, topic="", handoff=False, persist=True):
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
            self.advisor.request(seat, summarize(self.eng, self.handoff, seat, t, self.topic, asked=True))

    def set_topic(self, topic):
        with self.lock:
            self.topic = str(topic or "").strip()[:120]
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
        if h.seen > n_before:          # a new counted turn: ask Claude ahead of time
            nxt = min(self.requests, key=self.requests.get) if self.requests else h.candidate(self.eng, t)
            if nxt is not None and self.advisor:
                self.advisor.request(nxt, summarize(self.eng, h, nxt, t, self.topic, asked=nxt in self.requests))
        for seat, ts in list(self.requests.items()):   # fulfilled or stale requests
            if self.eng.seats[seat].hand_on or self.eng.floor == seat or t - ts > REQUEST_TTL:
                del self.requests[seat]
                if t - ts > REQUEST_TTL:
                    self.record("request_expired", seat=seat)
        o = None
        if self.requests and h.open is None and self.eng.cur is None and self.eng.floor is None:
            seat = min(self.requests, key=self.requests.get)     # earliest squeeze first
            o = h.request_invitation(self.eng, t, seat, self.requests.pop(seat))
        if o is None:
            o = h.invitation(self.eng, t)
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
        # Clear once the offer resolves (taken, passed after MIN_OPEN, or expired),
        # not the instant anyone touches a pad: that cut off the servo mid-turn.
        if self.prompt and (h.open is None or t > self.prompt["until"]):
            self.prompt = None
        p = self.prompt
        self.servo_deg = self.bearings[p["target"]] if p and p["style"] == "point" else 135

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
        """Warm idle breathing; a white pixel toward whoever holds the floor;
        an invitation pulses toward its seat: point = bright and fast,
        glow = soft, slow and wider."""
        warm = (255, 120, 20)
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
        if p:
            i = at(p["target"])
            if p.get("style") == "glow":
                k = 0.5 + 0.5 * math.sin(t * 2.5)
                paint(px, i, warm, spread=2.0, gain=0.7 * (0.3 + 0.7 * k))
            else:
                k = 0.5 + 0.5 * math.sin(t * 7)
                paint(px, i, warm, spread=1.0, gain=0.35 * k)
                paint(px, i, (255, 170, 60), gain=0.35 + 0.65 * k)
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
                "topic": self.topic,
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
            if p == "/api/new-group":
                hub.new_group()
            elif p == "/api/pad":
                hub.pad(int(body["seat"]), bool(body["on"]), "sim")
            elif p == "/api/goal":
                hub.set_goal(body["goal"])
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
    args = ap.parse_args()

    default_names = "Ana,Ben,Cy,Dee" if args.experimental else "Ana,Ben,Cy"
    names = [n.strip() for n in (args.names or default_names).split(",") if n.strip()]
    if not 1 <= len(names) <= 4 or (not args.experimental and len(names) != 3):
        ap.error("use three names for the demo, or one to four with --experimental")
    board = None
    if not args.no_board:
        from .board import Board

        board = Board(args.port) if args.port else Board()
    hub = Hub(names, board=board, use_llm=not args.no_llm, topic=args.topic, handoff=not args.experimental)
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
