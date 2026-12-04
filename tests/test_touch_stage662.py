import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from handheld import Handheld
from touch_calibration import TARGETS_5, get_affine_coefficients, transform
from unoq_bridge import BridgeLink
from tools.benchmarks.touch_sampler_replay import replay, ROOT, SKETCH


class TouchTests(unittest.TestCase):
    def test_firmware_short_contacts_and_adc_outliers(self):
        result = replay((ROOT/SKETCH).read_text())
        self.assertEqual(result['single'], 200)
        self.assertEqual(result['rings'], 200)
        self.assertEqual(result['duplicate'], 0)
        self.assertEqual(result['down_error_p95_px'], 0)

    def test_rotated_calibration_at_edges(self):
        points = [(3600-9*y, 300+10*x) for x,y in TARGETS_5]
        cached = {'affine': get_affine_coefficients(points)}
        for x,y in ((0,0),(319,239),(159,119),(0,239),(319,0)):
            self.assertEqual(transform(cached,3600-9*y,300+10*x),(x,y))

    def test_closest_key_wins_seam(self):
        h = SimpleNamespace(layout=1,context=lambda:1,targets=[(0,0,10,20,'a'),(13,0,10,20,'b')])
        self.assertEqual(Handheld.hit(h,12,10),(1,'b'))
        self.assertEqual(Handheld.hit(h,10,10),(0,'a'))

    def test_stale_frame_cannot_activate_new_layout(self):
        with patch.object(BridgeLink,'_worker'):
            link = BridgeLink()
        self.addCleanup(link.close)
        link._new_session()
        h = SimpleNamespace(view_number=1,context=lambda:'keyboard',targets=[(0,0,20,20,'a')],
                            contact=Mock(),press=None,del_press_start=None)
        app = SimpleNamespace(handheld=h)
        link.encoder.acknowledged = 3
        link.touch_layouts[3] = link._touch_layout(app)
        h.targets = [(0,0,20,20,'b')]
        for seq,phase in enumerate(('down','up'),1):
            link._event('touch',link.encoder.session,3,phase+',4,4',seq)
        link.update(app)
        h.contact.assert_not_called()
        self.assertEqual(link.dropped_touches,2)
