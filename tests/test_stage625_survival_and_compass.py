"""Stage 6.2.5 Regression & Dynamic Tracking Tests: Practical Survival AI & Compass Pipeline."""
import io
import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app
import navigation as nav
from ai_worker import ChatWorker, water_reference_needed
from chat import DEFAULT_SYSTEM_PROMPT
from compass_calibration import CompassCalibrator
from hardware_sensors import LiveSensors
from test_stage6 import MockRouter, wait_for
from unoq_bridge import BridgeLink
from wokwi.display_adapter import IncrementalEncoder, TFTDisplay


class Stage625Tests(unittest.TestCase):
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

    # --- Objective A: Practical Survival Intelligence ---
    def test_revised_prompt_is_practical_and_non_restrictive(self):
        low = DEFAULT_SYSTEM_PROMPT.lower()
        self.assertIn('practical and resourceful', low)
        self.assertIn('alternatives', low)
        self.assertNotIn('do not recommend', low)
        self.assertNotIn('jurisdiction', low.replace('legal/jurisdictional disclaimers', ''))

    def test_muddy_water_reply_is_not_withheld_and_retains_precautions(self):
        self.assertTrue(water_reference_needed('How can I purify muddy water?'))
        self.assertTrue(water_reference_needed('How do I find safe drinking water?'))

        captured = {}
        def fake_urlopen(req, timeout=10):
            url = req.full_url if hasattr(req, 'full_url') else str(req)
            body = json.loads(req.data.decode())
            if url.endswith('/apply-template'):
                return io.BytesIO(json.dumps({'prompt': 'p'}).encode())
            if url.endswith('/tokenize'):
                return io.BytesIO(json.dumps({'tokens': [1, 2, 3]}).encode())
            if url.endswith('/v1/chat/completions'):
                captured['params'] = {k: body.get(k) for k in ('temperature', 'top_p', 'repeat_penalty')}
                return io.BytesIO(json.dumps({
                    'choices': [{'finish_reason': 'stop', 'message': {'content': '1. Let mud settle.\n2. Filter through clean cloth.'}}],
                    'usage': {'completion_tokens': 12}
                }).encode())
            return io.BytesIO(json.dumps({'status': 'ok'}).encode())

        with tempfile.NamedTemporaryFile() as mdl, tempfile.NamedTemporaryFile() as srv:
            Path(srv.name).chmod(0o755)
            w = ChatWorker(server=srv.name, model=mdl.name, persistent=True)
            self.addCleanup(w.close)
            w.process = SimpleNamespace(poll=lambda: None, terminate=lambda: None, wait=lambda timeout=2: 0, returncode=0)
            w.base = 'http://127.0.0.1:1'
            with patch('urllib.request.urlopen', side_effect=fake_urlopen):
                self.assertTrue(w.submit('How can I purify muddy water?'))
                w.thread.join(timeout=2)
                self.assertEqual(w.status, 'READY')
                reply = w.messages[-1][1]
                self.assertNotIn('AI reply withheld', reply)
                self.assertIn('Let mud settle', reply)
                self.assertIn('boil', reply.lower())
                self.assertIn('chemical', reply.lower())
                self.assertEqual(captured['params'], {'temperature': 0.35, 'top_p': 0.9, 'repeat_penalty': 1.10})

    # --- Objective B: Compass Tracking & Dynamic Rotation ---
    def test_standalone_compass_north_needle_cardinals_and_wraparound(self):
        self.ui.sim_has_fix = False
        self.ui.declination_deg = None
        self.h.go(app.Screen.STATUS)
        self.h.page = 3

        # Expected north-pointing needle angle on stationary rose: (0 - heading + 360) % 360
        for heading, exp_needle in [(0.0, 0.0), (90.0, 270.0), (180.0, 180.0), (270.0, 90.0), (359.0, 1.0), (1.0, 359.0)]:
            self.ui.sim_mag_heading = heading
            self.ui.tick(1000.0)
            tft = TFTDisplay(handheld=True)
            self.ui.render(tft)
            # Verify needle line endpoint in TFTDisplay ops
            cx, cy, r_len = 160, 98, 56
            rad = math.radians(exp_needle)
            exp_nx = int(cx + r_len * math.sin(rad))
            exp_ny = int(cy - r_len * math.cos(rad))
            lines = [op for op in tft.ops if op[0] == 'l' and op[1] == cx and op[2] == cy]
            self.assertTrue(any(op[3] == exp_nx and op[4] == exp_ny for op in lines),
                            f"Heading {heading} -> expected needle ({exp_nx},{exp_ny}), got {lines}")

    def test_tick_triggers_redraw_on_standalone_compass_and_home_without_gnss(self):
        self.ui.sim_has_fix = False
        self.ui.declination_deg = None
        self.h.go(app.Screen.STATUS)
        self.h.page = 3
        self.ui.sim_mag_heading = 10.0
        self.ui.tick(100.0)
        # Rotate at same integer second (100.2) -> tick() MUST return True
        self.ui.sim_mag_heading = 45.0
        self.assertTrue(self.ui.tick(100.2))

        self.h.go(app.Screen.HOME)
        self.ui.sim_mag_heading = 90.0
        self.assertTrue(self.ui.tick(100.4))

    def test_stationary_noise_hysteresis_and_dynamic_rotation(self):
        self.ui.declination_deg = 0.0
        self.ui.sim_mag_heading = 100.0
        s0 = self.ui.navigation_state()
        h0 = self.h.update_heading(s0)
        self.assertAlmostEqual(h0, 100.0)
        # Small 0.4 deg noise does not oscillate display_heading
        self.ui.sim_mag_heading = 100.4
        self.assertAlmostEqual(self.h.update_heading(self.ui.navigation_state()), 100.0)
        # Continuous CW & CCW rotation across 359 <-> 0
        for ang in list(range(0, 360, 15)) + list(range(345, -1, -15)):
            self.ui.sim_mag_heading = float(ang)
            h = self.h.update_heading(self.ui.navigation_state())
            self.assertAlmostEqual(h, float(ang), delta=0.1)

    def test_stale_and_out_of_order_telemetry_rejected_and_navigation_arrow_consistent(self):
        cal_path = self.root / 'comp.json'
        cal = CompassCalibrator(cal_path)
        cal.offset_x, cal.offset_y = 0.0, 0.0
        cal.reverse_y = True
        cal.is_calibrated = True
        cal.provenance = 'test'
        cal.save(cal_path)

        router = MockRouter()
        link = BridgeLink(lambda: router, calibrator=cal)
        self.addCleanup(link.close)
        wait_for(link, self.ui, lambda: link.encoder and link.active)
        sid = link.encoder.session
        link.confirmed = True

        # Out-of-order seq rejected
        t_ms = int(link.clock() * 1000) & 0xffffffff
        self.assertTrue(link._event('compass', sid, t_ms, '100,0,0', 10))
        self.assertFalse(link._event('compass', sid, t_ms, '0,100,0', 9))
        link.update(self.ui)

        # Navigation arrow consistency: destination East (90), device North (0) -> turn +90
        self.ui.current_screen = app.Screen.NAVIGATION
        self.ui.waypoint_mgr.add_waypoint('EastPt', 12.9716, 77.6946, activate=True)
        self.ui.sim_lat, self.ui.sim_lon = 12.9716, 77.5946
        self.ui.sim_has_fix = True
        self.ui.declination_deg = 0.0
        self.ui.sim_mag_heading = 0.0
        enc = IncrementalEncoder('s625')
        enc.local_arrow = True
        enc.frame(self.ui, now=1000)
        a_op = next(op for op in enc.pending[2] if op[0] == 'a')
        self.assertAlmostEqual(a_op[1], 90, delta=2)


if __name__ == '__main__':
    unittest.main()
