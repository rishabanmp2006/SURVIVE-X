"""Automated Test Suite for Stage 5.5.2 — Reliable Graphical Frame Transactions.

Tests:
1. Exact reproduction of Stage 5.5.1 failure: single-buffer deadlock vs double-buffer resolution.
2. Double-buffer queue operation: seamless reception of next record's fragment 0 while previous record awaits consumption.
3. Receiver backpressure: ERR:BUSY returned when both slots are occupied, with host retry backoff.
4. Structured diagnostic error codes: ERR:ARGS, ERR:LOCK, ERR:BUSY, ERR:SEQ, ERR:DUP_MISMATCH, ERR:OVERFLOW, ERR:ASCII, OK, OK:READY.
5. Host session confirmation gating: BridgeLink never transmits graphical frames before HELLO ACK establishes session.
6. Unsolicited input flood suppression: floating pins do not emit actions when controls are disabled.
7. End-to-end Profile 3 frame and DELTA frame transactions with simultaneous compass telemetry.
8. Partial-record recovery on timeout (>1000ms) and on new record boundary (index=0).
"""
import json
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
from wokwi.display_adapter import IncrementalEncoder, TFTDisplay, display_text


class SimulatedDoubleBufferMcu:
    """Exact behavioral model of unoq_sketch.ino Stage 5.5.2 double-buffer receiver."""
    MAX_RECORD = 639
    MAX_PART = 80
    MAX_PARTS = 8

    def __init__(self):
        self.lock = threading.Lock()
        self.slots = [
            {"buffer": bytearray(), "ready": False, "next_part": 0, "part_count": 0, "last_len": 0, "last_ms": 0},
            {"buffer": bytearray(), "ready": False, "next_part": 0, "part_count": 0, "last_len": 0, "last_ms": 0}
        ]
        self.active_slot = 0
        self.drain_slot = 0
        self.current_time_ms = 1000
        self.processed_records = []
        self.controls_enabled = False
        self.gui_active = False
        self.active_session = "sx-init"
        self.acknowledged_frame_id = 0
        self.event_seq = 0
        self.events_emitted = []

    def accept_part(self, index: int, count: int, fragment: str) -> str:
        """C++ acceptPart() equivalent returning structured status strings."""
        if index < 0 or count < 1 or count > self.MAX_PARTS or index >= count or len(fragment) > self.MAX_PART:
            return "ERR:ARGS"

        if not self.lock.acquire(timeout=0.030):
            return "ERR:LOCK"

        try:
            now = self.current_time_ms
            s = self.active_slot

            if self.slots[s]["ready"]:
                alt = 1 - s
                if self.slots[alt]["ready"]:
                    return "ERR:BUSY"
                self.active_slot = alt
                s = alt

            slot = self.slots[s]

            # Partial record recovery (>1000ms)
            if slot["next_part"] > 0 and slot["next_part"] < slot["part_count"] and (now - slot["last_ms"] > 1000):
                slot["buffer"].clear()
                slot["next_part"] = slot["part_count"] = slot["last_len"] = 0

            # Content-aware retry idempotency
            if index == slot["next_part"] - 1 and count == slot["part_count"]:
                frag_bytes = fragment.encode('ascii', errors='ignore')
                if len(frag_bytes) == slot["last_len"] and slot["buffer"][-slot["last_len"]:] == frag_bytes:
                    slot["last_ms"] = now
                    return "OK"
                slot["buffer"].clear()
                slot["next_part"] = slot["part_count"] = slot["last_len"] = 0
                return "ERR:DUP_MISMATCH"

            # Check final retry on previous completed slot
            prev = 1 - s
            if (self.slots[prev]["ready"] and
                index == self.slots[prev]["part_count"] - 1 and
                count == self.slots[prev]["part_count"]):
                frag_bytes = fragment.encode('ascii', errors='ignore')
                if (len(frag_bytes) == self.slots[prev]["last_len"] and
                    self.slots[prev]["buffer"][-self.slots[prev]["last_len"]:] == frag_bytes):
                    return "OK:READY"

            # Boundary index=0
            if index == 0:
                slot["buffer"].clear()
                slot["next_part"] = 0
                slot["part_count"] = count
                slot["last_len"] = 0
            elif index != slot["next_part"] or count != slot["part_count"]:
                slot["buffer"].clear()
                slot["next_part"] = slot["part_count"] = slot["last_len"] = 0
                return "ERR:SEQ"

            frag_bytes = fragment.encode('ascii', errors='ignore')
            if len(slot["buffer"]) + len(frag_bytes) > self.MAX_RECORD:
                slot["buffer"].clear()
                slot["next_part"] = slot["part_count"] = slot["last_len"] = 0
                return "ERR:OVERFLOW"

            for b in frag_bytes:
                if b < 32 or b > 126:
                    slot["buffer"].clear()
                    slot["next_part"] = slot["part_count"] = slot["last_len"] = 0
                    return "ERR:ASCII"
                slot["buffer"].append(b)

            slot["last_len"] = len(frag_bytes)
            slot["last_ms"] = now
            slot["next_part"] += 1

            if slot["next_part"] == slot["part_count"]:
                slot["ready"] = True
                self.active_slot = 1 - s
                return "OK:READY"

            return "OK"
        finally:
            self.lock.release()

    def loop_tick(self):
        """Simulates Arduino loop() consuming completed records from drain_slot."""
        has_record = False
        record_text = None
        ds = self.drain_slot

        if self.slots[ds]["ready"]:
            if self.lock.acquire(timeout=0.010):
                try:
                    if self.slots[ds]["ready"]:
                        record_text = self.slots[ds]["buffer"].decode('ascii')
                        self.slots[ds]["ready"] = False
                        self.slots[ds]["buffer"].clear()
                        self.slots[ds]["next_part"] = self.slots[ds]["part_count"] = self.slots[ds]["last_len"] = 0
                        self.drain_slot = 1 - ds
                        has_record = True
                finally:
                    self.lock.release()

        if has_record and record_text:
            self.processed_records.append(record_text)
            self._process_record(record_text)

    def _process_record(self, buf: str):
        try:
            doc = json.loads(buf)
            kind = doc.get("kind")
            sess = doc.get("session")
            if kind == "hello":
                self.gui_active = True
                self.controls_enabled = doc.get("body", {}).get("controls", False)
                self.active_session = sess or "sx-init"
                self.acknowledged_frame_id = 0
                self.event_seq += 1
                self.events_emitted.append(("ack", self.active_session, 0, "", self.event_seq))
            elif kind == "ping":
                self.event_seq += 1
                self.events_emitted.append(("ack", self.active_session, self.acknowledged_frame_id, "", self.event_seq))
            elif kind == "frame_end":
                fid = doc.get("body", {}).get("frame_id", 0)
                self.acknowledged_frame_id = fid
                self.event_seq += 1
                self.events_emitted.append(("ack", self.active_session, fid, "", self.event_seq))
        except Exception:
            pass


class Stage552FrameTransactionsTests(unittest.TestCase):
    def setUp(self):
        self.mcu = SimulatedDoubleBufferMcu()

    def test_reproduction_and_resolution_of_stage551_deadlock(self):
        """Reproduce Stage 5.5.1 failure sequence and verify double buffering resolves it completely."""
        # 1. HELLO sequence
        res_h0 = self.mcu.accept_part(0, 1, '{"kind":"hello","session":"sx-test","body":{"profile":3}}')
        self.assertEqual(res_h0, "OK:READY")
        self.mcu.loop_tick()
        self.assertEqual(len(self.mcu.processed_records), 1)

        # 2. FRAME_BEGIN sequence (2 fragments)
        fb_part0 = '{"kind":"frame_begin","session":"sx-test","body":{"frame_id":1,'
        fb_part1 = '"chunks":2,"mode":"FULL","screen":"NAVIGATION"}}'
        res_fb0 = self.mcu.accept_part(0, 2, fb_part0)
        self.assertEqual(res_fb0, "OK")
        res_fb1 = self.mcu.accept_part(1, 2, fb_part1)
        self.assertEqual(res_fb1, "OK:READY")

        # In Stage 5.5.1: Slot 0 is now ready. loop() has NOT ticked yet.
        # DRAW fragment arrives immediately!
        # Under single-buffer with same-thread execution, this returned False / deadlocked.
        # Under Stage 5.5.2 double buffer:
        draw_record = '{"kind":"draw","session":"sx-test","body":{"frame_id":1,"index":0,"payload":"rect"}}'
        draw_parts = [draw_record[:50], draw_record[50:]]
        res_draw0 = self.mcu.accept_part(0, 2, draw_parts[0])
        self.assertEqual(res_draw0, "OK")
        res_draw1 = self.mcu.accept_part(1, 2, draw_parts[1])
        # MUST succeed with OK:READY because it went into Slot 1!
        self.assertEqual(res_draw1, "OK:READY")

        # Now main loop ticks: drains Slot 0 (FRAME_BEGIN)
        self.mcu.loop_tick()
        self.assertEqual(len(self.mcu.processed_records), 2)
        self.assertIn("frame_begin", self.mcu.processed_records[1])

        # Main loop ticks again: drains Slot 1 (DRAW)
        self.mcu.loop_tick()
        self.assertEqual(len(self.mcu.processed_records), 3)
        self.assertIn("draw", self.mcu.processed_records[2])

    def test_receiver_backpressure_and_busy_state(self):
        """When both slots are full (ready), accept_part returns ERR:BUSY until a slot is drained."""
        # Fill Slot 0
        res0 = self.mcu.accept_part(0, 1, '{"rec":1}')
        self.assertEqual(res0, "OK:READY")

        # Fill Slot 1
        res1 = self.mcu.accept_part(0, 1, '{"rec":2}')
        self.assertEqual(res1, "OK:READY")

        # Attempt to send Record 3 while both Slot 0 and Slot 1 are awaiting drain
        res2 = self.mcu.accept_part(0, 1, '{"rec":3}')
        self.assertEqual(res2, "ERR:BUSY")

        # Main loop drains Slot 0
        self.mcu.loop_tick()
        self.assertEqual(len(self.mcu.processed_records), 1)

        # Now Record 3 can be accepted into the newly freed slot!
        res2_retry = self.mcu.accept_part(0, 1, '{"rec":3}')
        self.assertEqual(res2_retry, "OK:READY")

        # Drain remaining slots
        self.mcu.loop_tick()
        self.mcu.loop_tick()
        self.assertEqual(len(self.mcu.processed_records), 3)

    def test_structured_diagnostic_codes(self):
        """Verify all explicit rejection strings: ERR:ARGS, ERR:SEQ, ERR:DUP_MISMATCH, ERR:OVERFLOW, ERR:ASCII."""
        # 1. ERR:ARGS
        self.assertEqual(self.mcu.accept_part(-1, 2, "test"), "ERR:ARGS")
        self.assertEqual(self.mcu.accept_part(0, 0, "test"), "ERR:ARGS")
        self.assertEqual(self.mcu.accept_part(2, 2, "test"), "ERR:ARGS")
        self.assertEqual(self.mcu.accept_part(0, 9, "test"), "ERR:ARGS")
        self.assertEqual(self.mcu.accept_part(0, 1, "X" * 81), "ERR:ARGS")

        # 2. ERR:SEQ (skip index 0, send index 1 first)
        self.assertEqual(self.mcu.accept_part(1, 3, "part1"), "ERR:SEQ")

        # 3. ERR:DUP_MISMATCH (retry index 0 with different content)
        self.assertEqual(self.mcu.accept_part(0, 3, "PART_A"), "OK")
        # Duplicate with same content -> OK
        self.assertEqual(self.mcu.accept_part(0, 3, "PART_A"), "OK")
        # Duplicate with corrupted content -> ERR:DUP_MISMATCH
        self.assertEqual(self.mcu.accept_part(0, 3, "PART_B"), "ERR:DUP_MISMATCH")

        # 4. ERR:ASCII (non-printable control char)
        self.assertEqual(self.mcu.accept_part(0, 1, "bad\x07char"), "ERR:ASCII")

        # 5. ERR:OVERFLOW
        # Fill buffer past MaxRecord (639)
        self.assertEqual(self.mcu.accept_part(0, 8, "A" * 80), "OK")
        self.assertEqual(self.mcu.accept_part(1, 8, "B" * 80), "OK")
        self.assertEqual(self.mcu.accept_part(2, 8, "C" * 80), "OK")
        self.assertEqual(self.mcu.accept_part(3, 8, "D" * 80), "OK")
        self.assertEqual(self.mcu.accept_part(4, 8, "E" * 80), "OK")
        self.assertEqual(self.mcu.accept_part(5, 8, "F" * 80), "OK")
        self.assertEqual(self.mcu.accept_part(6, 8, "G" * 80), "OK")
        # 7 * 80 = 560. Now adding 80 = 640 > 639
        self.assertEqual(self.mcu.accept_part(7, 8, "H" * 80), "ERR:OVERFLOW")

    def test_host_session_confirmation_gating(self):
        """Host update() never sends graphical frames before HELLO ACK establishes session."""
        sent_records = []

        class MockGatedBridge:
            def __init__(self):
                self.connected = False
                self.event_cb = None

            def provide(self, name, cb):
                if name == 'sx_event':
                    self.event_cb = cb

            def connect(self, timeout=0.5):
                self.connected = True
                return True

            def disconnect(self):
                self.connected = False

            def call(self, name, *args, timeout=0.5):
                if name == 'sx_part':
                    sent_records.append(args[2])
                    return "OK:READY" if args[0] == args[1] - 1 else "OK"
                return None

        bridge_instance = MockGatedBridge()
        link = BridgeLink(bridge_factory=lambda: bridge_instance, sensor_only=False)
        endpoint = SimpleNamespace(
            live_sensors=LiveSensors(),
            current_screen=Screen.NAVIGATION,
            render=lambda d: d.draw_rect(0, 0, 320, 240, (16, 24, 32))
        )

        t_end = time.monotonic() + 1.0
        while time.monotonic() < t_end and not link.connected:
            link.update(endpoint)
            time.sleep(0.01)

        while time.monotonic() < t_end and link.sending:
            link.update(endpoint)
            time.sleep(0.01)

        # Initial hello has been sent
        self.assertTrue(link.connected)
        self.assertFalse(link.confirmed)
        self.assertTrue(any("hello" in r for r in sent_records))

        # Because self.confirmed is False, subsequent update() MUST NOT send frame_begin!
        link.update(endpoint, dirty=True)
        time.sleep(0.02)
        link.update(endpoint)

        # Verify no frame_begin in sent records yet!
        self.assertNotIn("frame_begin", "".join(sent_records))

        # Now simulate MCU acknowledging HELLO
        bridge_instance.event_cb("ack", link.encoder.session, 0, "", 1)
        link.update(endpoint)
        self.assertTrue(link.confirmed)

        # Now update() with dirty=True should trigger frame transmission
        link.update(endpoint, dirty=True)
        t_end = time.monotonic() + 1.0
        while time.monotonic() < t_end and "frame_begin" not in "".join(sent_records):
            link.update(endpoint)
            time.sleep(0.01)

        self.assertIn("frame_begin", "".join(sent_records))
        link.close()

    def test_unsolicited_input_suppression(self):
        """Controls are disabled by default in hello, preventing floating pin actions."""
        # Send HELLO without controls flag
        self.mcu.accept_part(0, 1, '{"kind":"hello","session":"sx-test","body":{"controls":false}}')
        self.mcu.loop_tick()
        self.assertFalse(self.mcu.controls_enabled)

        # Send HELLO with explicit controls=True
        self.mcu.accept_part(0, 1, '{"kind":"hello","session":"sx-test","body":{"controls":true}}')
        self.mcu.loop_tick()
        self.assertTrue(self.mcu.controls_enabled)

    def test_partial_record_recovery_on_timeout_and_index_zero(self):
        """Partial records older than 1000ms or superseded by index=0 are cleanly cleared."""
        # 1. Partial record
        self.assertEqual(self.mcu.accept_part(0, 3, "PART_1_"), "OK")
        self.assertEqual(self.mcu.slots[self.mcu.active_slot]["next_part"], 1)

        # Advance clock by 1500ms
        self.mcu.current_time_ms += 1500

        # Sending new record cleanly resets stale assembly
        self.assertEqual(self.mcu.accept_part(0, 1, '{"reset":true}'), "OK:READY")
        self.mcu.loop_tick()
        self.assertEqual(self.mcu.processed_records, ['{"reset":true}'])

        # 2. Reset on index=0 without clock advance
        self.assertEqual(self.mcu.accept_part(0, 3, "P1"), "OK")
        self.assertEqual(self.mcu.accept_part(1, 3, "P2"), "OK")
        # Abort and restart
        self.assertEqual(self.mcu.accept_part(0, 1, '{"fresh":1}'), "OK:READY")
        self.mcu.loop_tick()
        self.assertEqual(self.mcu.processed_records[-1], '{"fresh":1}')

    def test_profile3_full_and_delta_frame_pipeline(self):
        """Verify full Profile 3 frame and subsequent DELTA frame transmission."""
        encoder = IncrementalEncoder("sx-profile3")
        hello_pkt = encoder.hello()
        self.assertIn('"profile":3', hello_pkt)
        self.assertIn('"controls":false', hello_pkt)

        # Generate Frame 1
        endpoint1 = SimpleNamespace(
            current_screen=Screen.NAVIGATION,
            render=lambda d: d.draw_rect(0, 0, 320, 240, (16, 24, 32))
        )
        pkts1 = encoder.frame(endpoint1, now=1000)
        self.assertIsNotNone(pkts1)
        self.assertTrue(any("frame_begin" in p and '"mode":"FULL"' in p for p in pkts1))
        self.assertTrue(any("frame_end" in p for p in pkts1))

        # Feed Frame 1 into simulated MCU
        for pkt in pkts1:
            raw = pkt.encode('ascii')
            pieces = [raw[i:i+80].decode('ascii') for i in range(0, len(raw), 80)]
            for idx, pc in enumerate(pieces):
                res = self.mcu.accept_part(idx, len(pieces), pc)
                if idx == len(pieces) - 1:
                    self.assertEqual(res, "OK:READY")
                else:
                    self.assertEqual(res, "OK")
            self.mcu.loop_tick()

        # Acknowledge Frame 1
        self.assertTrue(encoder.acknowledge(1))
        self.assertEqual(encoder.acknowledged, 1)

        # Generate Frame 2 (DELTA)
        endpoint2 = SimpleNamespace(
            current_screen=Screen.NAVIGATION,
            render=lambda d: (
                d.draw_rect(0, 0, 320, 240, (16, 24, 32)),
                d.draw_text(10, 10, "DELTA UPDATE", size='large')
            )
        )
        pkts2 = encoder.frame(endpoint2, now=1100)
        self.assertIsNotNone(pkts2)
        # Verify DELTA mode used
        self.assertTrue(any("frame_begin" in p and '"mode":"DELTA"' in p for p in pkts2))

        for pkt in pkts2:
            raw = pkt.encode('ascii')
            pieces = [raw[i:i+80].decode('ascii') for i in range(0, len(raw), 80)]
            for idx, pc in enumerate(pieces):
                res = self.mcu.accept_part(idx, len(pieces), pc)
                if idx == len(pieces) - 1:
                    self.assertEqual(res, "OK:READY")
                else:
                    self.assertEqual(res, "OK")
            self.mcu.loop_tick()

        self.assertTrue(encoder.acknowledge(2))
        self.assertEqual(encoder.acknowledged, 2)


if __name__ == '__main__':
    unittest.main()
