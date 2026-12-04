"""Stage 6.6.3.1 Tests: Peripheral Fault Tolerance, ADC Stability, Isolation & Bias Evaluation."""
import tempfile
import unittest
from pathlib import Path

import app
from joystick_calibration import (
    JoystickProfile,
    PeripheralHealthMonitor,
    diagnose_joystick_telemetry,
    evaluate_bias_resistor_network,
)
from test_stage6 import MockRouter, wait_for
from unoq_bridge import BridgeLink


class Stage6631PeripheralFaultTests(unittest.TestCase):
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

    def test_startup_neutral_gate_and_floating_noise_isolation(self):
        mon = PeripheralHealthMonitor(JoystickProfile())
        self.assertEqual(mon.health, 'WARMING')

        # Floating/off-center readings during startup must NOT emit or arm
        for _ in range(15):
            ev = mon.step((3800, 3900, 3850), (2050, 2060, 2040))
            self.assertIsNone(ev)
        self.assertFalse(mon.armed)

        # 10 consecutive stable neutral readings after settling arm the joystick
        for _ in range(11):
            ev = mon.step((2048, 2052, 2045), (2040, 2045, 2050))
            self.assertIsNone(ev)
        self.assertEqual(mon.health, 'OK')
        self.assertTrue(mon.armed)

        # Loose wire / floating ADC intra-sample spread > 250 suppresses and trips FAULT_UNSTABLE
        for _ in range(3):
            ev = mon.step((1200, 3600, 2900), (2048, 2050, 2049))
            self.assertIsNone(ev)
        self.assertEqual(mon.health, 'FAULT_UNSTABLE')
        self.assertGreater(mon.fault_count, 0)
        self.assertGreater(mon.suppressed_count, 0)

        # Reconnection with 10 consecutive stable neutral readings recovers automatically
        for _ in range(11):
            self.assertIsNone(mon.step((2048, 2050, 2046), (2048, 2049, 2047)))
        self.assertEqual(mon.health, 'OK')
        self.assertEqual(mon.recovery_count, 1)

    def test_calibrated_range_violation_and_stuck_input_guard(self):
        prof = JoystickProfile(center_x=2048, center_y=2048, min_x=600, max_x=3500, min_y=600, max_y=3500)
        mon = PeripheralHealthMonitor(prof)
        for _ in range(10):
            mon.step((2048, 2048, 2048), (2048, 2048, 2048))

        # Calibrated-range violation (< 600 - 250 = 350) trips FAULT_RANGE
        for _ in range(3):
            self.assertIsNone(mon.step((100, 105, 102), (2048, 2048, 2048)))
        self.assertEqual(mon.health, 'FAULT_RANGE')

        # Recover via neutral (1 reconnection jump + 10 stable neutral samples)
        for _ in range(11):
            mon.step((2048, 2048, 2048), (2048, 2048, 2048))
        self.assertEqual(mon.health, 'OK')

        # Stuck directional input stops emitting after bounded repeats and trips FAULT_STUCK
        emitted = []
        # Smooth ramp from neutral into RIGHT within calibrated range (3400)
        mon.step((2600, 2605, 2602), (2048, 2048, 2048))
        for _ in range(25):
            ev = mon.step((3400, 3405, 3402), (2048, 2048, 2048))
            if ev:
                emitted.append(ev)
        self.assertEqual(mon.health, 'FAULT_STUCK')
        self.assertLessEqual(len(emitted), 14)

    def test_legitimate_full_axis_diagonal_and_button_preserved(self):
        mon = PeripheralHealthMonitor(JoystickProfile())
        for _ in range(10):
            mon.step((2048, 2048, 2048), (2048, 2048, 2048))

        # Smooth transition to full-axis RIGHT (4090) -> emits RIGHT cleanly
        mon.step((2900, 2905, 2902), (2048, 2048, 2048))
        mon.step((3500, 3505, 3502), (2048, 2048, 2048))
        ev_r = mon.step((4090, 4092, 4088), (2048, 2048, 2048))
        self.assertEqual(ev_r, 'RIGHT')

        # Return to neutral and test diagonal movement (dominant Y=UP)
        mon.step((2900, 2900, 2900), (2048, 2048, 2048))
        mon.step((2048, 2048, 2048), (2048, 2048, 2048))
        mon.step((1200, 1200, 1200), (900, 900, 900))
        ev_diag = mon.step((900, 902, 898), (100, 105, 102))
        self.assertEqual(ev_diag, 'UP')

        # Return to neutral and test SELECT button
        mon.step((2048, 2048, 2048), (2048, 2048, 2048))
        self.assertEqual(mon.step((2048, 2048, 2048), (2048, 2048, 2048), sel_low=True), 'SELECT')

    def test_bridge_fault_isolation_storm_suppression_and_touch_independence(self):
        router = MockRouter()
        link = BridgeLink(lambda: router)
        self.addCleanup(link.close)
        wait_for(link, self.ui, lambda: bool(router.frames) and link.encoder and link.encoder.baseline is not None)
        sid = link.encoder.session
        fid = link.encoder.acknowledged

        # Peripheral fault status event is accepted without stopping bridge
        self.assertTrue(link._event('periph', sid, fid, 'J:3,E:0,F:1', 10))
        # Rapid burst of directional actions is rate-limited on host
        for s in range(11, 22):
            link._event('action', sid, fid, 'DOWN', s)
        link.update(self.ui)
        self.assertEqual(link.peripheral_status['joy'], 3)
        self.assertGreater(link.suppressed_actions, 0)

        # Touchscreen remains 100% responsive despite joystick fault
        self.ui.render(self.d)
        x, y, w, h, _ = next(t for t in self.h.targets if t[-1] == 'ai')
        cx, cy = x + w // 2, y + h // 2
        self.assertTrue(link._event('touch', sid, fid, f'down,{cx},{cy}', 22))
        self.assertTrue(link._event('touch', sid, fid, f'up,{cx},{cy}', 23))
        link.update(self.ui)
        self.assertEqual(self.ui.current_screen, app.Screen.ASSISTANT_INFO)

    def test_bias_resistor_evaluation_and_diagnostics(self):
        res_100k = evaluate_bias_resistor_network(100_000.0, 10_000.0)
        res_47k = evaluate_bias_resistor_network(47_000.0, 10_000.0)
        self.assertEqual(res_100k['open_circuit_adc'], 2048)
        self.assertTrue(res_100k['compatible_with_cal_defaults'])
        self.assertTrue(res_47k['compatible_with_cal_defaults'])
        self.assertIn('FAULT_UNSTABLE', diagnose_joystick_telemetry({
            'health': 'FAULT_UNSTABLE', 'spread_x': 420, 'spread_y': 380, 'faults': 2, 'suppressed': 6
        }))


if __name__ == '__main__':
    unittest.main()
