"""Stage 6.2.4 Independent Audit, Bug Fix Verification, Stress & Fault-Injection Tests."""
import io
import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app
from ai_worker import ChatWorker
from compass_calibration import CompassCalibrator
from joystick_calibration import JoystickCalibrator
from runtime_profiler import RuntimeProfiler
from test_stage5 import FakeWorker
from test_stage6 import MockRouter, wait_for
from unoq_bridge import BridgeLink
from wokwi.display_adapter import TFTDisplay


class Stage624AuditTests(unittest.TestCase):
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

    # --- 1. Compass Calibration Axis Preservation & 4-Screen Wizard ---
    def test_compass_recalibration_preserves_verified_axis_and_cancel_is_nondestructive(self):
        cal_path = self.root / 'compass_cal.json'
        cal = CompassCalibrator(cal_path)
        cal.offset_x, cal.offset_y = 10.0, -10.0
        cal.reverse_y = True
        cal.swap_xy = True
        cal.mounting_offset_deg = -45.0
        cal.alignment_verified = True
        cal.is_calibrated = True
        cal.provenance = 'operator magnetic + mounting alignment'
        cal.save(cal_path)

        # Incomplete calibration + cancel must not destroy existing working calibration
        cal.begin_calibration()
        cal.add_sample(20.0, 20.0, 0.0)
        ok_bad, _ = cal.complete_calibration()
        self.assertFalse(ok_bad)
        self.assertTrue(cal.is_calibrated)
        cal.cancel_calibration()
        self.assertTrue(cal.is_calibrated)
        self.assertAlmostEqual(cal.mounting_offset_deg, -45.0)

        # Complete ordinary recalibration preserves reverse_y, swap_xy, mounting_offset_deg
        cal.begin_calibration()
        for ang in range(0, 720, 15):
            r = math.radians(ang)
            cal.add_sample(round(100 + 300 * math.cos(r)), round(-50 + 300 * math.sin(r)), 0)
        ok, msg = cal.complete_calibration()
        self.assertTrue(ok, msg)
        self.assertTrue(cal.reverse_y)
        self.assertTrue(cal.swap_xy)
        self.assertAlmostEqual(cal.mounting_offset_deg, -45.0)

        # Skip alignment marks alignment_verified = False while preserving offset
        ok_skip, _ = cal.skip_alignment()
        self.assertTrue(ok_skip)
        self.assertFalse(cal.alignment_verified)
        self.assertAlmostEqual(cal.mounting_offset_deg, -45.0)

    def test_guided_4screen_compass_wizard_and_cardinal_directions(self):
        cal_path = self.root / 'compass_cal.json'
        cal = CompassCalibrator(cal_path)
        self.ui.compass_calibrator = cal

        self.tap('compass')
        self.tap('compass_cal')
        self.assertEqual(self.h.cal_step, 0)

        # Screen 1 -> Screen 2
        self.tap('cal_start')
        self.assertEqual(self.h.cal_step, 1)
        for ang in range(0, 720, 15):
            r = math.radians(ang)
            cal.add_sample(round(500 * math.cos(r)), round(500 * math.sin(r)), 0)
        self.ui.render(self.d)
        self.tap('cal_complete')
        self.assertEqual(self.h.cal_step, 2)

        # Screen 3: Skip alignment -> Screen 4 -> Save
        self.tap('cal_skip_align')
        self.assertEqual(self.h.cal_step, 3)
        self.tap('cal_save')
        self.assertEqual(self.h.page, 3)

        # Verify all 4 cardinal directions after North alignment
        cal.reverse_y = True
        cal.swap_xy = False
        cal.mounting_offset_deg = 0.0
        ok, _ = cal.align_mounting_offset([90.0, 90.0, 90.0, 90.0], 0.0)
        self.assertTrue(ok)
        self.assertAlmostEqual(cal.mounting_offset_deg, -90.0, places=1)
        # With reverse_y=True and offset=-90:
        # (0, -500) -> yc=+500 -> atan2(500, 0)=90 -> 90-90=0 (N)
        # (500, 0) -> atan2(0, 500)=0 -> 0-90=270 (W)
        # (-500, 0) -> atan2(0, -500)=180 -> 180-90=90 (E)
        # (0, 500) -> yc=-500 -> atan2(-500, 0)=-90 -> -90-90=180 (S)
        for vec, expected in [((0, -500, 0), 0.0), ((-500, 0, 0), 90.0), ((0, 500, 0), 180.0), ((500, 0, 0), 270.0)]:
            h, is_cal = cal.measure(*vec)
            self.assertTrue(is_cal)
            self.assertAlmostEqual(h, expected, delta=1.0)

    # --- 2. Standalone Compass Without GPS Fix & UX Defect Fixes ---
    def test_standalone_compass_works_without_gps_fix_or_declination(self):
        self.ui.sim_has_fix = False
        self.ui.declination_deg = None
        self.ui.sim_mag_heading = 123.0
        state = self.ui.navigation_state()
        h, is_true, is_cal = self.h.display_compass_heading(state)
        self.assertIsNotNone(h)
        self.assertFalse(is_true)
        self.assertTrue(is_cal)
        self.assertAlmostEqual(h, 123.0, places=1)

    def test_home_back_does_not_exit_and_spatial_nav_works(self):
        self.ui.handle_action(app.Action.BACK)
        self.assertTrue(self.ui.running)
        self.h.focus = 0
        self.ui.handle_action(app.Action.DOWN)
        self.assertGreater(self.h.focus, 0)
        self.ui.handle_action(app.Action.UP)
        self.assertEqual(self.h.focus, 0)

    def test_rename_target_cleared_on_cancel_and_stop_nav_save_error(self):
        self.ui.waypoint_mgr.add_waypoint('Alpha', 12.9, 77.5)
        self.ui.selected_waypoint = self.ui.waypoint_mgr.waypoints['Alpha']
        self.h.activate('wp_name')
        self.assertEqual(self.h.renaming_waypoint, 'Alpha')
        self.h.back()
        self.assertIsNone(self.h.renaming_waypoint)

        # stop_nav reports save failure instead of pretending success
        with patch.object(self.ui.waypoint_mgr, 'save', side_effect=OSError('read-only')):
            self.h.activate('stop_nav')
        self.assertIn('failed', self.ui.notification_msg.lower())

    def test_joystick_edits_persist_and_bridge_reports_joy_config_failure(self):
        jcal = JoystickCalibrator(self.root / 'joy.json')
        self.ui.joy_calibrator = jcal
        self.h.activate('joy_inv_x')
        self.assertTrue((self.root / 'joy.json').is_file())
        self.assertTrue(getattr(self.ui, '_joy_dirty', False))
        jcal2 = JoystickCalibrator(self.root / 'joy.json')
        self.assertTrue(jcal2.profile.invert_x)

        # BridgeLink does not report joy_config_ok=True when sx_joy_config raises
        router = MockRouter()
        orig_call = router.call
        def failing_call(name, *args, **kwargs):
            if name == 'sx_joy_config':
                raise RuntimeError('RPC timeout')
            return orig_call(name, *args, **kwargs)
        router.call = failing_call
        link = BridgeLink(lambda: router)
        self.addCleanup(link.close)
        wait_for(link, self.ui, lambda: link.connected and not link.sending)
        link.work.put_nowait(('joy_config', jcal.mcu_config()))
        link.sending = True
        wait_for(link, self.ui, lambda: not link.sending)
        self.assertFalse(link.joy_config_ok)

    def test_stationary_del_long_press_repeat(self):
        self.h.edit('ai_input')
        self.ui.ai_input = 'abcdef'
        self.ui.render(self.d)
        x, y, w, h, _ = next(t for t in self.h.targets if t[-1] == 'del')
        t0 = 200.0
        with patch('time.monotonic', return_value=t0):
            self.h.contact('down', x + w // 2, y + h // 2, t0)
        with patch('time.monotonic', return_value=t0 + 0.5):
            self.assertTrue(self.h.poll_runtime())
        self.assertEqual(self.ui.ai_input, 'abcde')

    # --- 3. AI Worker Streaming & Missing Finish Reason ---
    def test_ai_stream_missing_finish_reason_and_water_preview_suppression(self):
        class FakeSSE:
            def __init__(self, lines):
                self._lines = lines
                self.headers = {'Content-Type': 'text/event-stream'}
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def __iter__(self): return iter(self._lines)

        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, 'full_url') else str(req)
            if url.endswith('/apply-template'):
                return io.BytesIO(json.dumps({'prompt': 'p'}).encode())
            if url.endswith('/tokenize'):
                return io.BytesIO(json.dumps({'tokens': [1, 2, 3]}).encode())
            if url.endswith('/v1/chat/completions'):
                return FakeSSE([
                    b'data: {"choices":[{"delta":{"content":"Drink stream water"}}]}\n',
                ])
            return io.BytesIO(json.dumps({'status': 'ok'}).encode())

        with tempfile.NamedTemporaryFile() as mdl, tempfile.NamedTemporaryFile() as srv:
            Path(srv.name).chmod(0o755)
            w = ChatWorker(server=srv.name, model=mdl.name, persistent=True)
            self.addCleanup(w.close)
            w.process = SimpleNamespace(poll=lambda: None, terminate=lambda: None, wait=lambda timeout=2: 0, returncode=0)
            w.base = 'http://127.0.0.1:1'
            with patch('urllib.request.urlopen', side_effect=fake_urlopen):
                w.submit('How do I find safe drinking water?')
                w.thread.join(timeout=2)
                self.assertEqual(w.status, 'ERROR')
                self.assertIn('completion reason', w.error.lower())
                self.assertEqual(w.streaming_text, '')

    # --- 4. Stress & Fault Injection ---
    def test_stress_menu_transitions_and_malformed_inputs(self):
        cmds = ['ai', 'back', 'nav', 'back', 'compass', 'compass_cal', 'cal_advanced', 'cal_adv_back', 'back', 'places', 'back', 'log', 'back', 'sensors', 'back']
        for _ in range(4):
            for cmd in cmds:
                self.h.activate(cmd)
                self.ui.render(self.d)
                tft = TFTDisplay(handheld=True)
                self.ui.render(tft)
                self.assertTrue(len(tft.ops) > 0)

        # Malformed calibration JSON & out-of-bounds touch
        bad_cal = self.root / 'bad_cal.json'
        bad_cal.write_text('{corrupt')
        cal = CompassCalibrator(bad_cal)
        self.assertFalse(cal.is_calibrated)
        self.h.contact('down', -10, 500, self.now + 1)
        self.assertIsNone(self.h.press)

    def test_runtime_profiler_summary(self):
        prof = RuntimeProfiler()
        prof.record_touch_dispatch(12.5)
        prof.record_touch_dispatch(45.0)
        prof.record_frame(18.0, is_delta=True)
        prof.record_compass_age(80.0)
        summary = prof.summarize()
        self.assertTrue(summary['scope']['host_metrics'])
        self.assertFalse(summary['scope']['physical_tft_latency_measured'])
        self.assertEqual(summary['host']['delta_frames'], 1)
        self.assertEqual(summary['host']['touch_p95_ms'], 45.0)


if __name__ == '__main__':
    unittest.main()
