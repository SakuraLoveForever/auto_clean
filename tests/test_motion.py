import unittest
from unittest.mock import patch

from autoclean.motion import Motion, blend


class Clock:
    def __init__(self):
        self.now = 0.0
        self.jobs = {}
        self.serial = 0

    def after(self, delay, callback):
        self.serial += 1
        self.jobs[self.serial] = callback
        return self.serial

    def after_cancel(self, token):
        self.jobs.pop(token, None)

    def tick(self, seconds):
        self.now += seconds
        pending, self.jobs = self.jobs, {}
        for callback in pending.values():
            callback()


class MotionTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.patch = patch('autoclean.motion.monotonic', lambda: self.clock.now)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.motion = Motion(self.clock)

    def test_elapsed_time_endpoints_and_color(self):
        values = []
        self.motion.animate('tab', 200, values.append)
        self.assertEqual(values, [0])
        self.clock.tick(.1)
        self.assertAlmostEqual(values[-1], .875)
        self.clock.tick(.2)
        self.assertEqual(values[-1], 1)
        self.assertEqual(self.clock.jobs, {})
        self.assertEqual(blend('#000000', '#ffffff', 0), '#000000')
        self.assertEqual(blend('#000000', '#ffffff', 1), '#ffffff')

    def test_replacement_cancel_and_finish(self):
        old, new = [], []
        self.motion.animate('tab', 200, old.append)
        self.motion.animate('tab', 200, new.append)
        self.clock.tick(.3)
        self.assertEqual(old, [0])
        self.assertEqual(new[-1], 1)
        self.motion.animate('tab', 200, new.append)
        self.motion.cancel('tab')
        self.assertEqual(self.clock.jobs, {})
        self.motion.animate('tab', 200, new.append)
        self.motion.finish()
        self.assertEqual(new[-1], 1)
        self.assertEqual(self.clock.jobs, {})

    def test_disabled_hidden_and_destroyed_leave_no_jobs(self):
        values = []
        self.motion.animate('height', 200, values.append)
        self.motion.set_enabled(False)
        self.assertEqual(values[-1], 1)
        self.motion.animate('height', 200, values.append)
        self.assertEqual(self.clock.jobs, {})
        self.motion.set_enabled(True)
        self.motion.animate('height', 200, values.append)
        self.motion.set_visible(False)
        self.assertEqual(values[-1], 1)
        self.assertEqual(self.clock.jobs, {})
        self.motion.set_visible(True)
        self.motion.animate('height', 200, values.append)
        self.motion.close()
        self.assertEqual(self.clock.jobs, {})
