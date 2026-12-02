import unittest

from hearth.app import Hub


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(["A", "B", "C"], handoff=True, use_llm=False, persist=False)
        self.hub.record = lambda *args, **kwargs: None
        self.clock = 0
        self.hub.now = lambda: self.clock

    def tick(self, t):
        self.clock = t
        self.hub._tick([0])

    def pair(self, first, second):
        for start, seat in [(1, first), (4, second)]:
            self.tick(start)
            self.hub.pad(seat, True, "sim")
            self.tick(start + 2)
            self.hub.pad(seat, False, "sim")

    def test_changed_pair_and_pass(self):
        self.pair(0, 1)
        self.tick(8)
        self.assertEqual(self.hub.state()["prompt"]["target"], 2)
        self.tick(14)
        self.assertIsNone(self.hub.state()["prompt"])
        self.assertEqual(len(self.hub.log), 1)
        self.hub.new_group()
        self.pair(1, 2)
        self.tick(8)
        self.assertEqual(self.hub.state()["prompt"]["target"], 0)
        self.hub.pad(0, True, "sim")
        self.tick(8.1)
        self.assertIsNone(self.hub.state()["prompt"])

    def test_noise_only_delays(self):
        self.pair(0, 1)
        self.hub.eng.mic(-60, 7.8)
        self.hub.eng.mic(-20, 8)
        self.tick(8)
        self.assertIsNone(self.hub.prompt)
        self.hub.eng.mic(-20, 9)
        self.tick(9)
        self.assertEqual(self.hub.prompt["target"], 2)


class FakeAdvisor:
    def __init__(self, advice=None):
        self.advice, self.requests = advice, []

    def get(self, target, now):
        return self.advice if self.advice and self.advice["target"] == target else None

    def request(self, target, summary):
        self.requests.append((target, summary))
        return True

    def reset(self):
        pass


class AdaptiveTest(HandoffTest):
    def turn(self, seat, start, end):
        self.tick(start)
        self.hub.pad(seat, True, "sim")
        self.tick(end)
        self.hub.pad(seat, False, "sim")

    def test_slow_group_waits_longer(self):
        self.turn(0, 1, 3)
        self.turn(1, 6, 8)          # 3 s pause before answering
        self.tick(10.5)             # 2.5 s: a fast group would be invited by now
        self.assertIsNone(self.hub.prompt)
        self.tick(11.2)
        self.assertEqual(self.hub.prompt["target"], 2)

    def test_pass_is_learned_and_softened(self):
        self.pair(0, 1)
        self.tick(8)
        style = self.hub.prompt["style"]
        # A grabs the floor instead of C: that resolves the offer as a pass
        for start, seat in [(12, 0), (15, 1)]:
            self.turn(seat, start, start + 2)
        self.assertEqual(self.hub.log[-1]["outcome"], "fail")
        self.assertEqual(self.hub.learner.summary()[style]["passed"], 1)
        self.assertEqual(self.hub.handoff.passes(2), 1)
        self.tick(19)               # a new exchange, but C is still cooling down
        self.assertIsNone(self.hub.prompt)
        # after the cooldown, a new exchange re-offers it softly
        for start, seat in [(40, 0), (43, 1)]:
            self.turn(seat, start, start + 2)
        self.tick(47)
        self.assertEqual(self.hub.prompt["target"], 2)
        self.assertEqual(self.hub.prompt["style"], "glow")
        self.assertEqual(self.hub.servo_deg, 135)   # glow does not turn the servo

    def test_offer_survives_a_quick_interruption(self):
        self.pair(0, 1)
        self.tick(8)
        self.assertEqual(self.hub.prompt["target"], 2)
        self.hub.pad(0, True, "sim")          # A jumps back in after 1 s
        self.tick(9)
        self.assertEqual(self.hub.prompt["target"], 2)   # still offered to C
        if self.hub.prompt["style"] == "point":
            self.assertEqual(self.hub.servo_deg, self.hub.bearings[2])   # servo stays on C
        self.tick(11.2)                       # past MIN_OPEN with A still talking
        self.assertIsNone(self.hub.prompt)
        self.assertEqual(self.hub.log[-1]["outcome"], "fail")

    def test_take_counts_as_success(self):
        self.pair(0, 1)
        self.tick(8)
        style = self.hub.prompt["style"]
        self.hub.pad(2, True, "sim")
        self.tick(8.2)
        self.assertEqual(self.hub.log[-1]["outcome"], "success")
        self.assertEqual(self.hub.learner.summary()[style]["taken"], 1)

    def test_learner_survives_new_group(self):
        self.pair(0, 1)
        self.tick(8)
        self.tick(16)
        before = self.hub.learner.summary()
        self.hub.new_group()
        self.assertEqual(self.hub.learner.summary(), before)
        self.assertEqual(self.hub.handoff.passes(2), 0)

    def test_claude_advice_used_and_requested(self):
        fake = FakeAdvisor({"target": 2, "style": "point", "line": "C, which would you pick?", "why": "direct suits them"})
        self.hub.advisor = self.hub.handoff.advisor = fake
        self.pair(0, 1)
        self.assertTrue(fake.requests and fake.requests[0][0] == 2)
        self.assertNotIn("transcript", fake.requests[0][1].lower())
        self.tick(8)
        p = self.hub.prompt
        self.assertEqual((p["src"], p["style"], p["text"]), ("claude", "point", "C, which would you pick?"))
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[2])
        self.assertIn("direct suits them", p["why"])

    def test_no_advice_falls_back_locally(self):
        self.hub.advisor = self.hub.handoff.advisor = FakeAdvisor(None)
        self.pair(0, 1)
        self.tick(8)
        self.assertEqual(self.hub.prompt["src"], "local")
        self.assertIn(self.hub.prompt["style"], ("point", "glow"))


class AdvisorParseTest(unittest.TestCase):
    def test_parse(self):
        from hearth.advisor import Advisor, parse

        self.assertEqual(parse('ok {"style":"glow","line":"Cy, any thoughts?","why":"gentle"}')["style"], "glow")
        self.assertIsNone(parse('{"style":"shout","line":"hi there","why":""}'))
        self.assertIsNone(parse("not json"))
        self.assertIsNone(parse('{"style":"point","line":""}'))
        self.assertFalse(Advisor(use_llm=False).request(2, "x"))


class SqueezeTest(HandoffTest):
    """Squeeze to join: a short press while someone else talks is a request."""

    def test_squeeze_is_a_request_then_served_first(self):
        self.tick(1)
        self.hub.pad(0, True, "sim")            # A is talking
        self.tick(2)
        self.hub.pad(2, True, "sim")            # C squeezes briefly...
        self.tick(2.3)
        self.hub.pad(2, False, "sim")
        self.tick(2.5)
        self.assertIn(2, self.hub.requests)
        self.assertEqual(self.hub.eng.floor, 0)          # A keeps the floor
        self.assertEqual(self.hub.eng.seats[2].turns, 0)  # the squeeze was no turn
        self.assertEqual(self.hub.state()["requests"][0]["seat"], 2)
        self.hub.pad(0, False, "sim")           # A finishes
        self.tick(4.2)
        self.tick(6)                            # after the regrab window: an opening
        p = self.hub.prompt
        self.assertEqual(p["target"], 2)
        self.assertEqual(p["style"], "point")
        self.assertIn("squeezed", p["why"])
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[2])
        self.assertNotIn(2, self.hub.requests)
        before = self.hub.learner.summary()
        self.hub.pad(2, True, "sim")            # C takes it
        self.tick(6.3)
        self.assertEqual(self.hub.log[-1]["outcome"], "success")
        self.assertEqual(self.hub.learner.summary(), before)   # asked-for: no style lesson

    def test_long_press_is_still_a_turn(self):
        self.tick(1)
        self.hub.pad(0, True, "sim")
        self.tick(2)
        self.hub.pad(2, True, "sim")            # C presses and keeps holding
        self.tick(2.5)
        self.assertEqual(self.hub.eng.floor, 0)
        self.tick(3.2)
        self.assertEqual(self.hub.eng.floor, 2)          # past SQUEEZE_S: C has the floor
        self.assertNotIn(2, self.hub.requests)

    def test_request_goes_stale(self):
        self.tick(1)
        self.hub.pad(0, True, "sim")
        self.tick(2)
        self.hub.pad(2, True, "sim")
        self.tick(2.2)
        self.hub.pad(2, False, "sim")
        self.tick(20)
        self.assertIn(2, self.hub.requests)
        self.tick(33)                            # A still talking 31 s later
        self.assertNotIn(2, self.hub.requests)

    def test_topic_reaches_claude_summary(self):
        from hearth.advisor import summarize
        self.hub.set_topic("best trip you've taken")
        self.assertEqual(self.hub.state()["topic"], "best trip you've taken")
        text = summarize(self.hub.eng, self.hub.handoff, 2, 0, self.hub.topic, asked=True)
        self.assertIn("Conversation topic: best trip you've taken.", text)
        self.assertIn("squeezed their pad to ask to join", text)
