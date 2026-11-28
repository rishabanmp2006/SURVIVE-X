import json
import time
import unittest
from unittest.mock import patch

import navigation as nav
from phone_bridge import PhoneBridge


class PhoneTests(unittest.TestCase):
    def setUp(self):
        self.bridge = PhoneBridge('192.168.1.3/24', None, None, 3)
        self.pair = self.bridge.receive('/start', {})
        self.now = time.time()-0.1
        self.packet = dict(self.pair, seq=1, sent=self.now,
                           position=dict(lat=12,lon=77,time=self.now,accuracy=5),
                           heading=dict(source='android.rotation_vector',reliable=True,
                                        time=self.now,magnetic=357))

    def state(self):
        return nav.NavigationState.from_readings(self.bridge.gps(), self.bridge.compass(), 3)

    def test_navigation_stop_and_consent_source(self):
        self.bridge.receive('/sample',self.packet)
        state=self.state()
        self.assertEqual(state.gps.sensor_mode,nav.SensorMode.PHONE)
        self.assertEqual(state.true_heading,0)
        target=nav.Waypoint('north',13,77)
        self.assertEqual(state.to_destination(target).turn_angle_deg,0)
        self.bridge.receive('/sample',dict(self.packet,seq=2,heading=None))
        self.assertIsNone(self.state().to_destination(target).turn_angle_deg)
        self.assertGreater(self.state().to_destination(target).distance_m,100000)
        self.bridge.receive('/stop',self.pair)
        self.assertFalse(self.state().has_position)
        with self.assertRaises(ValueError):
            self.bridge.receive('/sample',dict(self.packet,seq=3))

    def test_liveness_and_trust(self):
        self.bridge.receive('/sample',self.packet)
        with patch('phone_bridge.time.monotonic',return_value=self.bridge.last+4):
            self.assertFalse(self.state().has_position)
            self.assertIsNone(self.state().true_heading)
        with self.assertRaises(ValueError):
            self.bridge.receive('/sample',self.packet)
        with self.assertRaises(ValueError):
            self.bridge.receive('/sample',dict(self.packet,seq=2,sent=self.now-5))
        for i,invalid in enumerate(({'time':self.now-12},{'accuracy':70},{'lat':91},{'accuracy':None})):
            packet=dict(self.packet,seq=2+i,position=dict(self.packet['position'],**invalid),
                        heading=dict(self.packet['heading'],source='relative'))
            self.bridge.receive('/sample',packet)
            self.assertFalse(self.state().has_position)
            self.assertIsNone(self.state().true_heading)
        self.bridge.receive('/start',{})
        with self.assertRaises(ValueError):
            self.bridge.receive('/sample',dict(self.packet,seq=99))

    def test_observation_order_and_declination(self):
        self.bridge.receive('/sample', self.packet)
        for n, stamp in enumerate((self.now-.05, self.now), 2):
            self.bridge.receive('/sample',dict(self.packet, seq=n,
                position=dict(self.packet['position'],time=stamp,lat=13),
                heading=dict(self.packet['heading'],time=stamp,magnetic=120)))
            self.assertFalse(self.state().has_position)
            self.assertIsNone(self.state().true_heading)
        self.bridge.declination = None
        self.bridge.receive('/sample',dict(self.packet,seq=4))
        self.assertIsNone(self.bridge.compass())

    def test_experimental_preview_lifecycle(self):
        b = self.bridge
        b.declination = None
        preview = dict(absolute=True, source='deviceorientationabsolute', degrees=90,time=self.now)
        def send(seq, sample):
            return b.receive('/sample',dict(self.packet,seq=seq,heading=None,preview=sample))['previewAccepted']
        self.assertTrue(send(1,preview))
        self.assertEqual(b.experimental_heading(),90)
        self.assertIsNone(self.state().true_heading)
        with patch('phone_bridge.time.time',return_value=self.now+3.01):
            self.assertIsNone(b.experimental_heading())
        with patch('phone_bridge.time.monotonic',return_value=b.last+4):
            self.assertIsNone(b.experimental_heading())
        for seq, changes in enumerate((dict(absolute=False),dict(degrees=None),dict(degrees=360),
                                      dict(time=self.now-0.1),dict(source='relative')),2):
            self.assertFalse(send(seq,dict(preview,**changes)))
            self.assertIsNone(b.experimental_heading())
            self.assertTrue(self.state().has_position)
        self.assertTrue(send(10,dict(preview,time=time.time()-.01)))
        b.receive('/stop',self.pair)
        self.assertIsNone(b.experimental_heading())

    def test_restrict_interface(self):
        for address in ('0.0.0.0/0','8.8.8.8/24','192.168.1.255/24'):
            with self.assertRaises(ValueError):
                PhoneBridge(address,None,None)
