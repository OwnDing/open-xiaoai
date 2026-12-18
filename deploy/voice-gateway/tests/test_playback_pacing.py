import time
import unittest
from unittest.mock import patch

from gateway.multilingual import PlaybackPacer, playback_clock


class Pacing(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0.0

    def pacer(self, speed):
        async def sleep(seconds):
            # asyncio is scheduled by the guest's adjusted monotonic clock.
            self.now += seconds / speed

        return PlaybackPacer(0.060, 4, lambda: self.now, sleep)

    async def test_slow_guest_still_delivers_a_minute_of_audio_on_time(self):
        for speed in (0.9, 1.0, 1.05):
            self.now = 0.0
            pacer = self.pacer(speed)
            for i in range(1000):
                await pacer.wait()
                if not i:
                    self.assertEqual(self.now, 0.0)
                if i >= 4:
                    reserve = (i + 1) * 0.060 - self.now
                    self.assertGreater(reserve, 0.21)
                    self.assertLess(reserve, 0.25)
            self.assertEqual(pacer.rebuffers, 0)
            self.assertLess(pacer.max_gap, 0.07)

    async def test_bounded_catch_up_and_reprime(self):
        pacer = self.pacer(0.9)
        for _ in range(10):
            await pacer.wait()
        self.now += 0.14
        await pacer.wait()
        self.assertEqual(pacer.rebuffers, 0)
        self.now += 0.65
        times = []
        for _ in range(6):
            await pacer.wait()
            times.append(self.now)
        self.assertEqual(pacer.rebuffers, 1)
        self.assertGreaterEqual(pacer.max_gap, 0.64)
        self.assertTrue(all(b - a >= 0.007 for a, b in zip(times, times[1:])))
        self.assertAlmostEqual(times[5] - times[0], 0.12, delta=0.01)

    def test_raw_clock_or_portable_fallback(self):
        with patch.object(time, "CLOCK_MONOTONIC_RAW", 4, create=True):
            with patch.object(time, "clock_gettime", return_value=82.0, create=True):
                self.assertEqual(playback_clock()(), 82.0)
            with patch.object(time, "clock_gettime", side_effect=OSError, create=True):
                self.assertIs(playback_clock(), time.monotonic)
