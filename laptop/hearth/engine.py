"""Conversation model: who holds the floor, turns, and who responded to whom.

Inputs are timestamped events (pad on/off per seat, mic level). No audio
content is used. Everything here is pure logic with an injectable clock so it
is unit-tested and replayable.

Key rules (design decisions, see CLAUDE.md):
- FLOOR = the seat whose hand went down most recently, while it stays down.
  When that hand lifts, the floor is EMPTY. It never reverts to someone whose
  hand was already resting. Strangers forget to lift their hand, and a fresh
  placement is the only reliable "I'm talking now" signal.
- REGRAB: if the holder lifts and re-places within regrab_s and nobody else
  took the floor, it is the SAME turn. (Real pad, 11/24: a fidgeting hand left
  the pad for 0.3-1 s at a time. The firmware reports that truthfully; we
  absorb it here.)
- A TURN counts once the floor has been held >= min_turn_s. Shorter holds are
  taps / backchannel and are ignored for stats.
- B RESPONDED TO A when B's counted turn starts within response_window_s after
  A's last counted turn ended (or overlaps it). That adds edge A->B and
  A.responses_received += 1. If nobody else takes a counted turn in the
  window, A's turn was UNANSWERED.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field


@dataclass
class EngineConfig:
    min_turn_s: float = 1.2
    regrab_s: float = 1.5
    response_window_s: float = 5.0
    mic_speech_margin_db: float = 6.0   # above rolling noise floor = speech
    require_speech: bool = False         # if True and mic present, silent holds don't count


@dataclass
class Seat:
    idx: int
    name: str
    active: bool = True
    hand_on: bool = False
    hand_since: float = 0.0
    turns: int = 0
    talk_s: float = 0.0
    responses_received: int = 0
    responses_given: int = 0
    unanswered: int = 0
    last_turn_end: float | None = None
    turn_lengths: list = field(default_factory=list)


@dataclass
class Turn:
    seat: int
    start: float
    end: float | None = None
    counted: bool = False
    responded_to: int | None = None   # seat this turn responded to
    speech_frac: float | None = None
    _mic_hits: int = 0
    _mic_n: int = 0


class Engine:
    def __init__(self, names, cfg: EngineConfig | None = None):
        self.cfg = cfg or EngineConfig()
        self.seats = [Seat(i, n) for i, n in enumerate(names)]
        self.edges: dict[tuple[int, int], int] = {}   # (from A, to B): B responded to A
        self.turns: list[Turn] = []
        self.floor: int | None = None
        self.cur: Turn | None = None
        self.last_counted: Turn | None = None   # most recent counted turn (ended or not)
        self.pending_answer: Turn | None = None  # ended counted turn awaiting a response
        self.last_activity = 0.0
        self.lift_t: float | None = None   # holder lifted at; turn ends after regrab_s
        self.start_t: float | None = None
        self.noise_floor_db: float | None = None
        self.mic_db: float | None = None
        self.mic_t = -1e9
        self.listeners = []   # callables(kind, payload)

    # ---------------- inputs ----------------
    def pad(self, seat: int, on: bool, t: float):
        if self.start_t is None:
            self.start_t = t
        if not (0 <= seat < len(self.seats)):
            return
        s = self.seats[seat]
        if on == s.hand_on:
            return
        s.hand_on = on
        self.last_activity = t
        if on:
            s.hand_since = t
            if self.lift_t is not None and self.cur and self.cur.seat == seat \
                    and t - self.lift_t <= self.cfg.regrab_s:
                self.lift_t = None          # fidget: same turn continues
                self.floor = seat
                self._emit("floor", seat)
                return
            if self.lift_t is not None:
                self._end_turn(self.lift_t)
                self.lift_t = None
            else:
                self._end_turn(t)
            self.floor = seat
            self.cur = Turn(seat, t)
            self._emit("floor", seat)
        elif self.floor == seat:
            self.lift_t = t
            self.floor = None
            self._emit("floor", None)

    def mic(self, db: float, t: float):
        self.mic_db, self.mic_t = db, t
        # rolling noise floor: follows quiet moments fast, loud ones slowly
        if self.noise_floor_db is None:
            self.noise_floor_db = db
        elif db < self.noise_floor_db:
            self.noise_floor_db += 0.3 * (db - self.noise_floor_db)
        else:
            self.noise_floor_db += 0.002 * (db - self.noise_floor_db)
        if self.cur:
            self.cur._mic_n += 1
            if self.speaking_now():
                self.cur._mic_hits += 1

    def tick(self, t: float):
        if self.start_t is None:
            self.start_t = t
        if self.lift_t is not None and t - self.lift_t > self.cfg.regrab_s:
            self._end_turn(self.lift_t)
            self.lift_t = None
        c = self.cur
        if c and not c.counted and self.lift_t is None and t - c.start >= self.cfg.min_turn_s:
            self._count_turn(c)
        p = self.pending_answer
        if p and p.end is not None and t - p.end > self.cfg.response_window_s:
            self.seats[p.seat].unanswered += 1
            self.pending_answer = None
            self._emit("unanswered", p.seat)

    # ---------------- internals ----------------
    def _count_turn(self, c: Turn):
        c.counted = True
        s = self.seats[c.seat]
        s.turns += 1
        prev = self.last_counted
        if prev and prev.seat != c.seat:
            gap_ok = prev.end is None or c.start - prev.end <= self.cfg.response_window_s
            if gap_ok:
                c.responded_to = prev.seat
                key = (prev.seat, c.seat)
                self.edges[key] = self.edges.get(key, 0) + 1
                self.seats[prev.seat].responses_received += 1
                s.responses_given += 1
                if self.pending_answer is prev:
                    self.pending_answer = None
                self._emit("response", key)
        elif prev and prev.seat == c.seat and self.pending_answer is prev:
            # same person picked up again: nobody answered them
            self.seats[prev.seat].unanswered += 1
            self.pending_answer = None
        self.last_counted = c
        self.turns.append(c)
        self._emit("turn", c.seat)

    def _end_turn(self, t: float):
        c = self.cur
        if not c:
            return
        c.end = t
        if not c.counted and t - c.start >= self.cfg.min_turn_s:
            self._count_turn(c)
        if c.counted:
            if c._mic_n:
                c.speech_frac = c._mic_hits / c._mic_n
            if self.cfg.require_speech and c.speech_frac is not None and c.speech_frac < 0.2:
                self._uncount(c)
            else:
                s = self.seats[c.seat]
                s.talk_s += t - c.start
                s.last_turn_end = t
                s.turn_lengths.append(t - c.start)
                self.pending_answer = c
        self.cur = None

    def _uncount(self, c: Turn):
        s = self.seats[c.seat]
        s.turns -= 1
        if c.responded_to is not None:
            key = (c.responded_to, c.seat)
            self.edges[key] -= 1
            self.seats[c.responded_to].responses_received -= 1
            s.responses_given -= 1
        c.counted = False
        if self.turns and self.turns[-1] is c:
            self.turns.pop()

    def _emit(self, kind, payload):
        for fn in self.listeners:
            fn(kind, payload)

    # ---------------- derived state ----------------
    def speaking_now(self) -> bool:
        if self.mic_db is None or self.noise_floor_db is None:
            return False
        return self.mic_db > self.noise_floor_db + self.cfg.mic_speech_margin_db

    def active_seats(self):
        return [s for s in self.seats if s.active]

    def current_turn_len(self, t: float) -> float:
        if not self.cur:
            return 0.0
        return (self.lift_t if self.lift_t is not None else t) - self.cur.start

    def talk_share(self, t: float) -> dict[int, float]:
        live = {s.idx: s.talk_s for s in self.active_seats()}
        if self.cur and self.cur.counted and self.cur.seat in live:
            live[self.cur.seat] += self.current_turn_len(t)
        tot = sum(live.values())
        n = len(live) or 1
        return {k: (v / tot if tot > 0 else 1 / n) for k, v in live.items()}

    def balance(self, t: float) -> float:
        """1 - normalized Gini of talk share. 1 = perfectly even, 0 = one person."""
        shares = sorted(self.talk_share(t).values())
        n = len(shares)
        if n < 2:
            return 1.0
        g = sum((2 * (i + 1) - n - 1) * x for i, x in enumerate(shares)) / (n * sum(shares) or 1)
        return max(0.0, 1 - g * n / (n - 1))

    def connectedness(self) -> float:
        act = [s.idx for s in self.active_seats()]
        pairs = [(a, b) for i, a in enumerate(act) for b in act[i + 1:]]
        if not pairs:
            return 1.0
        linked = sum(1 for a, b in pairs if self.edges.get((a, b)) or self.edges.get((b, a)))
        return linked / len(pairs)

    def pace(self, t: float, window_s: float = 120.0) -> float:
        """Counted turns per minute over the recent window."""
        start = max(self.start_t or t, t - window_s)
        span = max(30.0, t - start)
        n = sum(1 for c in self.turns if c.start >= start)
        return n * 60.0 / span

    def silence_s(self, t: float) -> float:
        if self.floor is not None:
            return 0.0
        return t - self.last_activity if self.last_activity else t - (self.start_t or t)

    def median_turn_s(self) -> float:
        lens = [c.end - c.start for c in self.turns[-20:] if c.end]
        return statistics.median(lens) if lens else 8.0

    def unheard_scores(self, t: float) -> dict[int, float]:
        """0..1: how much each person is going unheard. High = needs the spotlight.

        Blends (a) talking less than a fair share, (b) when they DO talk, nobody
        picks up (low response rate), (c) how long since they last had a turn.
        """
        shares = self.talk_share(t)
        n = len(shares) or 1
        out = {}
        for s in self.active_seats():
            share_def = max(0.0, 1 - shares[s.idx] * n)
            resolved = s.responses_received + s.unanswered
            resp_def = (1 - s.responses_received / resolved) if resolved else 0.5
            since = t - (s.last_turn_end or self.start_t or t)
            if self.floor == s.idx:
                since = 0.0
            recency = min(1.0, since / 90.0)
            out[s.idx] = round(0.4 * share_def + 0.4 * resp_def + 0.2 * recency, 3)
        return out

    def snapshot(self, t: float) -> dict:
        shares = self.talk_share(t)
        unheard = self.unheard_scores(t)
        return {
            "t": round(t - (self.start_t or t), 1),
            "floor": self.floor,
            "turn_len": round(self.current_turn_len(t), 1),
            "seats": [
                {
                    "idx": s.idx, "name": s.name, "active": s.active, "hand": s.hand_on,
                    "turns": s.turns, "talk_s": round(s.talk_s, 1),
                    "share": round(shares.get(s.idx, 0), 3),
                    "got_responses": s.responses_received, "unanswered": s.unanswered,
                    "unheard": unheard.get(s.idx, 0),
                }
                for s in self.seats
            ],
            "edges": [{"from": a, "to": b, "n": n} for (a, b), n in self.edges.items() if n > 0],
            "balance": round(self.balance(t), 3),
            "connected": round(self.connectedness(), 3),
            "pace": round(self.pace(t), 2),
            "silence": round(self.silence_s(t), 1),
            "mic_db": None if self.mic_db is None or t - self.mic_t > 2 else round(self.mic_db, 1),
            "noise_db": None if self.noise_floor_db is None else round(self.noise_floor_db, 1),
            "speaking": self.speaking_now(),
        }
