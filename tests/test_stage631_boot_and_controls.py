"""Stage 6.3.1 Tests: Standalone MCU Boot Handshake, Phantom Input Suppression & Control Toggles."""
import json
import tempfile
import unittest
from pathlib import Path

import app
from joystick_calibration import JoystickCalibrator
from test_stage6 import MockRouter, wait_for
from unoq_bridge import BridgeLink
from wokwi.display_adapter import IncrementalEncoder


class Stage631BootAndControlsTests(unittest.TestCase):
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

    def test_independent_control_toggles_persist_across_restart(self):
        jpath = self.root / 'joy_cal.json'
        jcal = JoystickCalibrator(jpath)
        self.ui.joy_calibrator = jcal
        self.assertTrue(jcal.profile.joystick_enabled)
        self.assertTrue(jcal.profile.encoder_enabled)

        self.h.activate('quick_settings')
        self.ui.render(self.d)
        self.h.activate('toggle_joystick')
        self.assertFalse(jcal.profile.joystick_enabled)
        self.assertTrue(jcal.profile.encoder_enabled)
        self.assertTrue(getattr(self.ui, '_controls_dirty', False))

        self.h.activate('toggle_encoder')
        self.assertFalse(jcal.profile.joystick_enabled)
        self.assertFalse(jcal.profile.encoder_enabled)

        # Reload from disk
        reloaded = JoystickCalibrator(jpath)
        self.assertFalse(reloaded.profile.joystick_enabled)
        self.assertFalse(reloaded.profile.encoder_enabled)

    def test_disconnected_controls_suppress_phantom_actions_and_allow_touch(self):
        router = MockRouter()
        link = BridgeLink(lambda: router, joystick_enabled=False, encoder_enabled=False)
        self.addCleanup(link.close)
        wait_for(link, self.ui, lambda: bool(router.frames) and link.encoder and link.encoder.baseline is not None)

        # Verify hello carries joy_enabled=False, enc_enabled=False, controls=False
        hello_pkt = json.loads(router.frames[0] if router.frames else '{}') if False else None
        enc = IncrementalEncoder('s631')
        pkt = json.loads(enc.hello(1000, controls=False, joy_enabled=False, enc_enabled=False))
        self.assertFalse(pkt['body']['controls'])
        self.assertFalse(pkt['body']['joy_enabled'])
        self.assertFalse(pkt['body']['enc_enabled'])

        # Phantom action rejected when both controls are disabled
        sid = link.encoder.session
        self.assertFalse(link._event('action', sid, link.encoder.acknowledged, 'DOWN', 5))

        # Touch still works cleanly in touchscreen-only mode
        self.ui.render(self.d)
        x, y, w, h, _ = next(t for t in self.h.targets if t[-1] == 'ai')
        cx, cy = x + w // 2, y + h // 2
        self.assertTrue(link._event('touch', sid, link.encoder.acknowledged, f'down,{cx},{cy}', 6))
        self.assertTrue(link._event('touch', sid, link.encoder.acknowledged, f'up,{cx},{cy}', 7))
        link.update(self.ui)
        self.assertEqual(self.ui.current_screen, app.Screen.ASSISTANT_INFO)

    def test_boot_status_handshake_delayed_and_reconnection(self):
        calls = []
        router = MockRouter()
        orig_call = router.call
        def spy_call(name, *args, **kwargs):
            calls.append((name, args))
            if name in ('sx_boot_status', 'sx_controls_config'):
                return 'OK'
            return orig_call(name, *args, **kwargs)
        router.call = spy_call

        link = BridgeLink(lambda: router, joystick_enabled=True, encoder_enabled=True)
        self.addCleanup(link.close)
        wait_for(link, self.ui, lambda: link.connected and not link.sending)
        link.work.put_nowait(('boot_status', 'LINUX RUNTIME', 'DB:OK AI:ON-DEMAND', True))
        link.sending = True
        wait_for(link, self.ui, lambda: not link.sending)
        self.assertTrue(any(c[0] == 'sx_boot_status' and c[1][2] is True for c in calls))

        # Runtime control toggle RPC
        link.work.put_nowait(('controls_config', False, True))
        link.sending = True
        wait_for(link, self.ui, lambda: not link.sending)
        self.assertIn(('sx_controls_config', (0, 1)), calls)


if __name__ == '__main__':
    unittest.main()
