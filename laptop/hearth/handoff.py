"""Offer the third seat one optional opening after a quick A-to-B handoff."""


class Handoff:
    def __init__(self):
        self.offered = set()

    def invitation(self, engine, now):
        turn = engine.last_counted
        if engine.cur or not turn or turn.end is None or turn.responded_to is None:
            return None
        age = now - turn.end
        if age > 4:
            return None
        if age < 3 and now - engine.mic_t < 0.5 and engine.speaking_now():
            return None
        for seat in engine.active_seats():
            if seat.turns == 0 and not seat.hand_on and seat.idx not in self.offered:
                self.offered.add(seat.idx)
                return seat.idx
        return None
