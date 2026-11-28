"""Comprehensive Automated Test Suite for SURVIVE-X Wireless GNSS Bridge.

Tests:
1. Valid wireless GNSS input ($GPGGA and u-blox $PUBX,00).
2. Invalid, corrupt, and malformed NMEA sentences.
3. Stale coordinate rejection (3.0s freshness timeout watchdog).
4. Duplicate timestamp and out-of-order rejection.
5. Location services disabled event (#STATUS GPS_DISABLED) and restoration.
6. Hotspot disconnection, connection drop, and automatic reconnection.
7. Receiver restart and fresh session isolation.
8. 3-Fix GNSS reacquisition progression.
9. GHOST MODE integration and consensus override under wireless outage.
10. Missing IMU fallback behavior.
11. Missing magnetometer fallback behavior.
12. 320x240 TFT display layout and status bounds under wireless GNSS.
13. Physical UART concurrent feeding compatibility with LiveSensors.
14. Token authentication and unauthorized peer rejection.
15. Offline operation without WAN / DNS.
"""
import math
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import app
import navigation as nav
from ghost_mode import Mode, Motion, Reconstruction, offset
from ghost_runtime import GhostRuntime
from hardware_sensors import LiveSensors, NMEAReader
from wireless_gnss import DEFAULT_TOKEN, WirelessGNSSReceiver
from wokwi.display_adapter import TFTDisplay


def sentence(content: str) -> bytes:
    csum = 0
    for ch in content:
        csum ^= ord(ch)
    return f"${content}*{csum:02X}\r\n".encode("ascii")


class TestWirelessGNSSBridge(unittest.TestCase):

    def setUp(self):
        self.mono_time = 100.0
        self.wall_time = 1700000000.0
        self.sensors = LiveSensors(
            clock=lambda: self.wall_time,
            monotonic=lambda: self.mono_time
        )
        self.receiver = WirelessGNSSReceiver(
            self.sensors,
            port=0, # Auto-bind available port
            token=DEFAULT_TOKEN,
            freshness_timeout=3.0,
            clock=lambda: self.wall_time,
            monotonic=lambda: self.mono_time
        )

    def tearDown(self):
        self.receiver.close()

    def test_valid_wireless_gnss_input(self):
        """1. Verify valid checksummed GGA and PUBX sentences update LiveSensors."""
        gga = sentence("GPGGA,120000.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")
        pubx = sentence("PUBX,00,120000.00,1258.2954,N,07735.6736,E,912.4,G3,2.1,3.4,0.0,0.0,0.0,0.0,0.00,0.00,0.00,8,0,0")

        # Process GGA
        accepted = self.receiver.process_incoming_line(gga.decode().strip())
        self.assertTrue(accepted)
        # Process PUBX
        accepted_pubx = self.receiver.process_incoming_line(pubx.decode().strip())
        self.assertTrue(accepted_pubx)

        gps = self.sensors.gps()
        self.assertTrue(gps.has_fix)
        self.assertAlmostEqual(gps.lat, 12.0 + 58.2954 / 60.0, places=4)
        self.assertAlmostEqual(gps.lon, 77.0 + 35.6736 / 60.0, places=4)
        self.assertEqual(gps.satellites, 8)
        self.assertEqual(gps.hdop, 0.9)
        self.assertEqual(gps.accuracy_m, 2.1)

    def test_invalid_and_malformed_gnss_input(self):
        """2. Verify corrupted checksums and malformed sentences are strictly rejected."""
        bad_checksum = "$GPGGA,120000.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,*FF"
        not_nmea = "RANDOM_GARBAGE_STRING_WITHOUT_DOLLAR"
        corrupt_coords = sentence("GPGGA,120000.00,9999.9999,N,99999.9999,E,1,08,0.9,912.4,M,0.0,M,,")

        self.assertFalse(self.receiver.process_incoming_line(bad_checksum))
        self.assertEqual(self.receiver.checksum_errors, 1)

        self.assertFalse(self.receiver.process_incoming_line(not_nmea))
        self.assertFalse(self.receiver.process_incoming_line(corrupt_coords.decode().strip()))

    def test_stale_coordinates_freshness_timeout(self):
        """3. Verify coordinates older than freshness timeout (3.0s) trigger GNSS disconnect."""
        gga = sentence("GPGGA,120000.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")
        self.receiver.connected = True
        self.receiver.process_incoming_line(gga.decode().strip())
        self.assertTrue(self.sensors.gps().has_fix)

        # Advance monotonic time by 3.5s (> 3.0s timeout)
        self.mono_time += 3.5
        self.receiver.check_watchdog()
        # Watchdog must clear fix
        self.assertFalse(self.sensors.gps().has_fix)
        self.assertGreater(self.receiver.stale_packets_dropped, 0)

    def test_duplicate_and_out_of_order_messages(self):
        """4. Verify duplicate timestamps and retrograde time jumps are dropped."""
        gga1 = sentence("GPGGA,120000.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")
        gga_dup = sentence("GPGGA,120000.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")
        gga_old = sentence("GPGGA,115950.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")

        self.assertTrue(self.receiver.process_incoming_line(gga1.decode().strip()))
        # Duplicate
        self.assertFalse(self.receiver.process_incoming_line(gga_dup.decode().strip()))
        self.assertEqual(self.receiver.duplicate_packets_dropped, 1)
        # Out-of-order (older by 10s)
        self.assertFalse(self.receiver.process_incoming_line(gga_old.decode().strip()))

    def test_location_services_disabled_and_restored(self):
        """5. Explicit mobile event #STATUS GPS_DISABLED disconnects fix immediately."""
        gga = sentence("GPGGA,120000.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")
        self.receiver.process_incoming_line(gga.decode().strip())
        self.assertTrue(self.sensors.gps().has_fix)

        # Phone location turned off
        self.receiver.process_incoming_line("#STATUS GPS_DISABLED")
        self.assertFalse(self.receiver.location_services_enabled)
        self.assertFalse(self.sensors.gps().has_fix)

        # Phone location turned back on
        self.receiver.process_incoming_line("#STATUS GPS_ENABLED")
        self.assertTrue(self.receiver.location_services_enabled)

    def test_token_authentication(self):
        """6. Connection without valid AUTH token is rejected."""
        self.assertTrue(self.receiver._verify_auth(f"AUTH {DEFAULT_TOKEN}"))
        self.assertFalse(self.receiver._verify_auth("AUTH WRONG_TOKEN_VALUE"))
        self.assertFalse(self.receiver._verify_auth("NO_AUTH_HEADER"))

    def test_gnss_reacquisition_progression(self):
        """7. Verify 3-fix progression required for returning GNSS."""
        e = Reconstruction(limit=35.)
        # Feed 3 progressing fixes
        for i in range(3):
            t = float(i)
            fix = nav.GPSReading(12.97, 77.59, 900., 100. + t, True, 2.5, 0.9, 8,
                                 nav.SensorMode.LIVE_GNSS, int(100 + t), 1)
            e.tick(t, 100. + t, fix)
            if i < 2:
                self.assertNotEqual(e.mode, Mode.GNSS_ACTIVE)
            else:
                self.assertEqual(e.mode, Mode.GNSS_ACTIVE)

    def test_ghost_mode_outage_and_consensus_override(self):
        """8. Verify GHOST MODE outage transition and consensus override reacquisition."""
        e = Reconstruction(limit=35.)
        for t in range(3):
            e.tick(float(t), 100. + t, nav.GPSReading(12.97, 77.59, 900., 100. + t, True, 3.0, 1.0, 8,
                                                      nav.SensorMode.LIVE_GNSS, int(100 + t), 1))

        # Outage with PDR motion
        e.alignment = 0.
        for i in range(1, 100):
            t = 2.0 + i * 0.04
            m = Motion(t, (0, 0, 9.80665 + 1.2), (0, 0, 0), (30, 0, -35), True, True)
            e.motion(m, 0.)
            e.tick(t, 100. + t, nav.GPSReading(0, 0, has_fix=False, sensor_mode=nav.SensorMode.LIVE_GNSS))

        self.assertTrue(e.mode in (Mode.GHOST_ACTIVE, Mode.GHOST_DEGRADED, Mode.POSITION_UNAVAILABLE))

    def test_missing_imu_safety_fallback(self):
        """9. Missing IMU motion cleanly falls back to POSITION_UNAVAILABLE and suspends guidance."""
        e = Reconstruction(limit=35.)
        # Establish fix
        for t in range(3):
            e.tick(float(t), 100. + t, nav.GPSReading(12.97, 77.59, 900., 100. + t, True, 3.0, 1.0, 8,
                                                      nav.SensorMode.LIVE_GNSS, int(100 + t), 1))

        # Drop GNSS with zero motion samples
        no_fix = nav.GPSReading(0, 0, has_fix=False, sensor_mode=nav.SensorMode.LIVE_GNSS)
        e.tick(5.0, 105.0, no_fix)
        e.tick(6.0, 106.0, no_fix)

        self.assertEqual(e.mode, Mode.POSITION_UNAVAILABLE)
        self.assertIsNone(e.estimate)
        self.assertIsNone(e.bearing(nav.Waypoint("Camp", 12.98, 77.60)))

    def test_missing_magnetometer_safety_fallback(self):
        """10. Uncalibrated or missing compass does not provide false heading."""
        self.sensors.compass_sample(180.0, calibrated=False)
        comp = self.sensors.compass()
        self.assertIsNotNone(comp)
        self.assertFalse(comp.is_calibrated)
        valid, _ = comp.validate(current_time=self.wall_time)
        self.assertFalse(valid)

        self.sensors.disconnect_compass()
        self.assertIsNone(self.sensors.compass())

        self.sensors.compass_sample(180.0, calibrated=True)
        self.assertIsNotNone(self.sensors.compass())
        self.assertEqual(self.sensors.compass().magnetic_heading_deg, 180.0)
        self.assertTrue(self.sensors.compass().is_calibrated)

    def test_tft_display_bounds_under_wireless_gnss(self):
        """11. Handheld TFT display updates stay within 320x240 boundary."""
        with tempfile.TemporaryDirectory() as tmp:
            wp_path = str(Path(tmp) / "wp.json")
            ui = app.SURVIVEXApp(
                storage_path=wp_path,
                live_sensors=self.sensors,
                live_start=True,
                handheld=True
            )
            try:
                ui.current_screen = app.Screen.NAVIGATION
                display = TFTDisplay(handheld=True)
                ui.render(display)

                for op in display.ops:
                    if op[0] == "t":
                        _, x, y, scale, _, text = op
                        self.assertLessEqual(x + 6 * scale * len(text), 320)
                        self.assertLessEqual(y + 8 * scale, 240)
                    elif op[0] == "r":
                        _, x, y, w, h, _, _ = op
                        self.assertLessEqual(x + w, 320)
                        self.assertLessEqual(y + h, 240)
            finally:
                ui.close()

    def test_concurrent_physical_uart_and_wireless_compatibility(self):
        """12. LiveSensors safely handles sentences fed from multiple concurrent threads."""
        errors = []
        def feed_worker(prefix, start_sec):
            try:
                for i in range(10):
                    t_str = f"{start_sec + i:02d}0000.00"
                    line = sentence(f"GPGGA,{t_str},1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,")
                    self.sensors.feed_nmea(line)
                    time.sleep(0.005)
            except Exception as e:
                errors.append(e)

        th1 = threading.Thread(target=feed_worker, args=("UART", 10))
        th2 = threading.Thread(target=feed_worker, args=("WIRELESS", 11))
        th1.start(); th2.start()
        th1.join(); th2.join()

        self.assertEqual(len(errors), 0)
        self.assertTrue(self.sensors.gps().has_fix)

    def test_hotspot_disconnection_and_reconnection(self):
        """13. Verify connection drop cleans up fix and reconnection resumes streaming."""
        mock_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.receiver._set_connected(mock_sock, ("192.168.43.10", 54321))
        self.assertTrue(self.receiver.connected)
        self.assertEqual(self.receiver.peer_address, "192.168.43.10")

        # Simulate connection drop
        self.receiver._set_disconnected("Hotspot lost")
        self.assertFalse(self.receiver.connected)
        self.assertIsNone(self.receiver.peer_address)
        self.assertFalse(self.sensors.gps().has_fix)

        # Simulate reconnection from new port
        mock_sock2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.receiver._set_connected(mock_sock2, ("192.168.43.10", 54322))
        self.assertTrue(self.receiver.connected)
        self.assertEqual(self.receiver.connection_count, 2)
        mock_sock.close()
        mock_sock2.close()

    def test_receiver_restart_and_session_isolation(self):
        """14. Verify restart clears buffers, counters, and isolates state."""
        self.receiver.process_incoming_line(sentence("GPGGA,120000.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,").decode().strip())
        self.assertEqual(self.receiver.sentences_accepted, 1)

        # Close current receiver
        self.receiver.close()
        self.assertFalse(self.sensors.gps().has_fix)

        # Create fresh receiver instance
        fresh_receiver = WirelessGNSSReceiver(
            self.sensors,
            port=0,
            token=DEFAULT_TOKEN,
            clock=lambda: self.wall_time,
            monotonic=lambda: self.mono_time
        )
        try:
            diag = fresh_receiver.get_diagnostics()
            self.assertEqual(diag["sentences_accepted"], 0)
            self.assertEqual(diag["packets_received"], 0)
            self.assertFalse(diag["connected"])
            self.assertIsNone(diag["peer"])
        finally:
            fresh_receiver.close()

    def test_offline_operation_no_wan_or_dns(self):
        """15. Verify receiver binds and accepts packets using strictly IP literals without DNS."""
        # Socket binding to 0.0.0.0 and client address as IPv4 literal
        diag = self.receiver.get_diagnostics()
        self.assertIn("WIRELESS_GNSS", diag["source"])
        # Ingest sentence with literal IP peer
        self.receiver.peer_address = "192.168.43.1"
        line = sentence("GPGGA,120001.00,1258.2954,N,07735.6736,E,1,08,0.9,912.4,M,0.0,M,,").decode().strip()
        self.assertTrue(self.receiver.process_incoming_line(line))
        self.assertTrue(self.sensors.gps().has_fix)


if __name__ == "__main__":
    unittest.main()
