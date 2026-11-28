import unittest

from sensor_sources import SensorSources
from test_stage6 import sentence


class SensorIsolationTests(unittest.TestCase):
    def setUp(self):
        self.wall = [1000.]
        self.mono = [100.]
        self.sources = SensorSources(clock=lambda: self.wall[0], monotonic=lambda: self.mono[0])
        self.line = sentence('GPGGA,120000,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,')

    def test_physical_survives_wireless_disconnect(self):
        self.sources.physical.feed_nmea(self.line)
        self.sources.wireless.feed_nmea(self.line)
        self.sources.wireless.disconnect_gnss()
        self.assertTrue(self.sources.gps().has_fix)
        self.assertEqual(self.sources.selected, "physical")

    def test_wireless_survives_physical_disconnect(self):
        self.sources.wireless.feed_nmea(self.line)
        self.sources.physical.disconnect_gnss()
        self.assertTrue(self.sources.gps().has_fix)
        self.assertEqual(self.sources.selected, "wireless")
        self.mono[0] += 4
        self.assertFalse(self.sources.gps().has_fix)

    def test_source_switch(self):
        self.sources.wireless.feed_nmea(self.line)
        self.sources.gps()
        self.assertEqual(self.sources.selected, "wireless")
        generation = self.sources.generation
        self.sources.physical.feed_nmea(self.line)
        self.sources.gps()
        self.assertEqual(self.sources.selected, "physical")
        self.assertGreater(self.sources.generation, generation)


if __name__ == '__main__':
    unittest.main()
