import unittest
import subprocess
import tempfile
import time
from unittest.mock import Mock, patch

from unoq_bridge import BridgeLink
from hardware_sensors import LiveSensors
from pathlib import Path
from touch_calibration import transform
from wokwi.display_adapter import region_delta


class FluidUITests(unittest.TestCase):
    def test_firmware_wrap_and_expiry(self):
        code = r'''#include "unoq_sketch/dial_motion.h"
        #include <cassert>
        int main() {
          assert(dialDifference(1,359)==2 && dialDifference(359,1)==-2);
          assert(dialFresh(12,UINT32_MAX) && !dialFresh(12,12) && !dialFresh(12,13));
        }'''
        repo_root = Path(__file__).resolve().parent.parent if Path(__file__).resolve().parent.name == "tests" else Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as temp:
            exe = Path(temp)/'motion'
            subprocess.run(['c++','-I',str(repo_root),'-x','c++','-','-o',exe],
                           input=code,text=True,check=True)
            subprocess.run([exe],check=True)

    def test_inputs_and_compass_during_graphical_transaction(self):
        # Hold the transport busy while the real update loop consumes MCU events.
        with patch.object(BridgeLink, '_worker'):
            link = BridgeLink(touch_points=[(0,0),(3190,0),(0,2390)])
        self.addCleanup(link.close)
        link._new_session()
        link.connected = link.confirmed = True
        link.encoder.acknowledged = 7
        link.actions = Mock()
        ui = Mock()
        ui.live_sensors = LiveSensors()
        sid = link.encoder.session
        tick = int(time.monotonic()*1000) & 0xffffffff
        for kind, frame, data, seq in [
                ('touchraw',7,'down,1000,500',10), ('action',7,'DOWN',11),
                ('action',7,'UP',12), ('compass',tick,'100,30,1',13),
                ('touchraw',7,'up,1000,500',14)]:
            self.assertTrue(link._event(kind,sid,frame,data,seq))
        link.update(ui)
        self.assertEqual(link.actions.receive.call_count,2)
        self.assertEqual([call.args[:3] for call in ui.handheld.contact.call_args_list],
                         [('down',100,50),('up',100,50)])
        self.assertIsNotNone(ui.live_sensors.compass())
        self.assertTrue(link._event('compass',sid,(tick-2500)&0xffffffff,'100,30,1',15))
        link.update(ui)
        self.assertIsNone(ui.live_sensors.compass())

    def test_rotated_touch(self):
        points = [(3800,200),(3800,3800),(200,200)]
        self.assertEqual(transform(points,200,3800),(319,239))
        self.assertEqual(transform(points,2000,2000),(160,120))
        with self.assertRaises(ValueError):
            transform([points[0]]*3,10,10)

    def test_dial_only_change(self):
        old = [['r',0,0,320,240,0,None],['a',359,1,0,5]]
        new = [old[0],['a',1,1,0,6]]
        self.assertEqual(region_delta(old,new),new[1:])
        self.assertEqual(region_delta(new,new),[])

    def test_edit_inside_button(self):
        old = [['r',0,0,320,240,0,None],['r',3,3,40,20,2,4],['t',6,5,1,1,'A']]
        delta = region_delta(old,old[:2]+[['t',6,5,1,1,'B']])
        self.assertTrue(delta)
        self.assertNotIn(old[0],delta)
