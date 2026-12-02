"""Stage 6.2.3 Regression & Acceptance Tests for Performance, Reliability, and UX."""
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app
from ai_worker import ChatWorker
from chat import DEFAULT_SYSTEM_PROMPT
from compass_calibration import CompassCalibrator, circular_mean_deg, compute_mounting_offset
from hardware_sensors import LiveSensors
from joystick_calibration import JoystickCalibrator, diagnose_joystick_telemetry
from test_stage5 import FakeWorker
from test_stage6 import MockRouter, wait_for
from unoq_bridge import BridgeLink
from wokwi.display_adapter import IncrementalEncoder, TFTDisplay, region_delta


class Stage623OptimizationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db = app.plc.PlacesDatabase(self.root / 'db')
        db.populate_synthetic_fixtures()
        db.close()
        self.ui = app.SURVIVEXApp(str(self.root / 'wp'), str(self.root / 'db'), async_search=True, handheld=True)
        self.addCleanup(self.ui.close)
        self.h = self.ui.handheld
        self.d = app.HeadlessDisplayAdapter()
        self.now = 100.0
        self.ui.render(self.d)

    def tap(self, cmd):
        x, y, w, h, _ = next(t for t in self.h.targets if t[-1] == cmd)
        cx, cy = x + w // 2, y + h // 2
        self.now += 1.0
        self.h.contact('down', cx, cy, self.now)
        self.h.contact('up', cx, cy, self.now + 0.05)
        self.ui.render(self.d)

    # --- 1. Touch Responsiveness & Bridge Dispatch ---
    def test_touch_accepted_for_in_flight_pending_frame_and_stale_rejected(self):
        router = MockRouter()
        link = BridgeLink(lambda: router)
        self.addCleanup(link.close)
        wait_for(link, self.ui, lambda: bool(router.frames) and link.encoder.baseline is not None)
        sid = link.encoder.session
        ack_fid = link.encoder.acknowledged

        # Simulate an in-flight frame (pending_fid = ack_fid + 1)
        in_flight_fid = ack_fid + 1
        link.encoder.pending = (in_flight_fid, 'HOME', [['r', 0, 0, 320, 240, 0, None]])
        x, y, w, h, _ = next(t for t in self.h.targets if t[-1] == 'ai')
        cx, cy = x + w // 2, y + h // 2

        # Touch arriving with in_flight_fid must NOT be dropped
        self.assertTrue(link._event('touch', sid, in_flight_fid, f'down,{cx},{cy}', 10))
        self.assertTrue(link._event('touch', sid, in_flight_fid, f'up,{cx},{cy}', 11))
        link.update(self.ui)
        self.assertEqual(self.ui.current_screen, app.Screen.ASSISTANT_INFO)

        # Duplicate sequence number must be ignored
        self.assertTrue(link._event('touch', sid, in_flight_fid, f'down,{cx},{cy}', 11))
        link.update(self.ui)
        self.assertIsNone(self.h.press)

        # Stale queued event (> 0.5s old) must be rejected
        old_clock = link.clock()
        link.events.put(('event', 'touch', sid, link.encoder.acknowledged, f'down,{cx},{cy}', 12, old_clock - 0.8))
        link.update(self.ui)
        self.assertIsNone(self.h.press)

    def test_40ms_char_bounce_and_row_aware_keyboard_navigation(self):
        self.tap('ai')
        self.tap('ask')
        with patch('time.monotonic', side_effect=[10.0, 10.01, 10.06]):
            self.h.activate(('char', 'a'))
            self.h.activate(('char', 'a'))  # 10ms later -> suppressed
            self.h.activate(('char', 'a'))  # 60ms later -> accepted
        self.assertEqual(self.ui.ai_input, 'aa')

        # Row-aware UP/DOWN across keyboard rows of different lengths
        self.h.focus = 0  # 'q' on Row 0
        self.ui.handle_action(app.Action.DOWN)
        self.assertGreater(self.h.focus, 0)
        self.ui.handle_action(app.Action.UP)

    # --- 2. AI Keyboard Auto-Dismissal & Survival Persona ---
    def test_ai_send_closes_keyboard_rejects_empty_and_prevents_duplicates(self):
        self.ui.ai = FakeWorker()
        self.tap('ai')
        self.tap('ask')
        self.assertEqual(self.h.editor, 'ai_input')

        # Empty submission keeps keyboard open
        self.ui.ai_input = '   '
        self.tap('send')
        self.assertEqual(self.h.editor, 'ai_input')
        self.assertEqual(self.ui.ai.status, 'READY')

        # Valid submission closes keyboard immediately and switches to conversation screen
        self.ui.ai_input = 'How do I stay warm without gear?'
        self.tap('send')
        self.assertIsNone(self.h.editor)
        self.assertEqual(self.ui.current_screen, app.Screen.ASSISTANT_INFO)
        self.assertEqual(self.ui.ai.status, 'GENERATING')
        self.assertEqual(self.ui.ai_input, '')

        # Duplicate submission while generating is blocked (ai_input is not consumed)
        self.ui.ai_input = 'Duplicate question'
        self.h.activate('send')
        self.assertEqual(self.ui.ai_input, 'Duplicate question')

    def test_survival_system_prompt_persistence_and_cancellation(self):
        self.assertIn('stranded', DEFAULT_SYSTEM_PROMPT.lower())
        self.assertIn('do not assume access to specialized tools', DEFAULT_SYSTEM_PROMPT.lower())

        captured_sys = []
        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, 'full_url') else str(req)
            body = json.loads(req.data.decode())
            if url.endswith('/apply-template'):
                captured_sys.append(body['messages'][0]['content'])
                return io.BytesIO(json.dumps({'prompt': 'p'}).encode())
            if url.endswith('/tokenize'):
                return io.BytesIO(json.dumps({'tokens': [1, 2, 3]}).encode())
            if url.endswith('/v1/chat/completions'):
                return io.BytesIO(json.dumps({
                    'choices': [{'finish_reason': 'stop', 'message': {'content': '1. Find shelter out of wind.'}}],
                    'usage': {'completion_tokens': 8}
                }).encode())
            return io.BytesIO(json.dumps({'status': 'ok'}).encode())

        with tempfile.NamedTemporaryFile() as mdl, tempfile.NamedTemporaryFile() as srv:
            Path(srv.name).chmod(0o755)
            w = ChatWorker(server=srv.name, model=mdl.name, persistent=True)
            self.addCleanup(w.close)
            mock_proc = SimpleNamespace(poll=lambda: None, terminate=lambda: None, wait=lambda timeout=2: 0, returncode=0)
            w.process = mock_proc
            w.base = 'http://127.0.0.1:1'
            with patch('urllib.request.urlopen', side_effect=fake_urlopen):
                self.assertTrue(w.submit('No lighter, how to stay warm?'))
                w.thread.join(timeout=2)
                self.assertEqual(w.status, 'READY', w.error)
                self.assertTrue(captured_sys, "apply-template was not called")
                self.assertTrue(any('SURVIVE-X' in s for s in captured_sys), f"Got: {captured_sys}")

                # New conversation / clear preserves survival prompt
                w.clear()
                captured_sys.clear()
                self.assertTrue(w.submit('No water, what should I do?'))
                w.thread.join(timeout=2)
                self.assertTrue(any('SURVIVE-X' in s for s in captured_sys))

    # --- 3. Joystick Calibration & Diagnostics ---
    def test_joystick_normalization_deadzone_inversion_hysteresis_and_persistence(self):
        jcal = JoystickCalibrator(self.root / 'joy.json')
        # Reject invalid collapsed range
        ok, _ = jcal.calibrate_from_samples([(2000, 2000)] * 5, [(1950, 1950), (2050, 2050)] * 4)
        self.assertFalse(ok)

        # Valid calibration with asymmetric range & inversion
        center = [(2000, 2000)] * 5
        sweep = [(400, 2000), (3600, 2000), (2000, 500), (2000, 3500)] * 2
        ok, _ = jcal.calibrate_from_samples(center, sweep, invert_x=True, invert_y=False)
        self.assertTrue(ok)

        # Deadzone produces (0.0, 0.0)
        self.assertEqual(jcal.normalize(2050, 1960), (0.0, 0.0))
        # Inverted X: raw low -> positive normalized X
        nx, ny = jcal.normalize(400, 2000)
        self.assertEqual(nx, 1.0)
        self.assertEqual(ny, 0.0)

        # Hysteresis: trigger LEFT/RIGHT, stay disarmed until back in deadzone
        d1, armed = jcal.classify_direction(400, 2000, armed=True)
        self.assertEqual(d1, 'RIGHT')  # because invert_x=True
        self.assertFalse(armed)
        d2, armed2 = jcal.classify_direction(1400, 2000, armed=False)  # outside deadzone, not re-armed
        self.assertIsNone(d2)
        self.assertFalse(armed2)
        _, armed3 = jcal.classify_direction(2000, 2000, armed=False)  # inside deadzone -> re-arms
        self.assertTrue(armed3)

        # Persistence round-trip
        jcal2 = JoystickCalibrator(self.root / 'joy.json')
        self.assertTrue(jcal2.profile.invert_x)
        self.assertEqual(jcal2.profile.center_x, 2000)

        # Diagnostic distinguishes wiring fault vs software/cal issue
        self.assertIn('FAULT', diagnose_joystick_telemetry({'x': 0, 'y': 0, 'min_x': 0, 'max_x': 0, 'min_y': 0, 'max_y': 0, 'events': 0}))
        self.assertIn('SOFTWARE/CAL', diagnose_joystick_telemetry({'x': 2000, 'y': 2000, 'min_x': 500, 'max_x': 3500, 'min_y': 500, 'max_y': 3500, 'events': 0}))

    # --- 4. Compass Calibration, Mounting Alignment & Wraparound ---
    def test_compass_circular_mean_wraparound_alignment_and_backup(self):
        # Wraparound across 359 <-> 0 degrees
        mean = circular_mean_deg([358.0, 359.0, 1.0, 2.0])
        self.assertIsNotNone(mean)
        self.assertLess(min(mean, 360.0 - mean), 0.1)

        # Unstable spread rejected
        off_bad, _ = compute_mounting_offset([0.0, 90.0, 180.0, 270.0], 0.0)
        self.assertIsNone(off_bad)

        cal_path = self.root / 'compass.json'
        cal = CompassCalibrator(cal_path)
        cal.begin_calibration()
        for ang in range(0, 720, 15):
            r = ang * 3.1415926535 / 180.0
            cal.add_sample(round(500 * app.math.cos(r)), round(500 * app.math.sin(r)), 0)
        cov, total = cal.coverage_progress()
        self.assertEqual((cov, total), (8, 8))
        ok, _ = cal.complete_calibration()
        self.assertTrue(ok)

        # Align physical forward edge (e.g. measured 45 deg when pointing North 0 deg -> offset -45)
        ok, _ = cal.align_mounting_offset([44.5, 45.0, 45.5, 45.0], reference_heading_deg=0.0)
        self.assertTrue(ok)
        self.assertAlmostEqual(cal.mounting_offset_deg, -45.0, places=1)

        # Verify heading at 45 deg raw reads ~0 deg after alignment
        h, is_cal = cal.measure(354, 354, 0)
        self.assertTrue(is_cal)
        self.assertLess(min(h, 360.0 - h), 1.5)

        # Backup restore works
        self.assertTrue(cal.backup_path().is_file())
        ok_res, _ = cal.restore_backup()
        self.assertTrue(ok_res)

    # --- 5. Rendering Correctness (No Blank Clear Between DELTA / Local Arrow) ---
    def test_incremental_delta_navigation_with_central_dial(self):
        self.ui.current_screen = app.Screen.NAVIGATION
        self.ui.waypoint_mgr.add_waypoint('Target', 13.0, 78.0)
        self.ui.sim_lat, self.ui.sim_lon = 12.9716, 77.5946
        self.ui.sim_has_fix = True
        self.ui.sim_mag_heading = 0.0

        enc = IncrementalEncoder('s623')
        enc.local_arrow = True
        f1 = enc.frame(self.ui, now=1000)
        self.assertEqual(json.loads(f1[0])['body']['mode'], 'FULL')
        enc.acknowledge(1)

        self.ui.sim_mag_heading = 90.0
        f2 = enc.frame(self.ui, now=1200)
        self.assertEqual(json.loads(f2[0])['body']['mode'], 'DELTA')
        # Verify local arrow op ['a', ...] is emitted with central dial (160, 100)
        ops = enc.pending[2]
        a_op = next(op for op in ops if op[0] == 'a')
        self.assertEqual((a_op[5], a_op[6]), (160, 100))


if __name__ == '__main__':
    unittest.main()
