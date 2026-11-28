import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import navigation as nav
import journey
from ai_worker import ChatWorker
from device_session import DeviceSession
import app


class DeviceTests(unittest.TestCase):
    def test_lifecycle(self):
        session = DeviceSession()
        self.assertTrue(session.start())
        self.assertFalse(session.start())
        session.button(True,0)
        self.assertFalse(session.button(False,1))
        session.button(True,2)
        session.button(True,3)
        self.assertTrue(session.button(False,4))
        self.assertFalse(session.button(False,5))
        self.assertEqual(session.state,'STOPPING')
        session.stopped()
        self.assertEqual(session.state,'OFF')

    def test_consent(self):
        with tempfile.TemporaryDirectory() as tmp:
            parser = argparse.ArgumentParser()
            parser.add_argument('--waypoints',default=str(Path(tmp)/'wp'))
            journey.add_options(parser)
            self.assertIsNone(journey.configured(parser.parse_args([])))
            self.assertFalse(list(Path(tmp).iterdir()))
            with contextlib.closing(journey.configured(parser.parse_args(['--enable-auto-record']))) as first:
                self.assertFalse(first.ai)
            with contextlib.closing(journey.configured(parser.parse_args([]))) as second:
                self.assertNotEqual(first.id,second.id)
            self.assertIsNone(journey.configured(parser.parse_args(['--disable-auto-record'])))
            self.assertFalse(second.worker.is_alive())

    def test_unclean_process_preserves_committed_prefix(self):
        child = """
import os, sys, time
from journey import Recorder
r = Recorder(sys.argv[1], session='interrupted')
while r.last_committed_at is None and not r.error:
    time.sleep(0.01)
os._exit(2 if r.error else 17)
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'evidence.sqlite'
            result = subprocess.run([sys.executable, '-c', child, str(path)], timeout=8)
            self.assertEqual(result.returncode, 17)
            output = Path(tmp) / 'export.json'
            journey.export(path, 'interrupted', output)
            doc = json.loads(output.read_text())
            head = journey.ZERO
            kinds = []
            for raw, stored in doc['events']:
                head = journey.digest(head, raw)
                self.assertEqual(head, stored)
                kinds.append(json.loads(raw)['kind'])
            self.assertEqual(kinds, ['startup', 'journey_start'])
            self.assertEqual(head, doc['head'])

    def test_auto_record_touch_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            app.plc.PlacesDatabase(Path(tmp) / 'places').close()
            ui = app.SURVIVEXApp(str(Path(tmp) / 'wp'), str(Path(tmp) / 'places'), handheld=True)
            try:
                screen = ui.handheld
                screen.go(app.Screen.JOURNEY)
                clock = iter((1, 2, 3))
                def tap(cmd):
                    now = next(clock)
                    ui.render(app.HeadlessDisplayAdapter())
                    x, y, w, h, _ = next(t for t in screen.targets if t[-1] == cmd)
                    screen.contact('down', x + w//2, y + h//2, now)
                    screen.contact('up', x + w//2, y + h//2, now + 0.1)
                marker = Path(tmp) / '.survivex-auto-record'
                tap('auto')
                self.assertFalse(marker.exists())
                tap('confirm')
                screen.preference_write.result(timeout=2)
                screen.poll_write()
                self.assertTrue(marker.is_file())
                tap('auto')
                screen.preference_write.result(timeout=2)
                screen.poll_write()
                self.assertFalse(marker.exists())
            finally:
                ui.close()

    def test_cardinals_and_wrap(self):
        for heading,expected in ((0,0),(270,90),(180,180),(90,270),(359,1)):
            gps=nav.GPSReading(0,0,timestamp=100,accuracy_m=5)
            compass=nav.CompassReading(heading,100,True)
            state=nav.NavigationState.from_readings(gps,compass,0,current_time=100)
            self.assertAlmostEqual(state.to_destination(nav.Waypoint('North',1,0)).turn_angle_deg%360,expected)

    def test_automatic_reader_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp, patch('app.PygameDisplayAdapter'), \
                patch('hardware_sensors.NMEAReader') as reader, patch('app.pygame.time.Clock'), \
                patch('app.PygameInputAdapter') as inputs:
            inputs.return_value.read_action.return_value = app.Action.QUIT
            app.run_interactive(waypoints=str(Path(tmp)/'wp'))
            reader.return_value.start.assert_called_once()
            reader.return_value.close.assert_called_once()
            self.assertIsNone(reader.call_args.args[1])

    def test_stationary_gap_and_movement(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = journey.Recorder(Path(tmp)/'j',interval=5,max_gap=60)
            for t,lat in [(0,12),(5,12),(59,12),(60,12),(65,12.002)]:
                gps = nav.GPSReading(lat,77,timestamp=100+t,accuracy_m=5)
                r.observe(nav.NavigationState.from_readings(gps,None,None,100+t),None,mono=t)
            r.close()
            self.assertEqual(r.committed_sample,65)
            journey.export(r.path,r.id,Path(tmp)/'export')
            rows = [json.loads(row) for row,_ in json.loads((Path(tmp)/'export').read_text())['events']]
            self.assertEqual(sum(row['kind']=='position' for row in rows),3)
            self.assertTrue(all('_sample_mono' not in row['data'] for row in rows))

    def test_explicit_long_output_budget(self):
        from ai_worker import output_budget
        self.assertEqual(output_budget('Explain compasses in 3 steps.'), 128)
        self.assertEqual(output_budget('Explain in detail.'), 256)
        self.assertEqual(output_budget('List 10 distinct items.'), 256)

    def test_conservative_item_filter(self):
        from ai_worker import new_lines
        self.assertEqual(new_lines('1. Turn left.', '3. Turn left.', ordered_steps=True),
                         ('3. Turn left.', False))
        kept, removed = new_lines('1. Carry a compass.', '2. Pack a compass.\n3. Carry a spare compass.')
        self.assertTrue(removed)
        self.assertEqual(kept, '3. Carry a spare compass.')
        self.assertEqual(new_lines('1. Boil for 1 minute.', '1. Do not boil.\n2. Boil for 3 minutes.'),
                         ('1. Do not boil.\n2. Boil for 3 minutes.', False))
        self.assertEqual(new_lines('', 'Read the map carefully. Read the map carefully.'),
                         ('Read the map carefully.', True))

    def test_explicit_continue_uses_full_answer(self):
        worker = ChatWorker()
        worker.history = ['Give a detailed explanation.']
        worker.answer_context = 'First paragraph. ' * 90 + 'Last paragraph.'
        worker.messages = [('You', worker.history[0]), ('AI', worker.answer_context)]
        with patch.object(worker, 'submit', return_value=True) as submit:
            self.assertTrue(worker.continue_answer())
            submit.assert_called_once_with(worker.history[0], worker.answer_context)

    def test_continuation_lifecycle(self):
        for mode in ('stop','length','context','cancel','repeat','unverified'):
            with self.subTest(mode=mode):
                worker=ChatWorker(server='/usr/bin/true',model=__file__)
                proc=MagicMock()
                proc.poll.return_value=None
                worker.process,worker.base=proc,'http://localhost'
                calls=[]
                def request(req,timeout):
                    body=json.loads(req.data)
                    if req.full_url.endswith('/apply-template'):
                        value={'prompt':'formatted'}
                    elif req.full_url.endswith('/tokenize'):
                        value={'tokens':[1]*(950 if calls and mode=='context' else 10)}
                    else:
                        calls.append(body)
                        if len(calls)==2 and mode=='cancel':
                            worker.cancelled.set()
                        reason='stop' if mode=='stop' or len(calls)>1 else 'length'
                        value={'usage':{'completion_tokens': 10 if mode=='unverified' else 128}, 'choices':[{'finish_reason':reason,'message':{'content':
                            'Part one' if len(calls)==1 or mode=='repeat' else 'Part two'}}]}
                    resp=MagicMock()
                    resp.__enter__.return_value=io.BytesIO(json.dumps(value).encode())
                    return resp
                with patch('ai_worker.urllib.request.urlopen',side_effect=request):
                    worker._run('map symbols')
                if mode=='cancel':
                    self.assertFalse(worker.messages)
                else:
                    text=worker.messages[-1][1]
                    self.assertEqual('INCOMPLETE' in text,mode in ('context','repeat','unverified'))
                    if mode in ('unverified', 'stop'):
                        self.assertEqual(len(calls), 1)
                    if mode=='length':
                        self.assertEqual(calls[1]['messages'][-2]['content'], 'Part one')
                        self.assertEqual(text,'Part one Part two')
                worker.close()
