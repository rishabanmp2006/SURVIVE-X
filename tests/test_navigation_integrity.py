"""Targeted regression test suite for SURVIVE-X EXO Stage 5.1B Navigation Repair.

Covers:
- Priority A1: Native GNGGA preference, epoch deduplication (134816.000 vs 134816.00),
  GHOST MODE reacquisition protection, fix-quality-zero rejection, HDOP preservation,
  MSL vs ellipsoidal altitude calculation.
- Priority A2: Competing simultaneous connection races, socket ownership, clean teardown.
- Priority B2: Router Bridge compass event parsing, schema whitelist expansion.
- Priority B3: Hard-iron calibration, sample envelopes, quality validation, persistence.
"""
import json
import math
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

import navigation as nav
from compass_calibration import CompassCalibrator
from ghost_mode import Mode, Reconstruction
from hardware_sensors import LiveSensors
from unoq_bridge import BridgeLink
from wireless_gnss import DEFAULT_TOKEN, WirelessGNSSReceiver


def sentence(content: str) -> bytes:
    csum = 0
    for ch in content:
        csum ^= ord(ch)
    return f"${content}*{csum:02X}\r\n".encode("ascii")


class TestGNSSMeasurementIntegrity(unittest.TestCase):
    def setUp(self):
        self.wall = 1700000000.0
        self.mono = 100.0
        self.sensors = LiveSensors(clock=lambda: self.wall, monotonic=lambda: self.mono)

    def test_epoch_deduplication_subsecond_formatting(self):
        """Treat 134816.000 and 134816.00 as the exact same measurement epoch."""
        line_3dec = sentence("GNGGA,134816.000,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")
        line_2dec = sentence("GNGGA,134816.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")

        self.assertEqual(self.sensors.feed_nmea(line_3dec), 1)
        self.assertTrue(self.sensors.gps().has_fix)

        # Duplicate epoch with fewer decimals must be dropped
        self.assertEqual(self.sensors.feed_nmea(line_2dec), 0)

    def test_native_gngga_preference_and_upgrade(self):
        """Prefer native GNGGA over reconstructed GPGGA for the same measurement epoch."""
        # Reconstructed arrives first
        reconstructed = sentence("GPGGA,120000.00,1258.2954,N,07735.6736,E,1,04,2.5,900.0,M,0.0,M,,")
        self.assertEqual(self.sensors.feed_nmea(reconstructed), 1)
        gps = self.sensors.gps()
        self.assertEqual(gps.provenance, "RECONSTRUCTED_GPGGA")
        self.assertEqual(gps.satellites, 4)
        self.assertEqual(gps.hdop, 2.5)

        # Attach u-blox accuracy from PUBX,00
        pubx = sentence("PUBX,00,120000.00,1258.2954,N,07735.6736,E,900.0,G3,4.2,6.0,0.0,0.0,0.0,0.0,0.00,0.00,0.00,4,0,0")
        self.sensors.feed_nmea(pubx)
        self.assertEqual(self.sensors.gps().accuracy_m, 4.2)

        # Native GNGGA arrives for the exact same epoch
        native = sentence("GNGGA,120000.00,1258.2954,N,07735.6736,E,1,12,0.8,912.4,M,-45.2,M,,")
        self.assertEqual(self.sensors.feed_nmea(native), 1)

        upgraded = self.sensors.gps()
        self.assertEqual(upgraded.provenance, "NATIVE_GNGGA")
        self.assertEqual(upgraded.satellites, 12)
        self.assertEqual(upgraded.hdop, 0.8)
        self.assertEqual(upgraded.accuracy_m, 4.2)  # Preserved attached accuracy!
        self.assertEqual(upgraded.altitude_msl_m, 912.4)
        self.assertEqual(upgraded.geoid_sep_m, -45.2)
        self.assertAlmostEqual(upgraded.altitude_ellipsoid_m, 912.4 - 45.2, places=2)

    def test_msl_vs_ellipsoidal_altitude(self):
        """Correctly distinguish MSL altitude and ellipsoidal altitude using geoid separation."""
        line = sentence("GNGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,")
        self.sensors.feed_nmea(line)
        gps = self.sensors.gps()
        self.assertEqual(gps.altitude_msl_m, 545.4)
        self.assertEqual(gps.geoid_sep_m, 46.9)
        self.assertEqual(gps.altitude_ellipsoid_m, round(545.4 + 46.9, 3))

    def test_fix_quality_zero_rejection(self):
        """Fix quality 0 must clear fix and not refresh receiver freshness."""
        valid = sentence("GNGGA,120000.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")
        self.sensors.feed_nmea(valid)
        self.assertTrue(self.sensors.gps().has_fix)
        initial_mono = self.sensors._receiver_monotonic

        # Fix quality 0 arrives 1 second later
        self.mono += 1.0
        invalid = sentence("GNGGA,120001.00,1258.2954,N,07735.6736,E,0,00,99.9,912.4,M,0.0,M,,")
        self.assertEqual(self.sensors.feed_nmea(invalid), 0)
        self.assertFalse(self.sensors.gps().has_fix)
        # Receiver monotonic must NOT advance on invalid fix
        self.assertEqual(self.sensors._receiver_monotonic, initial_mono)

    def test_ghost_mode_duplicate_reacquisition_rejection(self):
        """Duplicate sentences from the same epoch cannot advance GHOST MODE reacquisition count."""
        engine = Reconstruction(limit=35.0)
        # Establish outage state
        engine.transition(Mode.POSITION_UNAVAILABLE)

        fix_epoch1_a = nav.GPSReading(12.97, 77.59, 900.0, 100.0, True, 2.5, 0.9, 8,
                                      nav.SensorMode.LIVE_GNSS, "134816.000", 1)
        fix_epoch1_b = nav.GPSReading(12.97, 77.59, 900.0, 100.01, True, 2.5, 0.9, 8,
                                      nav.SensorMode.LIVE_GNSS, "134816.00", 1)

        engine.tick(1.0, 100.0, fix_epoch1_a)
        self.assertIsNotNone(engine.candidate)
        self.assertEqual(engine.candidate[3], 1)

        # Feed duplicate sentence with slightly different wall timestamp but identical receiver UTC
        engine.tick(1.01, 100.01, fix_epoch1_b)
        # Count must remain 1; duplicate sentence cannot advance reacquisition!
        self.assertEqual(engine.candidate[3], 1)


class TestConnectionOwnershipAndRaces(unittest.TestCase):
    def setUp(self):
        self.sensors = LiveSensors()
        self.receiver = WirelessGNSSReceiver(self.sensors, port=0, token=DEFAULT_TOKEN)

    def tearDown(self):
        self.receiver.close()

    def test_competing_simultaneous_connections(self):
        """Two simultaneous TCP connections: only one owns active link; loser closes cleanly."""
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(5)
        port = listener.getsockname()[1]

        c1 = socket.create_connection(("127.0.0.1", port))
        s1, _ = listener.accept()
        c2 = socket.create_connection(("127.0.0.1", port))
        s2, _ = listener.accept()

        t1 = threading.Thread(target=self.receiver._handle_connection, args=(s1, ("127.0.0.1", 50001)))
        t2 = threading.Thread(target=self.receiver._handle_connection, args=(s2, ("127.0.0.1", 50002)))

        t1.start()
        t2.start()

        # Both authenticate
        c1.sendall(f"AUTH {DEFAULT_TOKEN}\n".encode())
        c2.sendall(f"AUTH {DEFAULT_TOKEN}\n".encode())

        r1 = c1.recv(64)
        r2 = c2.recv(64)
        self.assertEqual(r1, b"OK SURVIVEX_GNSS_READY\n")
        self.assertEqual(r2, b"OK SURVIVEX_GNSS_READY\n")

        time.sleep(0.1)
        self.assertTrue(self.receiver.connected)
        self.assertIn(self.receiver.active_socket, (s1, s2))

        # Close active connection
        c1.close()
        c2.close()
        t1.join(timeout=2.0)
        t2.join(timeout=2.0)
        listener.close()

        self.assertFalse(self.receiver.connected)


class TestRouterBridgeCompassAndCalibration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cal_path = Path(self.tmp.name) / "compass_cal.json"
        self.calibrator = CompassCalibrator(self.cal_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_bridge_compass_event_acceptance(self):
        """Router Bridge accepts 'compass' event kind with raw XYZ action payload."""
        link = BridgeLink(bridge_factory=lambda: None, calibrator=self.calibrator)
        # Test schema validation in _event
        valid = link._event("compass", "sx-test", 1, "-120,450,-32", 1)
        self.assertTrue(valid)

        # Invalid kind or format
        self.assertFalse(link._event("invalid_kind", "sx-test", 1, "-120,450,-32", 2))
        self.assertFalse(link._event("compass", "sx-test", 1, "NOT_NUMERIC_GARBAGE", 3))

    def test_compass_calibration_workflow_and_persistence(self):
        """Hard-iron calibration accumulates samples, validates quality, and persists parameters."""
        # Uncalibrated initially
        heading, is_cal = self.calibrator.add_sample(100.0, 50.0, 0.0)
        self.assertFalse(is_cal)

        # Simulate rotating in a circle with hard-iron offset (X_offset=50, Y_offset=-30)
        for deg in range(0, 360, 10):
            rad = math.radians(deg)
            raw_x = 50.0 + 150.0 * math.cos(rad)
            raw_y = -30.0 + 150.0 * math.sin(rad)
            self.calibrator.add_sample(raw_x, raw_y, 0.0)

        # Validate calibration
        ok, msg = self.calibrator.complete_calibration()
        self.assertTrue(ok, msg)
        self.assertTrue(self.calibrator.is_calibrated)
        self.assertAlmostEqual(self.calibrator.offset_x, 50.0, delta=2.0)
        self.assertAlmostEqual(self.calibrator.offset_y, -30.0, delta=2.0)

        # Verify calibrated heading pointing north (X=200, Y=-30 -> XC=150, YC=0 -> 0°)
        heading, is_cal = self.calibrator.add_sample(200.0, -30.0, 0.0)
        self.assertTrue(is_cal)
        self.assertAlmostEqual(heading, 0.0, delta=2.0)

        # Verify persistence
        self.assertTrue(self.cal_path.is_file())
        reloaded = CompassCalibrator(self.cal_path)
        self.assertTrue(reloaded.is_calibrated)
        self.assertAlmostEqual(reloaded.offset_x, 50.0, delta=2.0)


if __name__ == "__main__":
    unittest.main()
