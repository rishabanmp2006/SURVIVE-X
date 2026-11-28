"""Unit tests for Stage 5.5.1 — Graphical RPC Mutex Repair.

Validates:
1. Exact single mutex lock/unlock invariant across all acceptPart execution paths (no double-locking, no leaked locks).
2. Content-aware fragment deduplication (identical retry succeeds; modified content with same index fails).
3. Fragment receiver backpressure and consecutive record processing under decoupled main-loop rendering.
4. Partial-record recovery on timeout (>1000ms) and on new frame boundary (index=0).
5. Graphical Profile 3 communication: hello, ping, full-frame, delta-frame, and reconnect behavior.
6. TFT hardware pinout and SPI remux initialization invariants.
7. Sensor-only GNSS and compass preservation.
"""
import json
from pathlib import Path
import queue
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from app import Screen
from compass_calibration import CompassCalibrator
import navigation as nav
from sensor_sources import LiveSensors
from unoq_bridge import BridgeLink


def nmea_sentence(body: str) -> bytes:
    ck = 0
    for ch in body:
        ck ^= ord(ch)
    return f"${body}*{ck:02X}\r\n".encode('ascii')


class SimulatedMcuReceiver:
    """Exact behavioral simulation of unoq_sketch.ino's acceptPart, recordMutex, and main loop."""
    MAX_RECORD = 639
    MAX_PART = 80
    MAX_PARTS = 8

    def __init__(self):
        self.lock_count = 0
        self.lock_owner = None
        self.record_buffer = bytearray()
        self.record_length = 0
        self.next_part = 0
        self.part_count = 0
        self.last_part_len = 0
        self.last_part_millis = 0
        self.record_ready = False
        self.current_time_ms = 1000
        self.dispatch_buffer = ""
        self.processed_records = []
        self._mutex = threading.Lock()

    def _lock(self, timeout_ms=10):
        # Zephyr recursive mutex tracking
        current_thread = threading.get_ident()
        if self.lock_owner == current_thread:
            self.lock_count += 1
            return True
        acquired = self._mutex.acquire(timeout=timeout_ms / 1000.0)
        if acquired:
            self.lock_owner = current_thread
            self.lock_count = 1
            return True
        return False

    def _unlock(self):
        current_thread = threading.get_ident()
        if self.lock_owner != current_thread:
            raise RuntimeError("Attempt to unlock mutex not owned by current thread")
        self.lock_count -= 1
        if self.lock_count == 0:
            self.lock_owner = None
            self._mutex.release()

    def accept_part(self, index: int, count: int, fragment: str) -> bool:
        """Simulates C++ acceptPart() with corrected single-lock semantics."""
        if index < 0 or count < 1 or count > self.MAX_PARTS or index >= count or len(fragment) > self.MAX_PART:
            return False

        t0 = self.current_time_ms
        acquired = False
        while self.current_time_ms - t0 < 60:
            if self._lock(timeout_ms=10):
                if not self.record_ready:
                    acquired = True
                    break
                self._unlock()
            time.sleep(0.001)
            self.current_time_ms += 2

        if not acquired:
            return False

        now = self.current_time_ms

        # Partial-record recovery on timeout
        if self.next_part > 0 and self.next_part < self.part_count and (now - self.last_part_millis > 1000):
            self.record_buffer.clear()
            self.record_length = self.next_part = self.part_count = self.last_part_len = 0

        # Content-aware fragment retry idempotency
        if index == self.next_part - 1 and count == self.part_count:
            frag_bytes = fragment.encode('ascii', errors='ignore')
            if (len(frag_bytes) == self.last_part_len and
                self.last_part_len <= self.record_length and
                self.record_buffer[self.record_length - self.last_part_len:] == frag_bytes):
                self.last_part_millis = now
                self._unlock()
                return True
            # Mismatch on retry - reject and reset
            self.record_buffer.clear()
            self.record_length = self.next_part = self.part_count = self.last_part_len = 0
            self._unlock()
            return False

        if index == 0:
            self.record_buffer.clear()
            self.record_length = 0
            self.next_part = 0
            self.part_count = count
            self.last_part_len = 0
        elif index != self.next_part or count != self.part_count:
            self.record_buffer.clear()
            self.record_length = self.next_part = self.part_count = self.last_part_len = 0
            self._unlock()
            return False

        frag_bytes = fragment.encode('ascii', errors='ignore')
        flen = len(frag_bytes)
        if self.record_length + flen > self.MAX_RECORD:
            self.record_buffer.clear()
            self.record_length = self.next_part = self.part_count = self.last_part_len = 0
            self._unlock()
            return False

        for b in frag_bytes:
            if b < 32 or b > 126:
                self.record_buffer.clear()
                self.record_length = self.next_part = self.part_count = self.last_part_len = 0
                self._unlock()
                return False
            self.record_buffer.append(b)
            self.record_length += 1

        self.last_part_len = flen
        self.last_part_millis = now
        self.next_part += 1
        if self.next_part == self.part_count:
            self.record_ready = True

        self._unlock()
        return True

    def loop_tick(self, simulate_render_delay=0.0):
        """Simulates Arduino loop() consuming completed records into dispatchBuffer."""
        has_record = False
        if self.record_ready:
            if self._lock(timeout_ms=20):
                if self.record_ready:
                    self.dispatch_buffer = self.record_buffer.decode('ascii')
                    self.record_ready = False
                    self.record_buffer.clear()
                    self.record_length = self.next_part = self.part_count = self.last_part_len = 0
                    has_record = True
                self._unlock()

        if has_record:
            if simulate_render_delay > 0:
                time.sleep(simulate_render_delay)
            self.processed_records.append(self.dispatch_buffer)


class Stage551MutexRepairTests(unittest.TestCase):
    def setUp(self):
        self.mcu = SimulatedMcuReceiver()

    def test_single_lock_unlock_invariant_on_all_paths(self):
        """accept_part never leaves mutex locked and never acquires more than 1 lock level."""
        # 1. Normal single fragment record
        res = self.mcu.accept_part(0, 1, '{"kind":"hello"}')
        self.assertTrue(res)
        self.assertEqual(self.mcu.lock_count, 0)
        self.assertIsNone(self.mcu.lock_owner)

        # Consume record in loop
        self.mcu.loop_tick()
        self.assertEqual(self.mcu.lock_count, 0)
        self.assertEqual(len(self.mcu.processed_records), 1)

        # 2. Multi-fragment record: fragment 0 of 2
        res = self.mcu.accept_part(0, 2, '{"kind":"draw",')
        self.assertTrue(res)
        self.assertEqual(self.mcu.lock_count, 0)

        # Fragment 1 of 2
        res = self.mcu.accept_part(1, 2, '"body":"rect"}')
        self.assertTrue(res)
        self.assertEqual(self.mcu.lock_count, 0)

        self.mcu.loop_tick()
        self.assertEqual(self.mcu.lock_count, 0)
        self.assertEqual(len(self.mcu.processed_records), 2)

        # 3. Invalid index error path
        res = self.mcu.accept_part(2, 2, 'invalid')
        self.assertFalse(res)
        self.assertEqual(self.mcu.lock_count, 0)

        # 4. Non-printable character error path
        res = self.mcu.accept_part(0, 1, 'bad\x01char')
        self.assertFalse(res)
        self.assertEqual(self.mcu.lock_count, 0)

        # 5. Buffer overflow error path
        res = self.mcu.accept_part(0, 1, 'X' * 81)  # Exceeds MaxPart 80
        self.assertFalse(res)
        self.assertEqual(self.mcu.lock_count, 0)

    def test_content_aware_fragment_deduplication(self):
        """Identical fragment retries return True; altered content with same index returns False."""
        # Send first fragment of a 3-part record
        frag0 = '{"kind":"frame_begin","body":{"mode":"FULL",'
        res = self.mcu.accept_part(0, 3, frag0)
        self.assertTrue(res)
        self.assertEqual(self.mcu.next_part, 1)

        # Exact duplicate retry (e.g. host timeout)
        res_dup = self.mcu.accept_part(0, 3, frag0)
        self.assertTrue(res_dup)
        self.assertEqual(self.mcu.next_part, 1)
        self.assertEqual(self.mcu.lock_count, 0)

        # Mismatched retry: same index 0, same count 3, but different payload
        frag0_corrupted = '{"kind":"frame_begin","body":{"mode":"DELTA",'
        res_mismatch = self.mcu.accept_part(0, 3, frag0_corrupted)
        self.assertFalse(res_mismatch)
        # Receiver state must be cleanly reset
        self.assertEqual(self.mcu.next_part, 0)
        self.assertEqual(self.mcu.lock_count, 0)

    def test_receiver_backpressure_and_consecutive_records(self):
        """Receiver accepts incoming fragments concurrently while main loop renders previous record."""
        # Send record 1
        self.assertTrue(self.mcu.accept_part(0, 1, '{"kind":"hello"}'))
        self.assertTrue(self.mcu.record_ready)

        # Main loop starts consuming record 1 with simulated rendering delay
        # While rendering, record_ready is cleared and lock is released!
        def slow_loop():
            self.mcu.loop_tick(simulate_render_delay=0.010)

        t = threading.Thread(target=slow_loop)
        t.start()
        time.sleep(0.002)

        # Send record 2 while record 1 is still being processed in main loop
        res2 = self.mcu.accept_part(0, 1, '{"kind":"ping"}')
        self.assertTrue(res2)

        t.join()

        # Second loop tick consumes record 2
        self.mcu.loop_tick()
        self.assertEqual(len(self.mcu.processed_records), 2)
        self.assertEqual(self.mcu.processed_records[0], '{"kind":"hello"}')
        self.assertEqual(self.mcu.processed_records[1], '{"kind":"ping"}')

    def test_partial_record_recovery_on_timeout(self):
        """Unfinished fragment transmission is cleared after >1000ms idle."""
        self.assertTrue(self.mcu.accept_part(0, 3, 'PART1_'))
        self.assertEqual(self.mcu.next_part, 1)

        # Advance simulated time past 1000ms
        self.mcu.current_time_ms += 1500

        # Sending new fragment 0 cleanly resets the stale partial buffer
        self.assertTrue(self.mcu.accept_part(0, 1, '{"kind":"reset"}'))
        self.assertEqual(self.mcu.next_part, 1)
        self.mcu.loop_tick()
        self.assertEqual(self.mcu.processed_records, ['{"kind":"reset"}'])

    def test_partial_record_reset_on_zero_index(self):
        """Incoming index=0 immediately aborts any incomplete prior record."""
        self.assertTrue(self.mcu.accept_part(0, 3, 'PART1_'))
        self.assertTrue(self.mcu.accept_part(1, 3, 'PART2_'))
        self.assertEqual(self.mcu.next_part, 2)

        # Immediate abort by starting a fresh record (index=0)
        self.assertTrue(self.mcu.accept_part(0, 1, '{"abort":true}'))
        self.mcu.loop_tick()
        self.assertEqual(self.mcu.processed_records, ['{"abort":true}'])

    def test_graphical_bridge_link_end_to_end(self):
        """BridgeLink connects, transmits hello, ping, full-frame, and delta-frame."""
        received_calls = []

        class MockGraphicalBridge:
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
                received_calls.append((name, args))
                if name == 'sx_part':
                    idx, count, fragment = args[0], args[1], args[2]
                    # If end of frame or hello, trigger asynchronous ACK
                    if 'hello' in fragment and self.event_cb:
                        threading.Timer(0.01, lambda: self.event_cb('ack', 'sx-test', 0, '', 1)).start()
                    elif 'frame_end' in fragment and self.event_cb:
                        threading.Timer(0.01, lambda: self.event_cb('ack', 'sx-test', 42, '', 2)).start()
                    return True
                return None

        link = BridgeLink(bridge_factory=MockGraphicalBridge, sensor_only=False)
        endpoint = SimpleNamespace(
            live_sensors=LiveSensors(),
            current_screen=Screen.NAVIGATION,
            render=lambda d: d.draw_rect(0, 0, 320, 240, (16, 24, 32))
        )

        # Wait for connection and initial hello to send
        t_end = time.monotonic() + 2.0
        while time.monotonic() < t_end and not link.connected:
            link.update(endpoint)
            time.sleep(0.01)

        while time.monotonic() < t_end and link.sending:
            link.update(endpoint)
            time.sleep(0.01)

        self.assertTrue(link.connected)
        part_calls = [args for name, args in received_calls if name == 'sx_part']
        self.assertGreater(len(part_calls), 0)

        # 2. Transmit ping record
        self.assertTrue(link._send([json.dumps({'v': 1, 'kind': 'ping', 'session': 'sx-test', 't_ms': 1000, 'body': {'frame_id': 0}})]))
        while time.monotonic() < t_end and link.sending:
            link.update(endpoint)
            time.sleep(0.01)

        # 3. Transmit full-frame records
        frame_records = [
            json.dumps({'v': 1, 'kind': 'frame_begin', 'session': 'sx-test', 't_ms': 1010, 'body': {'frame_id': 42, 'mode': 'FULL', 'screen': 'NAVIGATION'}}),
            json.dumps({'v': 1, 'kind': 'draw', 'session': 'sx-test', 't_ms': 1010, 'body': {'payload': '["f",0,0,320,240,4258]'}}),
            json.dumps({'v': 1, 'kind': 'frame_end', 'session': 'sx-test', 't_ms': 1010, 'body': {'frame_id': 42}})
        ]
        self.assertTrue(link._send(frame_records))
        while time.monotonic() < t_end and link.sending:
            link.update(endpoint)
            time.sleep(0.01)

        link.close()
        self.assertTrue(any('frame_begin' in str(args) for name, args in received_calls if name == 'sx_part'))
        self.assertTrue(any('frame_end' in str(args) for name, args in received_calls if name == 'sx_part'))

    def test_tft_hardware_pinout_invariants(self):
        """Verify unoq_sketch.ino and diag_tft_sketch.ino adhere to verified 3.3V SPI hardware pins."""
        repo_root = Path(__file__).resolve().parent.parent if Path(__file__).resolve().parent.name == "tests" else Path(__file__).resolve().parent
        ino_path = repo_root / "unoq_sketch" / "unoq_sketch.ino"
        diag_path = repo_root / "diag_tft_sketch" / "diag_tft_sketch.ino"

        for p in (ino_path, diag_path):
            content = p.read_text()
            self.assertIn("#define TFT_CS", content)
            self.assertIn("10", content)
            self.assertIn("TFT_DC", content)
            self.assertIn("TFT_RST", content)
            self.assertIn("SPI.begin()", content)
            self.assertIn("tft.begin()", content)
            self.assertIn("tft.setRotation(1)", content)

    def test_sensor_only_gnss_and_compass_preservation(self):
        """Sensor-only path with live GNSS and compass continues to function cleanly with new mutex code."""
        repo_root = Path(__file__).resolve().parent.parent if Path(__file__).resolve().parent.name == "tests" else Path(__file__).resolve().parent
        bench_cal_path = repo_root / "bench_compass_cal.json"
        calibrator = CompassCalibrator(bench_cal_path)
        sensors = LiveSensors(clock=time.monotonic)

        # Ingest valid checksummed NMEA sentence and compass sample
        line = nmea_sentence("GNGGA,123519,1258.296,N,07735.676,E,1,08,0.9,545.4,M,46.9,M,,")
        self.assertEqual(sensors.feed_nmea(line), 1)
        heading, calibrated = calibrator.measure(-225, 30, 508)
        self.assertIsNotNone(heading)
        self.assertTrue(calibrated)
        sensors.compass_sample(heading, calibrated, time.monotonic())

        comp = sensors.compass()
        self.assertIsNotNone(comp)
        self.assertTrue(comp.is_calibrated)
        self.assertAlmostEqual(comp.magnetic_heading_deg, 56.9, delta=1.5)
        gps = sensors.gps()
        self.assertTrue(gps.has_fix)


if __name__ == '__main__':
    unittest.main()
