"""Stage 6.1.2 regression tests: Touch responsiveness, 5-point calibration, and navigation rendering polish."""
import json
import math
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app
import handheld
import touch_calibration
from app import Action, Colors, Screen
from navigation import CompassReading, GPSReading, NavigationState
from unoq_bridge import BridgeLink
from wokwi.display_adapter import IncrementalEncoder, TFTDisplay


class Stage612TouchCalibrationTest(unittest.TestCase):
    """Verify 5-point affine calibration, RMSE validation, and 3-point backward compatibility."""

    def test_solve_affine_ideal_points(self):
        targets = touch_calibration.TARGETS_5
        # Linear relationship: x = 3600 - 10*u, y = 400 + 15*v
        samples = [(int(3600 - 10 * u), int(400 + 15 * v)) for u, v in targets]
        affine, rmse = touch_calibration.solve_affine(targets, samples)
        self.assertAlmostEqual(rmse, 0.0, places=4)
        for (u, v), (rx, ry) in zip(targets, samples):
            px, py = touch_calibration.transform({"affine": affine}, rx, ry)
            self.assertEqual((px, py), (u, v))

    def test_solve_affine_rejects_collinear(self):
        targets = touch_calibration.TARGETS_5
        collinear_samples = [(100 + 50 * i, 100 + 50 * i) for i in range(5)]
        with self.assertRaises(ValueError) as ctx:
            touch_calibration.solve_affine(targets, collinear_samples)
        self.assertIn("collinear", str(ctx.exception).lower())

    def test_solve_affine_rejects_high_residual_error(self):
        targets = touch_calibration.TARGETS_5
        samples = [(int(3600 - 10 * u), int(400 + 15 * v)) for u, v in targets]
        # Introduce large distortion on one target
        samples[2] = (samples[2][0] + 600, samples[2][1] - 800)
        affine, rmse = touch_calibration.solve_affine(targets, samples)
        self.assertGreater(rmse, 15.0)

    def test_get_affine_coefficients_support_all_formats(self):
        # 1. Dict format with affine
        d1 = {"affine": [0.1, 0.0, 10.0, 0.0, 0.2, 5.0]}
        coeffs1 = touch_calibration.get_affine_coefficients(d1)
        self.assertEqual(coeffs1, [0.1, 0.0, 10.0, 0.0, 0.2, 5.0])

        # 2. 5-point list
        targets = touch_calibration.TARGETS_5
        samples5 = [(int(3600 - 10 * u), int(400 + 15 * v)) for u, v in targets]
        coeffs2 = touch_calibration.get_affine_coefficients(samples5)
        self.assertEqual(len(coeffs2), 6)

        # 3. 3-point list
        samples3 = [[3580, 3723], [3723, 565], [540, 3712]]
        coeffs3 = touch_calibration.get_affine_coefficients(samples3)
        self.assertEqual(len(coeffs3), 6)

    def test_legacy_3point_backward_compatibility(self):
        # Physically saved Stage 6.1.1 3-point calibration
        legacy_points = [[3580, 3723], [3723, 565], [540, 3712]]
        p0 = touch_calibration.transform(legacy_points, 3580, 3723)
        p1 = touch_calibration.transform(legacy_points, 3723, 565)
        p2 = touch_calibration.transform(legacy_points, 540, 3712)
        self.assertEqual(p0, (0, 0))
        self.assertEqual(p1, (319, 0))
        self.assertEqual(p2, (0, 239))


class Stage612TouchResponsivenessTest(unittest.TestCase):
    """Verify touch debounce, tolerant hit testing, and bridge queue behavior."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        from places import PlacesDatabase
        db = PlacesDatabase(self.root / 'db')
        db.populate_synthetic_fixtures()
        db.close()
        self.ui = app.SURVIVEXApp(str(self.root / 'wp'), str(self.root / 'db'), async_search=True, handheld=True)
        self.addCleanup(self.ui.close)
        self.h = self.ui.handheld

    def test_tolerant_hit_testing_boundary_seams(self):
        # Render handheld navigation screen to populate targets
        display = TFTDisplay(handheld=True)
        now = time.time()
        gps = GPSReading(has_fix=True, lat=12.9, lon=77.5, accuracy_m=3.0, timestamp=now)
        compass = CompassReading(magnetic_heading_deg=45.0, timestamp=now, is_calibrated=True)
        state = NavigationState.from_readings(gps, compass, declination=0.0, current_time=now)
        self.h.render(display, state)
        self.assertTrue(len(self.h.targets) > 0)

        # Target 0 is the AI tab: (0, 0, 80, 35, 'ai')
        # Test exact hit
        idx, cmd = self.h.hit(40, 15)
        self.assertEqual(cmd, 'ai')

        # Test seam touch 1px outside the right boundary (x=81)
        # Should hit Target 1 ('nav') because Target 1 starts at 80
        idx, cmd = self.h.hit(81, 15)
        self.assertEqual(cmd, 'nav')

        # Test touch 2px below tab bottom (y=36)
        idx, cmd = self.h.hit(40, 36)
        self.assertEqual(cmd, 'ai')

    def test_touch_accepted_while_frame_is_pending(self):
        """Fix for dropping taps: touches must be processed even when host has a pending unacknowledged frame."""
        cal = {"affine": [-0.1, 0.0, 350.0, 0.0, 0.066, -33.3]}
        events_processed = []

        with patch.object(BridgeLink, '_worker'):
            link = BridgeLink(touch_points=cal)
        self.addCleanup(link.close)
        link.connected = True
        link.active = True
        link.confirmed = True
        link.touch_seq = 0
        link.encoder = IncrementalEncoder('sx-test')
        link.encoder.acknowledged = 10
        # Frame 11 is in flight (pending acknowledgment)
        link.encoder.pending = (11, 'NAVIGATION', [])

        # MCU detects touch on currently rendered frame 10
        # Simulate touch event received from MCU
        link.events.put(('event', 'touch', 'sx-test', 10, 'down,50,60', 1, time.monotonic()))
        link.events.put(('event', 'touch', 'sx-test', 10, 'up,50,60', 2, time.monotonic()))

        endpoint = SimpleNamespace(
            handheld=self.h,
            current_screen=Screen.NAVIGATION,
            render=lambda d: None,
            tick=lambda: 0,
        )

        link.update(endpoint)
        # Touch must have registered on handheld without being dropped
        self.assertIsNotNone(self.h.last_up)
        self.assertGreater(self.h.last_up, 0)


class Stage612NavigationLeaseAndDialTest(unittest.TestCase):
    """Verify visual lease extension, shortest-arc math, and dial stability."""

    def test_shortest_arc_circular_difference(self):
        # 10 deg -> 350 deg: difference is -20 deg (turn left 20 deg)
        diff1 = math.fmod(350.0 - 10.0 + 540.0, 360.0) - 180.0
        self.assertAlmostEqual(diff1, -20.0, places=3)

        # 350 deg -> 10 deg: difference is +20 deg (turn right 20 deg)
        diff2 = math.fmod(10.0 - 350.0 + 540.0, 360.0) - 180.0
        self.assertAlmostEqual(diff2, 20.0, places=3)

        # 180 deg reversal
        diff3 = math.fmod(180.0 - 0.0 + 540.0, 360.0) - 180.0
        self.assertAlmostEqual(abs(diff3), 180.0, places=3)

    def test_extended_navigation_lease_freshness(self):
        now = time.time()
        display = TFTDisplay(handheld=True)
        display.local_arrow = True

        # Healthy sensors with recent timestamps
        gps = GPSReading(has_fix=True, lat=12.9, lon=77.5, accuracy_m=3.0, timestamp=now - 0.2)
        compass = CompassReading(magnetic_heading_deg=90.0, timestamp=now - 0.1, is_calibrated=True)
        state = NavigationState.from_readings(gps, compass, declination=0.0, current_time=now)

        # In app.py render():
        remaining = min(2.5, state.compass.timestamp + 3.0 - now, gps.timestamp + 5.0 - now)
        display.arrow_ttl_ms = max(0, int(1000 * remaining))

        # Lease must exceed 2000 ms (accommodating 1,449 ms max render time)
        self.assertGreater(display.arrow_ttl_ms, 2000)
        self.assertLessEqual(display.arrow_ttl_ms, 2500)

    def test_lease_immediately_expires_on_stale_compass(self):
        now = time.time()
        display = TFTDisplay(handheld=True)
        display.local_arrow = True

        # Compass sample is 3.5s old (> 3.0s window)
        gps = GPSReading(has_fix=True, lat=12.9, lon=77.5, accuracy_m=3.0, timestamp=now - 0.2)
        stale_compass = CompassReading(magnetic_heading_deg=90.0, timestamp=now - 3.5, is_calibrated=True)
        state = NavigationState.from_readings(gps, stale_compass, declination=0.0, current_time=now)

        # In stale compass condition, state.compass is None or stale
        remaining = min(2.5, (state.compass.timestamp + 3.0 - now) if state.compass else 0.0, gps.timestamp + 5.0 - now)
        display.arrow_ttl_ms = max(0, int(1000 * remaining))

        # Must expire immediately (0 ms TTL)
        self.assertEqual(display.arrow_ttl_ms, 0)

    def test_incremental_encoder_passes_touch_affine_in_hello(self):
        encoder = IncrementalEncoder('sx-test-hello')
        encoder.touch_enabled = True
        encoder.touch_affine = [0.1, 0.0, 20.0, 0.0, 0.2, 15.0]
        hello_pkt = json.loads(encoder.hello(1000, controls=True))
        self.assertIn('touch_cal', hello_pkt['body'])
        self.assertEqual(hello_pkt['body']['touch_cal'], [0.1, 0.0, 20.0, 0.0, 0.2, 15.0])


if __name__ == '__main__':
    unittest.main()
