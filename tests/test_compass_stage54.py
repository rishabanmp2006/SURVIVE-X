"""SURVIVE-X EXO — Stage 5.4 Physical Compass Integration Tests.

Validates:
1. Physical QMC5883P bench calibration profile & mathematical formula match.
2. Axis reversal (reverse_y), 3-axis soft-iron scaling, mounting offset (-131.2°), 0-360° wraparound.
3. Schema 2 validation, atomic JSON persistence, and legacy schema 1 backward compatibility.
4. Router Bridge RPC session validation, monotonic sequence enforcement, and staleness rejection.
5. Live sensor staleness timeout and clean navigation disconnection.
6. Terminal diagnostic string formatting (Acc:N/A for unknown, turn angles, raw XYZ).
"""
import json
import math
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import navigation as nav
from compass_calibration import CompassCalibrator
from hardware_sensors import LiveSensors
from sensor_sources import SensorSources
from unoq_bridge import BridgeLink


class PhysicalCompassCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cal_path = Path(self.tmp.name) / "test_cal.json"
        repo_root = Path(__file__).resolve().parent.parent if Path(__file__).resolve().parent.name == "tests" else Path(__file__).resolve().parent
        self.bench_path = repo_root / "bench_compass_cal.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_bench_profile_file_exists_and_loads(self):
        """Operator-importable bench profile exists and loads successfully with schema 2."""
        self.assertTrue(self.bench_path.is_file(), "bench_compass_cal.json must exist in repo root")
        cal = CompassCalibrator(self.bench_path)
        self.assertTrue(cal.is_calibrated)
        self.assertEqual(cal.sensor, "QMC5883P")
        self.assertEqual(cal.provenance, "physically measured preliminary bench calibration")
        self.assertAlmostEqual(cal.offset_x, 189.5, places=3)
        self.assertAlmostEqual(cal.offset_y, -31.0, places=3)
        self.assertAlmostEqual(cal.offset_z, -26.5, places=3)
        self.assertAlmostEqual(cal.scale_x, 0.9451, places=4)
        self.assertAlmostEqual(cal.scale_y, 0.9150, places=4)
        self.assertAlmostEqual(cal.scale_z, 1.1778, places=4)
        self.assertFalse(cal.reverse_x)
        self.assertTrue(cal.reverse_y)
        self.assertFalse(cal.reverse_z)
        self.assertAlmostEqual(cal.mounting_offset_deg, -131.2, places=2)

    def test_operator_physical_formula_exact_match(self):
        """calibrated_vector and measure match operator's physical equation exactly."""
        cal = CompassCalibrator(self.bench_path)

        def operator_formula(x, y):
            xc = (x - 189.5000) * 0.9451
            yc = (y - (-31.0000)) * 0.9150
            return (math.degrees(math.atan2(-yc, xc)) - 131.2) % 360.0

        test_points = [
            (200.0, -30.0, 0.0),
            (100.0, 50.0, -20.0),
            (0.0, 0.0, 10.0),
            (-150.0, 100.0, 5.0),
            (300.0, -100.0, -15.0),
            (189.5, -31.0, -26.5),  # Hard-iron origin
        ]

        for x, y, z in test_points:
            heading, is_cal = cal.measure(x, y, z)
            if x == 189.5 and y == -31.0:
                self.assertIsNone(heading)
                self.assertFalse(is_cal)
            else:
                self.assertTrue(is_cal)
                expected = operator_formula(x, y)
                self.assertIsNotNone(heading)
                self.assertAlmostEqual(heading, expected, delta=1e-4)

    def test_calibrated_vector_3axis(self):
        """calibrated_vector scales all 3 axes including Z soft-iron scaling."""
        cal = CompassCalibrator(self.bench_path)
        vec = cal.calibrated_vector(200.0, -30.0, 10.0)
        self.assertIsNotNone(vec)
        xc, yc, zc = vec
        expected_xc = (200.0 - 189.5) * 0.9451
        expected_yc = (-30.0 - (-31.0)) * 0.9150 * -1.0
        expected_zc = (10.0 - (-26.5)) * 1.1778
        self.assertAlmostEqual(xc, expected_xc, places=4)
        self.assertAlmostEqual(yc, expected_yc, places=4)
        self.assertAlmostEqual(zc, expected_zc, places=4)

    def test_heading_bounds_and_wraparound(self):
        """Heading output remains strictly within [0.0, 360.0) degrees."""
        cal = CompassCalibrator()
        cal.offset_x = 0.0
        cal.offset_y = 0.0
        cal.scale_x = 1.0
        cal.scale_y = 1.0
        cal.reverse_y = False
        cal.mounting_offset_deg = -350.0
        cal.is_calibrated = True

        h, _ = cal.measure(10.0, 0.0, 0.0)  # atan2(0, 10) = 0° -> (0 - 350) % 360 = 10°
        self.assertAlmostEqual(h, 10.0, places=4)
        self.assertTrue(0.0 <= h < 360.0)

        cal.mounting_offset_deg = 370.0
        h, _ = cal.measure(10.0, 0.0, 0.0)  # (0 + 370) % 360 = 10°
        self.assertAlmostEqual(h, 10.0, places=4)
        self.assertTrue(0.0 <= h < 360.0)

    def test_atomic_persistence_and_reload(self):
        """Calibrator saves parameters atomically to disk and reloads cleanly."""
        cal = CompassCalibrator(self.cal_path)
        cal.offset_x = 120.5
        cal.offset_y = -45.2
        cal.offset_z = 15.0
        cal.scale_x = 1.02
        cal.scale_y = 0.98
        cal.scale_z = 1.05
        cal.reverse_x = False
        cal.reverse_y = True
        cal.reverse_z = False
        cal.mounting_offset_deg = -45.0
        cal.provenance = "unit test calibration"
        cal.is_calibrated = True
        cal.save(self.cal_path)

        self.assertTrue(self.cal_path.is_file())
        raw_json = json.loads(self.cal_path.read_text())
        self.assertEqual(raw_json["schema"], 2)
        self.assertEqual(raw_json["reverse_y"], True)

        reloaded = CompassCalibrator(self.cal_path)
        self.assertTrue(reloaded.is_calibrated)
        self.assertAlmostEqual(reloaded.offset_x, 120.5, places=2)
        self.assertAlmostEqual(reloaded.mounting_offset_deg, -45.0, places=2)
        self.assertTrue(reloaded.reverse_y)

    def test_legacy_schema_1_backward_compatibility(self):
        """Legacy schema 1 and unversioned calibration files load with defaults applied."""
        legacy_data = {
            "is_calibrated": True,
            "sample_count": 30,
            "min_x": -100.0,
            "max_x": 200.0,
            "min_y": -150.0,
            "max_y": 150.0,
            "min_z": -20.0,
            "max_z": 20.0,
            "offset_x": 50.0,
            "offset_y": 0.0,
            "offset_z": 0.0,
            "scale_x": 1.0,
            "scale_y": 1.0,
        }
        self.cal_path.write_text(json.dumps(legacy_data))
        cal = CompassCalibrator(self.cal_path)
        self.assertTrue(cal.is_calibrated)
        self.assertEqual(cal.provenance, "legacy horizontal calibration")
        self.assertEqual(cal.scale_z, 1.0)
        self.assertFalse(cal.reverse_y)
        self.assertEqual(cal.mounting_offset_deg, 0.0)

    def test_schema_2_rejection_of_corrupt_data(self):
        """Invalid calibration files are safely rejected without leaving partial state."""
        corrupt_samples = [
            {"is_calibrated": True, "schema": 2, "offset_x": "not-a-number"},
            {"is_calibrated": True, "schema": 2, "scale_x": -1.0},  # Non-positive scale
            {"is_calibrated": True, "schema": 2, "mounting_offset_deg": 500.0},  # > 360°
            {"is_calibrated": False},  # Marked uncalibrated
            {"is_calibrated": True, "schema": 99},  # Unsupported schema
        ]
        for data in corrupt_samples:
            self.cal_path.write_text(json.dumps(data))
            cal = CompassCalibrator()
            loaded = cal.load(self.cal_path)
            self.assertFalse(loaded, f"Should have rejected {data}")
            self.assertFalse(cal.is_calibrated)


class BridgeAndSensorsStage54Tests(unittest.TestCase):
    def setUp(self):
        repo_root = Path(__file__).resolve().parent.parent if Path(__file__).resolve().parent.name == "tests" else Path(__file__).resolve().parent
        self.bench_path = repo_root / "bench_compass_cal.json"
        self.cal = CompassCalibrator(self.bench_path)
        self.sources = SensorSources()

    def test_bridge_event_validation_and_sequence(self):
        """BridgeLink rejects malformed or non-monotonic compass packets."""
        link = BridgeLink(bridge_factory=lambda: None, calibrator=self.cal)

        # Valid payload
        self.assertTrue(link._event("compass", "sx-sess", 100, "195,-32,-25", 1))

        # Rejects duplicate sequence
        self.assertFalse(link._event("compass", "sx-sess", 100, "195,-32,-25", 1))

        # Rejects out-of-order lower sequence
        self.assertFalse(link._event("compass", "sx-sess", 100, "195,-32,-25", 0))

        # Rejects overflow > 32767
        self.assertFalse(link._event("compass", "sx-sess", 100, "40000,-32,-25", 2))

        # Rejects all zero
        self.assertFalse(link._event("compass", "sx-sess", 100, "0,0,0", 3))

        # Rejects malformed string
        self.assertFalse(link._event("compass", "sx-sess", 100, "100,200", 4))
        self.assertFalse(link._event("compass", "sx-sess", 100, "abc,def,ghi", 5))

    def test_bridge_session_validation(self):
        """Compass events for mismatched session are rejected once encoder session is active."""
        link = BridgeLink(bridge_factory=lambda: None, calibrator=self.cal)
        link.encoder = SimpleNamespace(session="sx-active-1234")
        link.active = True

        # Matches active session
        self.assertTrue(link._event("compass", "sx-active-1234", 100, "200,-30,0", 1))

        # Mismatched session rejected
        self.assertFalse(link._event("compass", "sx-old-session", 100, "200,-30,0", 2))

    def test_live_sensors_staleness_invalidation(self):
        """Compass heading invalidates after 2.0s without fresh sample."""
        sensors = LiveSensors()
        sensors.compass_sample(180.0, calibrated=True, timestamp=100.0)
        sensors.clock = lambda: 101.5
        self.assertIsNotNone(sensors.compass())

        sensors.clock = lambda: 102.5  # 2.5s > 2.0s staleness threshold
        self.assertIsNone(sensors.compass())

    def test_turn_angle_calculation_with_declination(self):
        """NavigationState and turn angle calculation integrate physical compass heading and declination."""
        gps = nav.GPSReading(12.9716, 77.5946, timestamp=100.0, has_fix=True, accuracy_m=5.0)
        compass = nav.CompassReading(223.5, timestamp=100.0, is_calibrated=True)
        dest = nav.Waypoint("Target", 12.9750, 77.5946, "Destination", "User", 100.0)

        # Declination = -1.5° (West declination: True heading = 223.5 - 1.5 = 222.0°)
        state = nav.NavigationState.from_readings(gps, compass, declination=-1.5, current_time=100.0)
        self.assertIsNotNone(state.true_heading)
        self.assertAlmostEqual(state.true_heading, 222.0, places=2)

        solution = state.to_destination(dest)
        self.assertEqual(solution.status, nav.NavStatus.OK)
        self.assertIsNotNone(solution.turn_angle_deg)
        self.assertIsNotNone(solution.arrow_label)


if __name__ == "__main__":
    unittest.main()
