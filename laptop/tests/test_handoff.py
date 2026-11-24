import unittest

from hearth.app import Hub


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.hub = Hub(["A", "B", "C"], handoff=True)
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
