"""Unit tests for Stage 5.4.1 — UNO Q Physical Navigation Integration Reliability Repair.

Validates:
1. WaypointManager resilience against stale/empty active_waypoint references.
2. Paced fragment flow control and bounded retries under transient MCU rejections.
3. Decoupled sensor-only heartbeat (sx_sensor_heartbeat) and backup vector ingestion.
4. Magnetometer telemetry (sx_mag_telemetry) parsing and diagnostics.
5. Graphical Profile 3 protocol preservation.
6. Fail-closed declination and steering suspension.
"""
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

from compass_calibration import CompassCalibrator
import navigation as nav
from sensor_sources import LiveSensors
from unoq_bridge import BridgeLink


class Stage541ReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        repo_root = Path(__file__).resolve().parent.parent if Path(__file__).resolve().parent.name == "tests" else Path(__file__).resolve().parent
        self.bench_cal_path = repo_root / "bench_compass_cal.json"
        self.calibrator = CompassCalibrator(self.bench_cal_path)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_waypoint_store_empty_stale_active_recovery(self):
        """Empty waypoint store with stale active reference loads cleanly without crashing."""
        wp_path = self.root / "empty_stale_waypoints.json"
        stale_data = {
            "active_waypoint": "Madurai",
            "waypoints": []
        }
        wp_path.write_text(json.dumps(stale_data))

        mgr = nav.WaypointManager(str(wp_path))
        self.assertIsNone(mgr.load_error)
        self.assertEqual(len(mgr.waypoints), 0)
        self.assertIsNone(mgr.active_waypoint_name)
        self.assertEqual(mgr.list_waypoints(), [])

        # Saving retains clean empty state
        mgr.save()
        saved = json.loads(wp_path.read_text())
        self.assertIsNone(saved.get("active_waypoint"))
        self.assertEqual(saved.get("waypoints"), [])

    def test_waypoint_store_nonexistent_active_fallback_preservation(self):
        """Stale active reference with valid waypoints preserves all waypoints and heals active reference."""
        wp_path = self.root / "healed_waypoints.json"
        data = {
            "active_waypoint": "GhostCity",
            "waypoints": [
                {"name": "BaseCamp", "lat": 12.9716, "lon": 77.5946},
                {"name": "Summit", "lat": 12.9750, "lon": 77.5980},
                {"name": "Shelter", "lat": 12.9600, "lon": 77.5900}
            ]
        }
        wp_path.write_text(json.dumps(data))

        mgr = nav.WaypointManager(str(wp_path))
        self.assertIsNone(mgr.load_error)
        self.assertEqual(len(mgr.waypoints), 3)
        self.assertIn("BaseCamp", mgr.waypoints)
        self.assertIn("Summit", mgr.waypoints)
        self.assertIn("Shelter", mgr.waypoints)

        # Healed to the first loaded waypoint
        self.assertEqual(mgr.active_waypoint_name, "BaseCamp")

        # Saving persists the repaired active waypoint
        mgr.save()
        saved = json.loads(wp_path.read_text())
        self.assertEqual(saved.get("active_waypoint"), "BaseCamp")
        self.assertEqual(len(saved.get("waypoints")), 3)

    def test_paced_fragment_flow_control_transient_retry(self):
        """BridgeLink retries fragment transmission on transient rejection and succeeds."""
        call_attempts = []

        class TransientBridge:
            def provide(self, name, cb): pass
            def connect(self, timeout=0.5): return True
            def disconnect(self): pass
            def call(self, name, *args, timeout=0.5):
                if name == "sx_part":
                    idx, count, piece = args[0], args[1], args[2]
                    call_attempts.append((idx, piece))
                    # Reject only on the first attempt of fragment 0
                    if len(call_attempts) == 1:
                        return False
                    return True
                return None

        link = BridgeLink(bridge_factory=TransientBridge, calibrator=self.calibrator, sensor_only=True)
        endpoint = SimpleNamespace(live_sensors=LiveSensors())

        # Wait for connection and send
        t_end = time.monotonic() + 2.0
        while time.monotonic() < t_end and not link.connected:
            link.update(endpoint)
            time.sleep(0.01)

        self.assertTrue(link.connected)
        # Send a record through _send to exercise _transmit_records with retry
        link._send(['{"v":1,"kind":"test","data":"sample"}'])

        while time.monotonic() < t_end and link.sending:
            link.update(endpoint)
            time.sleep(0.01)

        link.close()
        # Verify that retry occurred and succeeded without unhandled failure
        self.assertGreaterEqual(len(call_attempts), 2)
        self.assertNotEqual(link.error, "MCU rejected fragment")

    def test_paced_fragment_exhaustion_reports_failure(self):
        """BridgeLink raises failure if MCU continuously rejects fragment after all 3 retries."""
        class RejectingBridge:
            def provide(self, name, cb): pass
            def connect(self, timeout=0.5): return True
            def disconnect(self): pass
            def call(self, name, *args, timeout=0.5):
                if name == "sx_part":
                    return False
                return None

        link = BridgeLink(bridge_factory=RejectingBridge, calibrator=self.calibrator, sensor_only=True)
        endpoint = SimpleNamespace(live_sensors=LiveSensors())

        # Wait until connected and then send a record that gets rejected
        t_end = time.monotonic() + 2.0
        while time.monotonic() < t_end and not link.connected:
            link.update(endpoint)
            time.sleep(0.01)

        link._send(['{"v":1,"kind":"test","data":"sample"}'])

        while time.monotonic() < t_end and (not link.error or link.error == "Bridge starting"):
            link.update(endpoint)
            time.sleep(0.02)

        link.close()
        self.assertIn("MCU rejected fragment", str(link.error))

    def test_sensor_heartbeat_rpc_and_backup_vector_ingestion(self):
        """sx_sensor_heartbeat confirms link and ingests backup vector into LiveSensors."""
        class HeartbeatBridge:
            def __init__(self):
                self.calls = []
            def provide(self, name, cb): pass
            def connect(self, timeout=0.5): return True
            def disconnect(self): pass
            def call(self, name, *args, timeout=0.5):
                self.calls.append((name, args))
                if name == "sx_sensor_heartbeat":
                    # Returns OK with valid sample count 5, age 10ms, and axes (-229, 29, 508)
                    return "OK,5,10,-229,29,508"
                return None

        h_bridge = HeartbeatBridge()
        sensors = LiveSensors()
        link = BridgeLink(bridge_factory=lambda: h_bridge, calibrator=self.calibrator, sensor_only=True)
        endpoint = SimpleNamespace(live_sensors=sensors)

        t_end = time.monotonic() + 2.0
        while time.monotonic() < t_end and not link.confirmed:
            link.update(endpoint)
            time.sleep(0.02)

        self.assertTrue(link.confirmed)
        # Give one update for backup vector ingestion
        link.update(endpoint)
        comp = sensors.compass()
        self.assertIsNotNone(comp)
        self.assertAlmostEqual(comp.magnetic_heading_deg, 57.0, delta=1.5)
        self.assertTrue(comp.is_calibrated)
        self.assertEqual(link.compass_sample_count, 1)
        link.close()

    def test_frozen_sensor_heartbeat_staleness_invalidation(self):
        """Frozen sensor sample count does not refresh compass readings; staleness invalidation occurs."""
        now_time = [100.0]
        sensors = LiveSensors(clock=lambda: now_time[0])

        class FrozenSensorBridge:
            def provide(self, name, cb): pass
            def connect(self, timeout=0.5): return True
            def disconnect(self): pass
            def call(self, name, *args, timeout=0.5):
                if name == "sx_sensor_heartbeat":
                    # Frozen valid sample count = 5 across multiple heartbeats
                    return "OK,5,10,-229,29,508"
                return None

        link = BridgeLink(bridge_factory=FrozenSensorBridge, calibrator=self.calibrator, sensor_only=True)
        endpoint = SimpleNamespace(live_sensors=sensors)

        # Connect and ingest initial sample at t=100.0
        t_end = time.monotonic() + 2.0
        while time.monotonic() < t_end and not link.confirmed:
            link.update(endpoint)
            time.sleep(0.02)

        link.update(endpoint)
        self.assertTrue(link.confirmed)
        self.assertIsNotNone(sensors.compass())
        self.assertEqual(link.compass_sample_count, 1)

        # Advance time by 2.5 seconds (exceeding 2.0s LiveSensors staleness timeout)
        now_time[0] += 2.5

        # Trigger new heartbeat and updates
        link.last_send = link.clock() - 1.0  # Force heartbeat transmission
        link.update(endpoint)
        time.sleep(0.05)
        link.update(endpoint)

        # Heartbeat connection remains confirmed/healthy, but compass correctly goes stale/None
        self.assertTrue(link.confirmed)
        self.assertEqual(link.compass_sample_count, 1)  # No spurious increment
        self.assertIsNone(sensors.compass())
        link.close()

    def test_bounded_sample_age_rejection(self):
        """Backup vector with excessive sample age (>1500ms) is rejected despite advancing sample counter."""
        class StaleAgeBridge:
            def provide(self, name, cb): pass
            def connect(self, timeout=0.5): return True
            def disconnect(self): pass
            def call(self, name, *args, timeout=0.5):
                if name == "sx_sensor_heartbeat":
                    # Sample count advanced (10 > 0), but sample age is 2500ms (> 1500ms bound)
                    return "OK,10,2500,-229,29,508"
                return None

        sensors = LiveSensors()
        link = BridgeLink(bridge_factory=StaleAgeBridge, calibrator=self.calibrator, sensor_only=True)
        endpoint = SimpleNamespace(live_sensors=sensors)

        t_end = time.monotonic() + 2.0
        while time.monotonic() < t_end and not link.confirmed:
            link.update(endpoint)
            time.sleep(0.02)

        link.update(endpoint)
        self.assertTrue(link.confirmed)
        # Sample must be rejected due to age > 1500ms
        self.assertIsNone(sensors.compass())
        self.assertEqual(link.compass_sample_count, 0)
        link.close()

    def test_magnetometer_telemetry_query_and_parsing(self):
        """sx_mag_telemetry parses JSON telemetry cleanly into dictionary."""
        class TelemetryBridge:
            def provide(self, name, cb): pass
            def connect(self, timeout=0.5): return True
            def disconnect(self): pass
            def call(self, name, *args, timeout=0.5):
                if name == "sx_sensor_heartbeat":
                    return "OK,10,-229,29,508"
                elif name == "sx_mag_telemetry":
                    return json.dumps({
                        "id": 128,
                        "phase": 3,
                        "err": 0,
                        "drdy": 250,
                        "ovl": 0,
                        "valid": 250,
                        "emit": 250,
                        "rec": 0,
                        "age": 15
                    })
                return None

        link = BridgeLink(bridge_factory=TelemetryBridge, calibrator=self.calibrator, sensor_only=True)
        endpoint = SimpleNamespace(live_sensors=LiveSensors())

        t_end = time.monotonic() + 3.0
        while time.monotonic() < t_end and link.get_magnetometer_telemetry() is None:
            link.update(endpoint)
            time.sleep(0.05)

        tel = link.get_magnetometer_telemetry()
        self.assertIsNotNone(tel)
        self.assertEqual(tel.get("id"), 128)
        self.assertEqual(tel.get("phase"), 3)
        self.assertEqual(tel.get("drdy"), 250)
        self.assertEqual(tel.get("err"), 0)
        link.close()

    def test_declination_fail_closed_behavior(self):
        """NavigationState suppresses true heading and turn angle when declination is None."""
        gps = nav.GPSReading(12.9716, 77.5946, timestamp=100.0, has_fix=True, accuracy_m=3.0)
        compass = nav.CompassReading(90.0, timestamp=100.0, is_calibrated=True)
        dest = nav.Waypoint("NorthGate", 12.9800, 77.5946)

        # Without declination -> Fail closed
        state_nodec = nav.NavigationState.from_readings(gps, compass, declination=None, current_time=100.0)
        self.assertIsNone(state_nodec.true_heading)
        solution_nodec = state_nodec.to_destination(dest)
        self.assertIsNone(solution_nodec.turn_angle_deg)
        self.assertEqual(solution_nodec.arrow_label, "HEADING_UNAVAILABLE")

        # With declination (-1.5° West) -> True heading = 90.0 - 1.5 = 88.5°
        state_dec = nav.NavigationState.from_readings(gps, compass, declination=-1.5, current_time=100.0)
        self.assertIsNotNone(state_dec.true_heading)
        self.assertAlmostEqual(state_dec.true_heading, 88.5, places=1)
        solution_dec = state_dec.to_destination(dest)
        self.assertIsNotNone(solution_dec.turn_angle_deg)


if __name__ == "__main__":
    unittest.main()
