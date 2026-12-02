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
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[2])   # every invite points at C

    def test_offer_survives_a_quick_interruption(self):
        self.pair(0, 1)
        self.tick(8)
        self.assertEqual(self.hub.prompt["target"], 2)
        self.hub.pad(0, True, "sim")          # A jumps back in after 1 s
        self.tick(9)
        self.assertEqual(self.hub.prompt["target"], 2)   # still offered to C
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
        # Claude is asked after every turn about whoever is likely next; after
        # the A->B exchange that is C.
        self.assertEqual(fake.requests[-1][0], 2)
        self.assertTrue(all("transcript" not in r[1].lower() for r in fake.requests))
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


class AdvisorGapTest(unittest.TestCase):
    def test_urgent_request_skips_min_gap(self):
        from hearth.advisor import Advisor
        clock = [100.0]
        adv = Advisor(use_llm=False, clock=lambda: clock[0])
        adv.client = object()
        adv._run = lambda target, summary: setattr(adv, "busy", False)
        self.assertTrue(adv.request(2, "x"))
        clock[0] += 2                          # inside the 6 s gap
        self.assertFalse(adv.request(1, "y"))
        self.assertTrue(adv.request(1, "y", urgent=True))


class StartTest(HandoffTest):
    def test_start_without_claude_uses_local_topics(self):
        from hearth.app import TOPICS
        a = self.hub.start()
        self.assertEqual(a["src"], "local")
        self.assertIn(a["topic"], TOPICS)
        self.assertEqual(self.hub.topic, a["topic"])
        b = self.hub.start()
        self.assertNotEqual(a["topic"], b["topic"])     # recent topics are avoided


class ArrowFollowsSpeakerTest(HandoffTest):
    def test_arrow_follows_floor_and_stays(self):
        self.tick(1)
        self.hub.pad(1, True, "sim")
        self.tick(1.2)
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[1])
        self.hub.pad(1, False, "sim")
        self.tick(1.5)
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[1])   # stays, no snap back
        self.hub.pad(2, True, "sim")
        self.tick(2)
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[2])


class AutonomousFlowTest(HandoffTest):
    def test_long_turn_blinks_then_someone_else_is_invited(self):
        self.tick(1)
        self.hub.pad(1, True, "sim")            # B talks and talks
        for t in range(2, 26):
            self.tick(t)
        self.assertIsNone(self.hub.state()["nudge"])      # 24 s in: under the 25 s default
        self.tick(27.3)
        self.assertEqual(self.hub.state()["nudge"]["seat"], 1)
        self.assertEqual(self.hub.render_leds()[6], (255, 50, 10))   # B's side blinks red
        nxt = self.hub.state()["nudge"]["next"]
        self.assertIn(nxt, (0, 2))
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[1])    # heads-up: lights only
        self.hub.pad(1, False, "sim")           # B takes the hint
        self.tick(28)                           # handed over at once, no extra pause
        self.assertIsNone(self.hub.state()["nudge"])
        p = self.hub.prompt
        self.assertEqual(p["target"], nxt)
        self.assertIn("heads-up", p["why"])
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[nxt])  # now the arrow moves

    def test_unanswered_turn_is_picked_up_after_a_longer_lull(self):
        self.tick(1)
        self.hub.pad(0, True, "sim")
        self.tick(4)
        self.hub.pad(0, False, "sim")           # A says something; nobody answers
        self.tick(6)
        self.tick(7.5)
        self.assertIsNone(self.hub.prompt)      # others get a chance to answer first
        self.tick(9)
        p = self.hub.prompt
        self.assertIsNotNone(p)
        self.assertIn(p["target"], (1, 2))
        self.assertIn("nobody picked it up", p["why"])


class NudgeMathTest(unittest.TestCase):
    def test_lenient_early_strict_late_and_for_imbalance(self):
        from hearth.app import nudge_limit
        third = 1 / 3
        self.assertAlmostEqual(nudge_limit(25, 0.5, 0.9, third, 0), 25)       # minute 1, 90%: fine
        balanced5 = nudge_limit(25, 5, third, third, 0)
        heavy5 = nudge_limit(25, 5, 0.9, third, 0)
        self.assertAlmostEqual(balanced5, 18.3, places=1)
        self.assertAlmostEqual(heavy5, 7.9, places=1)                        # minute 5, 90%: cooked
        self.assertLess(nudge_limit(25, 5, third, third, 0.2), balanced5)    # share rising: sooner
        self.assertGreater(nudge_limit(25, 5, third, third, -0.1), balanced5)  # giving room: later
        self.assertEqual(nudge_limit(25, 30, 1.0, third, 0.3), 6.0)          # never below the floor


class IdleTopicTest(HandoffTest):
    def test_quiet_table_moves_to_a_new_topic(self):
        first = self.hub.start()["topic"]
        self.tick(5)
        self.assertEqual(self.hub.topic, first)
        self.tick(self.hub.topic_t + 20.5)
        self.assertNotEqual(self.hub.topic, first)
        self.assertEqual(self.hub.log[-1]["kind"], "topic")
        self.assertGreater(self.hub.flash_until, self.clock)        # the ring flashes


def _reply(now="wait", action="invite", target="C", style="glow", line="", after=1, why="test"):
    import json
    return json.dumps({"now": now, "when_free": {"action": action, "target": target, "style": style,
                                                 "line": line, "after_s": after}, "why": why})


class ConductorTest(HandoffTest):
    def use(self, call):
        from hearth.conductor import Conductor
        self.hub.conductor = Conductor(call=call, sync=True)
        self.hub.conductor_on = True
        self.seen = []

    def test_squeeze_served_at_a_real_pause_with_claudes_line(self):
        self.use(lambda system, user: _reply(line="C, go ahead", why="C squeezed; serve at a pause"))
        self.tick(1); self.hub.pad(0, True, "sim")
        self.tick(3)
        self.hub.pad(2, True, "sim"); self.tick(3.2); self.hub.pad(2, False, "sim")
        self.tick(4)
        self.hub.pad(0, False, "sim")
        self.tick(5.0)
        self.assertIsNone(self.hub.prompt)               # regrab window: A might continue
        self.tick(6.5)                                   # floor free: the squeeze is served at once
        p = self.hub.prompt
        self.assertEqual((p["target"], p["src"], p["text"]), (2, "claude", "C, go ahead"))
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[2])
        self.assertNotIn(2, self.hub.requests)

    def test_flow_is_not_interrupted(self):
        self.use(lambda system, user: _reply(after=1))
        self.tick(1); self.hub.pad(0, True, "sim")
        self.tick(3)
        self.hub.pad(0, False, "sim")
        self.tick(4.6)                                   # floor free
        self.hub.pad(1, True, "sim")                     # B answers before the 1 s wait ends
        self.tick(5.0); self.tick(6.0)
        self.assertIsNone(self.hub.prompt)
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[1])   # the arrow stays on B

    def test_claude_heads_up_then_the_arrow_moves(self):
        self.use(lambda system, user: _reply(now="nudge", target="B", why="A long; B waiting"))
        self.tick(1); self.hub.pad(0, True, "sim")
        self.tick(3)
        n = self.hub.state()["nudge"]
        self.assertTrue(n["why"].startswith("Claude:"))
        self.assertEqual(n["next"], 1)
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[0])    # heads-up: arrow stays on A
        self.tick(8.9)
        self.assertIsNone(self.hub.prompt)                             # still just the lights
        self.tick(13.1)                                                # A keeps going 10 s past it
        self.assertEqual(self.hub.prompt["target"], 1)
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[1])    # the final nail

    def test_silence_gets_a_group_prompt_not_a_spotlight(self):
        def call(system, user):
            if "nobody has held a pad" in user:
                return _reply(action="group_prompt", target=None, line="Anyone have a favorite?", after=0)
            return _reply(action="wait", target=None, after=0)
        self.use(call)
        self.tick(1); self.hub.pad(0, True, "sim")
        self.tick(3); self.hub.pad(0, False, "sim")
        for t in (4.6, 5.0, 13.1, 13.2):
            self.tick(t)
        p = self.hub.prompt
        self.assertTrue(p and p["group"])
        self.assertEqual(p["text"], "Anyone have a favorite?")
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[0])   # arrow didn't single anyone out
        self.assertEqual(len(set(self.hub.render_leds())), 1)          # whole ring, evenly

    def test_falls_back_to_rules_when_claude_fails(self):
        def boom(system, user):
            raise RuntimeError("offline")
        self.use(boom)
        self.pair(0, 1)
        self.tick(8)
        self.assertEqual(self.hub.prompt["target"], 2)                  # the rules still invite C
        self.assertEqual(self.hub.prompt["src"], "local")

    def test_timeline_has_no_words_only_events(self):
        self.use(lambda system, user: (self.seen.append(user), _reply())[1])
        self.tick(1); self.hub.pad(0, True, "sim")
        self.tick(3)
        text = self.seen[-1]
        self.assertIn("A is holding now", text)
        self.assertIn("Mic, last", text)
        self.assertNotIn("transcript", text.lower())


class EscalationTest(HandoffTest):
    def test_waiting_squeeze_gets_a_heads_up_after_5s(self):
        self.tick(1); self.hub.pad(0, True, "sim")
        self.tick(3)
        self.hub.pad(2, True, "sim"); self.tick(3.2); self.hub.pad(2, False, "sim")
        self.tick(7.0)
        self.assertIsNone(self.hub.state()["nudge"])
        self.tick(8.4)
        n = self.hub.state()["nudge"]
        self.assertEqual((n["seat"], n["next"]), (0, 2))
        self.assertIn("wants in", n["why"])
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[0])     # lights first

    def test_pair_keeping_third_out_gets_a_heads_up_then_handoff(self):
        t, seat, n = 1.0, 0, None
        while t < 90 and n is None:                     # A and B trade 6 s turns; C silent
            self.tick(t); self.hub.pad(seat, True, "sim")
            for k in range(1, 7):
                self.tick(t + k)
                n = self.hub.state()["nudge"]
                if n:
                    break
            if n is None:
                self.hub.pad(seat, False, "sim")
                t, seat = t + 6.5, 1 - seat
        self.assertIsNotNone(n)
        self.assertGreater(self.clock, 60)              # not before ~60 s early on
        self.assertEqual(n["next"], 2)
        self.assertIn("left out", n["why"])
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[seat])   # lights first
        self.hub.pad(seat, False, "sim")
        self.tick(self.clock + 0.2)
        self.assertEqual(self.hub.prompt["target"], 2)
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[2])

    def test_one_invite_light_for_both_styles(self):
        self.pair(0, 1)
        self.tick(8)
        self.hub.prompt["style"] = "point"
        a = self.hub.render_leds()
        self.hub.prompt["style"] = "glow"
        self.assertEqual(a, self.hub.render_leds())


class SqueezeFirstTest(HandoffTest):
    use = ConductorTest.use

    def test_squeeze_beats_claudes_other_choice(self):
        self.use(lambda system, user: _reply(target="A", line="A, add something?", after=0))
        self.tick(1); self.hub.pad(1, True, "sim")              # B talks
        self.tick(3)
        self.hub.pad(2, True, "sim"); self.tick(3.2); self.hub.pad(2, False, "sim")   # C squeezes
        self.tick(4); self.hub.pad(1, False, "sim")
        self.tick(5.6)                                           # floor free
        p = self.hub.prompt
        self.assertEqual(p["target"], 2)                         # C, not Claude's pick A
        self.assertEqual(self.hub.servo_deg, self.hub.bearings[2])

    def test_claude_does_not_nag_after_a_pass(self):
        self.use(lambda system, user: _reply(target="C", after=0))
        self.tick(1); self.hub.pad(0, True, "sim")
        self.tick(3); self.hub.pad(0, False, "sim")
        self.tick(4.6)                                           # invite C
        self.assertEqual(self.hub.prompt["target"], 2)
        for t in (8, 10, 12.5):                                  # C never takes it: a pass
            self.tick(t)
        self.assertEqual(self.hub.handoff.passes(2), 1)
        for t in (12.7, 13.0, 13.5, 14.0):                       # silence re-ask says "C" again,
            self.tick(t)                                         # 8 s after the first invite
        self.assertIsNone(self.hub.prompt)                       # but C just passed: no nagging


class DemoModeTest(unittest.TestCase):
    def test_demo_topic_and_quicker_left_out(self):
        from hearth.app import Hub, DEMO_TOPIC, exclude_limit
        hub = Hub(["A", "B", "C"], handoff=True, use_llm=False, persist=False, demo=True)
        hub.record = lambda *a, **k: None
        self.assertEqual(hub.start()["topic"], DEMO_TOPIC)
        self.assertEqual(hub.start()["topic"], DEMO_TOPIC)          # every retake
        self.assertEqual(exclude_limit(0.5, hub.exclude_base), 25.0)
