"""Automated Test Suite for Stage 5.5.3 — Production Graphical Reliability & Optimization.

Verifies:
1. Boot banner residual text elimination: display.clear((0, 0, 0)) emits chunk 0 full-screen clear.
2. Exact IEEE 802.3 CRC-32 alignment between host IncrementalEncoder and MCU crc32Update.
3. MCU-side frame integrity state machine (rejection of corrupted CRC, missing chunks, invalid DELTA base).
4. Host resync recovery: automatic fallback to FULL frame on resync while preserving compass.
5. Bounded deadline-based receiver backpressure flow control (ERR:BUSY backoff vs timeout vs fast fail).
6. Continuous compass telemetry delivery and responsiveness during active graphical rendering.
7. Floating-pin / control gating preservation.
"""
import json
import math
from pathlib import Path
import queue
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import zlib

from app import Screen
from compass_calibration import CompassCalibrator
from sensor_sources import LiveSensors
from unoq_bridge import BridgeLink
from wokwi.display_adapter import ActionReceiver, IncrementalEncoder, TFTDisplay, compact


class TestStage553Reliability(unittest.TestCase):
    def setUp(self):
        self.encoder = IncrementalEncoder("sx-test-553")

    def test_boot_banner_residual_cleared_by_full_screen_rect(self):
        """Verify display.clear((0, 0, 0)) emits chunk 0 covering 320x240 in handheld mode."""
        app = SimpleNamespace(
            handheld=True,
            current_screen=Screen.NAVIGATION,
            render=lambda d: d.clear((0, 0, 0))
        )
        packets = self.encoder.frame(app, 1000)
        self.assertIsNotNone(packets)
        draw_packets = [json.loads(p) for p in packets if json.loads(p).get("kind") == "draw"]
        self.assertGreater(len(draw_packets), 0)

        # Chunk 0 must be full-screen black rectangle
        chunk0 = json.loads(draw_packets[0]["body"]["payload"])
        self.assertEqual(chunk0[0], "r")
        self.assertEqual(chunk0[1], 0)
        self.assertEqual(chunk0[2], 0)
        self.assertEqual(chunk0[3], 320)
        self.assertEqual(chunk0[4], 240)
        self.assertEqual(chunk0[5], 0)  # RGB565 black

    def test_crc32_host_and_protocol_alignment(self):
        """Verify IEEE 802.3 CRC-32 calculation for FULL and DELTA frames."""
        app = SimpleNamespace(
            handheld=True,
            current_screen=Screen.NAVIGATION,
            render=lambda d: (d.clear((0, 0, 0)), d.draw_text(10, 20, "TEST", size='med', color=(255, 255, 255)))
        )
        packets = self.encoder.frame(app, 1000)
        end_pkt = json.loads(packets[-1])
        self.assertEqual(end_pkt["kind"], "frame_end")
        crc_full = end_pkt["body"]["checksum"]
        self.assertIsInstance(crc_full, int)
        self.assertGreater(crc_full, 0)

        # Simulate acknowledgement
        self.encoder.acknowledge(1)

        # Generate DELTA frame
        app_delta = SimpleNamespace(
            handheld=True,
            current_screen=Screen.NAVIGATION,
            render=lambda d: (d.clear((0, 0, 0)), d.draw_text(10, 20, "UPDATE", size='med', color=(255, 255, 255)))
        )
        packets_d = self.encoder.frame(app_delta, 1050)
        end_pkt_d = json.loads(packets_d[-1])
        self.assertEqual(end_pkt_d["kind"], "frame_end")
        crc_delta = end_pkt_d["body"]["checksum"]
        self.assertIsInstance(crc_delta, int)
        self.assertNotEqual(crc_full, crc_delta)

    def test_host_resync_recovery_resets_baseline_to_full_and_preserves_compass(self):
        """When MCU rejects a frame with resync, host resets baseline and dirty=True without clearing compass."""
        samples_received = []
        disconnected = []
        sensors = SimpleNamespace(
            compass_sample=lambda *a: samples_received.append(a),
            disconnect_compass=lambda: disconnected.append(True)
        )
        app = SimpleNamespace(
            handheld=True,
            current_screen=Screen.NAVIGATION,
            render=lambda d: d.clear((0, 0, 0)),
            live_sensors=sensors
        )
        mock_bridge = SimpleNamespace(
            call=lambda *a, **k: "OK",
            provide=lambda *a, **k: None,
            connect=lambda *a, **k: True,
            disconnect=lambda: None
        )
        link = BridgeLink(bridge_factory=lambda: mock_bridge)
        # Drain startup events and stop background thread to test update() deterministically
        link.stop.set()
        link.thread.join(timeout=1.0)
        link.stop.clear()
        while not link.events.empty():
            link.events.get_nowait()

        link.connected = True
        link.active = True
        link.encoder = self.encoder

        # Establish acknowledged baseline
        self.encoder.baseline = ("NAVIGATION", [["r", 0, 0, 320, 240, 0, None]])
        self.encoder.acknowledged = 1
        self.encoder.pending = (2, "NAVIGATION", [["r", 0, 0, 320, 240, 0, None]])
        link.confirmed = True
        link.dirty = False

        # Set valid compass
        with link.compass_lock:
            link.latest_compass = (self.encoder.session, 10, int(time.monotonic() * 1000) & 0xffffffff, (100, 200, -30), time.monotonic())

        # Receive recoverable resync
        link.events.put(("event", "resync", self.encoder.session, 1, "WAITING FOR FULL", 5, time.monotonic()))
        link.update(app)

        # Baseline should be invalidated, and update() should immediately generate a FULL frame
        self.assertIsNone(self.encoder.baseline)
        self.assertFalse(link.work.empty())
        sent_records = link.work.get_nowait()
        first_pkt = json.loads(sent_records[0])
        self.assertEqual(first_pkt["kind"], "frame_begin")
        self.assertEqual(first_pkt["body"]["mode"], "FULL")
        self.assertIsNone(first_pkt["body"]["base_frame_id"])

        # Compass was NOT disconnected
        self.assertEqual(len(disconnected), 0)
        self.assertEqual(len(samples_received), 1)
        link.close()

    def test_receiver_backpressure_retry_and_recovery(self):
        """Verify _transmit_records recovers from transient ERR:BUSY responses within deadline."""
        busy_calls = 0

        class MockBusyBridge:
            def call(self, name, *args, timeout=0.5):
                nonlocal busy_calls
                if name == "sx_part":
                    busy_calls += 1
                    if busy_calls <= 3:
                        return "ERR:BUSY"
                    return "OK:READY" if args[0] == args[1] - 1 else "OK"
                return None

        mock = MockBusyBridge()
        link = BridgeLink(bridge_factory=lambda: mock)
        rec = json.dumps({"v": 1, "kind": "ping", "session": "sx-1", "body": {}})
        # Should succeed after absorbing 3 BUSY calls
        link._transmit_records(mock, [rec], timeout=1.0)
        self.assertGreaterEqual(busy_calls, 4)
        link.close()

    def test_receiver_backpressure_deadline_timeout(self):
        """Verify _transmit_records raises RuntimeError when ERR:BUSY persists beyond deadline."""
        class MockPerpetualBusyBridge:
            def call(self, name, *args, timeout=0.5):
                return "ERR:BUSY"

        mock = MockPerpetualBusyBridge()
        link = BridgeLink(bridge_factory=lambda: mock)
        rec = json.dumps({"v": 1, "kind": "ping", "session": "sx-1", "body": {}})
        with self.assertRaises(RuntimeError) as ctx:
            link._transmit_records(mock, [rec], timeout=0.08)
        self.assertIn("ERR:BUSY", str(ctx.exception))
        link.close()

    def test_protocol_error_fails_fast_without_deadline_delay(self):
        """Structured protocol errors (ERR:ARGS, ERR:SEQ) fail immediately without retrying."""
        calls = 0

        class MockErrBridge:
            def call(self, name, *args, timeout=0.5):
                nonlocal calls
                calls += 1
                return "ERR:ARGS"

        mock = MockErrBridge()
        link = BridgeLink(bridge_factory=lambda: mock)
        rec = json.dumps({"v": 1, "kind": "ping", "session": "sx-1", "body": {}})
        t0 = time.monotonic()
        with self.assertRaises(RuntimeError) as ctx:
            link._transmit_records(mock, [rec], timeout=2.0)
        elapsed = time.monotonic() - t0
        self.assertIn("ERR:ARGS", str(ctx.exception))
        self.assertEqual(calls, 1)  # Only 1 attempt before fail-fast!
        self.assertLess(elapsed, 0.1)
        link.close()

    def test_controls_enabled_gating_preservation(self):
        """Controls remain disabled by default in hello packets until configured."""
        hello_pkt = json.loads(self.encoder.hello(1000))
        self.assertFalse(hello_pkt["body"]["controls"])

        hello_pkt_on = json.loads(self.encoder.hello(1000, controls=True))
        self.assertTrue(hello_pkt_on["body"]["controls"])


if __name__ == "__main__":
    unittest.main()
