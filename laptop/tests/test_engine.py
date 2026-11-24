import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from hearth.engine import Engine  # noqa: E402
from hearth.policy import Policy, PolicyConfig  # noqa: E402

NAMES = ["Ana", "Ben", "Cy", "Dee"]


def talk(e, seat, start, dur):
    """Hand down at start, up at start+dur, ticking every 0.1 s."""
    e.pad(seat, True, start)
    t = start
    while t < start + dur:
        t = round(t + 0.1, 2)
        e.tick(t)
    e.pad(seat, False, start + dur)


def idle(e, start, dur):
    t = start
    while t < start + dur:
        t = round(t + 0.1, 2)
        e.tick(t)


class EngineTests(unittest.TestCase):
    def test_response_edge(self):
        e = Engine(NAMES)
        talk(e, 0, 0, 5)
        talk(e, 1, 6, 4)          # Ben answers Ana within 5 s
        self.assertEqual(e.edges.get((0, 1)), 1)
        self.assertEqual(e.seats[0].responses_received, 1)
        self.assertEqual(e.seats[1].responses_given, 1)

    def test_unanswered(self):
        e = Engine(NAMES)
        talk(e, 2, 0, 4)
        idle(e, 4, 8)             # nobody picks up within 5 s
        self.assertEqual(e.seats[2].unanswered, 1)
        talk(e, 0, 12, 3)         # too late to count as a response
        self.assertEqual(e.edges, {})

    def test_short_tap_is_not_a_turn(self):
        e = Engine(NAMES)
        talk(e, 0, 0, 5)
        talk(e, 1, 5.5, 0.4)      # quick tap
        idle(e, 6, 3)             # past regrab window
        self.assertEqual(e.seats[1].turns, 0)
        self.assertEqual(e.edges, {})

    def test_fidget_regrab_is_one_turn(self):
        # real-pad pattern: hand leaves for 0.3-1 s while "resting"
        e = Engine(NAMES)
        talk(e, 0, 0, 2.0)
        talk(e, 0, 2.6, 1.5)
        talk(e, 0, 4.9, 3.0)
        idle(e, 7.9, 3)
        self.assertEqual(e.seats[0].turns, 1)
        self.assertAlmostEqual(e.seats[0].talk_s, 7.9, places=1)

    def test_other_seat_cuts_regrab_window(self):
        e = Engine(NAMES)
        talk(e, 0, 0, 3)
        talk(e, 1, 3.5, 3)        # Ben grabs floor during Ana's regrab window
        idle(e, 6.5, 2)
        self.assertEqual(e.seats[0].turns, 1)
        self.assertEqual(e.seats[1].turns, 1)
        self.assertEqual(e.edges.get((0, 1)), 1)

    def test_floor_does_not_revert_to_resting_hand(self):
        e = Engine(NAMES)
        e.pad(0, True, 0)         # Ana rests her hand and forgets it
        idle(e, 0, 3)
        e.pad(1, True, 3)         # Ben takes the floor
        idle(e, 3, 3)
        e.pad(1, False, 6)
        idle(e, 6, 3)
        self.assertIsNone(e.floor)

    def test_unheard_ranks_ignored_person(self):
        e = Engine(NAMES)
        t = 0.0
        # Ana and Ben volley; Cy talks twice and is never answered; Dee talks some
        for _ in range(6):
            talk(e, 0, t, 6); t += 7
            talk(e, 1, t, 6); t += 7
        talk(e, 2, t, 3); t += 3
        idle(e, t, 7); t += 7
        talk(e, 3, t, 4); t += 5
        talk(e, 0, t, 5); t += 5
        talk(e, 2, t, 3); t += 3
        idle(e, t, 7); t += 7
        u = e.unheard_scores(t)
        self.assertEqual(max(u, key=u.get), 2)
        self.assertGreater(e.balance(t), 0)
        self.assertLess(e.balance(t), 1)


class PolicyTests(unittest.TestCase):
    def _volley_ignoring_cy(self):
        e = Engine(NAMES)
        t = 0.0
        for _ in range(4):
            talk(e, 0, t, 5); t += 6
            talk(e, 1, t, 5); t += 6
            talk(e, 3, t, 3); t += 4
        talk(e, 2, t, 2); t += 2
        idle(e, t, 6); t += 6
        return e, t

    def test_spotlight_or_bridge_targets_unheard(self):
        e, t = self._volley_ignoring_cy()
        p = Policy(e, PolicyConfig(), rng=random.Random(1))
        acts = []
        for i in range(30):
            acts += p.step(t + i * 0.1)
        main = [a for a in acts if a.kind != "wrap_up"]
        self.assertTrue(main, "policy should intervene")
        self.assertIn(main[0].kind, ("spotlight", "bridge"))
        self.assertEqual(main[0].target, 2)

    def test_sensor_judged_success_updates_beta(self):
        e, t = self._volley_ignoring_cy()
        p = Policy(e, PolicyConfig(), rng=random.Random(1))
        a = next(a for i in range(30) for a in p.step(t + i * 0.1) if a.kind != "wrap_up")
        t2 = t + 4
        talk(e, a.target, t2, 3)  # the target speaks up
        p.step(t2 + 3.1)
        self.assertEqual(a.outcome, "success")
        self.assertEqual(p.beta[a.goal][a.kind][0], 2.0)

    def test_button_overrides_sensor(self):
        e, t = self._volley_ignoring_cy()
        p = Policy(e, PolicyConfig(), rng=random.Random(1))
        a = next(a for i in range(30) for a in p.step(t + i * 0.1) if a.kind != "wrap_up")
        talk(e, a.target, t + 4, 3)
        p.step(t + 7.1)
        p.feedback(False, t + 8)
        self.assertEqual(a.outcome, "fail")
        self.assertEqual(p.beta[a.goal][a.kind], [1.0, 2.0])

    def test_wrap_up_on_monologue(self):
        e = Engine(NAMES)
        p = Policy(e, PolicyConfig())
        e.pad(0, True, 0)
        kinds = []
        for i in range(1, 500):
            e.tick(i * 0.1)
            kinds += [a.kind for a in p.step(i * 0.1)]
        self.assertIn("wrap_up", kinds)

    def test_cooldown_limits_interventions(self):
        e, t = self._volley_ignoring_cy()
        p = Policy(e, PolicyConfig(), rng=random.Random(1))
        n = 0
        for i in range(200):          # 20 s of silence
            e.tick(t + i * 0.1)
            n += sum(1 for a in p.step(t + i * 0.1) if a.kind != "wrap_up")
        self.assertEqual(n, 1)


if __name__ == "__main__":
    unittest.main()
