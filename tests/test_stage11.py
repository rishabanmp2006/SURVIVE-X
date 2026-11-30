"""Handheld UI tests use a synthetic places store and private temporary waypoints."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import app
from handheld import logical_point
from places import PlacesDatabase
from test_stage5 import FakeWorker
from test_stage6 import MockRouter, wait_for
from unoq_bridge import BridgeLink
from wokwi.display_adapter import IncrementalEncoder, ProtocolEncoder


class HandheldTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db = PlacesDatabase(self.root / 'db')
        db.populate_synthetic_fixtures()
        db.close()
        self.ui = app.SURVIVEXApp(str(self.root / 'wp'), str(self.root / 'db'), async_search=True, handheld=True)
        self.addCleanup(self.ui.close)
        self.h = self.ui.handheld
        self.d = app.HeadlessDisplayAdapter()
        self.now = 0
        self.render()

    def render(self):
        self.ui.render(self.d)

    def point(self, cmd):
        x, y, w, h, _ = next((t for t in self.h.targets if t[-1] == cmd))
        return (x + w // 2, y + h // 2)

    def tap(self, cmd):
        x, y = self.point(cmd)
        self.now += 1
        self.h.contact('down', x, y, self.now)
        self.h.contact('up', x, y, self.now + 0.1)
        self.render()

    def pending(self, condition):
        end = time.monotonic() + 3
        while not condition() and time.monotonic() < end:
            self.ui.tick()
            time.sleep(0.001)
        self.assertTrue(condition())
        self.render()

    def test_home_touch_routes_and_native_text_bounds(self):
        from wokwi.display_adapter import TFTDisplay
        actions = [
            ('nav', 'Navigation', app.Screen.NAVIGATION),
            ('sensors', 'System', app.Screen.STATUS),
            ('ai', 'Survival AI', app.Screen.ASSISTANT_INFO),
            ('log', 'Black Box', app.Screen.JOURNEY),
        ]
        wire = TFTDisplay(handheld=True)
        for command, label, screen in actions:
            self.ui.render(wire)
            rect = next(t for t in self.h.targets if t[-1] == command and t[1] >= 68)
            x, y, w, h, _ = rect
            drawn = []
            for op in wire.ops:
                if op[0] == 't' and x <= op[1] < x+w and y <= op[2] < y+h:
                    _, left, top, scale, _, value = op
                    self.assertLessEqual(left + 6 * scale * len(value), x+w)
                    self.assertLessEqual(top + 8 * scale, y+h)
                    drawn.append(value.strip())
            self.assertIn(label, drawn)
            self.assertGreaterEqual(h, 35)
            self.tap(command)
            self.assertEqual(self.ui.current_screen, screen)
            self.tap('back')
            self.assertEqual(self.ui.current_screen, app.Screen.HOME)

        self.tap('nav')
        wp = self.ui.waypoint_mgr.get_active_waypoint()
        wp.name = 'A village with a long name ' * 20 + '\nsecond line'
        self.ui.render(wire)
        title = next(op for op in wire.ops if op[0] == 't' and op[2] == 40)
        self.assertTrue(title[-1].endswith('...'))
        self.assertLessEqual(title[1] + 6 * title[3] * len(title[-1]), 312)

    def test_mapping_and_stale_contacts(self):
        self.assertEqual(logical_point(100, 0, (100, 0), (0, 200)), (0, 0))
        self.assertEqual(logical_point(200, 100, (0, 200), (0, 100), True), (319, 239))
        with self.assertRaises(ValueError):
            logical_point(-1, 0, (0, 100), (0, 200))
        x, y = self.point('nav')
        self.h.contact('up', x, y, 0)
        self.h.contact('down', x, y, 1)
        self.assertIsNotNone(self.h.press)
        self.h.contact('move', 1, 1, 1.1)
        self.h.contact('up', x, y, 1.2)
        self.assertEqual(self.ui.current_screen, app.Screen.HOME)
        self.h.contact('down', x, y, 2)
        self.ui.handle_action(app.Action.RIGHT)
        self.ui.handle_action(app.Action.SELECT)
        self.h.contact('up', x, y, 2.1)
        self.assertEqual(self.ui.current_screen, app.Screen.NAVIGATION)

    def test_navigation_and_places(self):
        self.tap('nav')
        self.assertIsNotNone(self.d.arrow_log[0]['angle_deg'])
        self.ui.sim_compass_available = False
        self.render()
        self.assertIsNone(self.d.arrow_log[0]['angle_deg'])
        self.ui.sim_has_fix = False
        self.render()
        self.assertIsNone(self.d.arrow_log[0]['angle_deg'])
        self.tap('near')
        self.pending(lambda: not self.ui.search_busy)
        self.assertFalse(self.ui.places_results)
        self.tap('back')
        if any(t[-1] == 'nav' for t in self.h.targets):
            self.tap('nav')
        self.tap('find')
        self.tap('query')
        for char in 'camp':
            if ('char', char) not in [t[-1] for t in self.h.targets]:
                self.tap('keys')
            self.tap(('char', char))
        self.tap('done')
        self.tap('search')
        self.pending(lambda: not self.ui.search_busy)
        self.tap(next((t[-1] for t in self.h.targets if isinstance(t[-1], tuple))))
        self.tap('navigate_place')
        self.pending(lambda: self.ui.current_screen == app.Screen.NAVIGATION)
        self.assertIn('Camp', self.ui.waypoint_mgr.get_active_waypoint().name)

    def test_swipe_and_coordinates(self):
        self.tap('nav')
        self.tap('near')
        self.pending(lambda: not self.ui.search_busy)
        self.assertGreater(len(self.ui.places_results), 3)
        self.h.contact('down', 60, 145, 4)
        self.h.contact('up', 63, 65, 4.1)
        self.now = 5
        self.render()
        self.assertEqual(self.h.page, 1)
        self.tap('back')
        self.tap('back')
        self.tap('sensors')
        self.tap('coords')
        self.tap(('edit', 'coord_lat_str'))
        self.tap('empty')
        self.tap(('char', '-'))
        self.tap(('char', '2'))
        self.tap('done')
        self.assertEqual(self.ui.coord_lat_str, '-2')

    def test_ai_and_recorder(self):
        self.ui.ai = FakeWorker()
        self.tap('ai')
        self.tap('ask')
        self.tap(('char', 'a'))
        self.tap('done')
        self.tap('send')
        self.assertEqual(self.ui.ai.status, 'GENERATING')
        self.tap('cancel')
        self.tap('clear')
        self.tap('back')
        self.assertTrue(self.ui.ai.messages)
        self.tap('clear')
        self.tap('confirm')
        self.assertFalse(self.ui.ai.messages)
        self.tap('back')
        self.tap('log')
        self.tap('start')
        self.assertIsNone(self.ui.recorder)
        self.tap('confirm')
        rec = self.ui.recorder
        self.assertFalse(rec.ai)
        self.pending(lambda: rec.last_committed_at is not None)
        rec.degraded = 'Events dropped: 1'
        self.render()
        self.assertTrue(any(('REC WARNING' in row.get('text', '') for row in self.d.draw_log)))
        self.tap('new')
        self.tap('confirm')
        self.pending(lambda: self.ui.recorder.id != rec.id)
        self.tap('stop')
        self.assertTrue(self.ui.recorder.closed)
        stopped = self.ui.recorder
        self.tap('back')
        self.tap('nav')
        self.tap('near')
        self.assertEqual(stopped.losses, {})

    def test_wire_and_bridge(self):
        enc = IncrementalEncoder('test')
        first = enc.frame(self.ui)
        self.assertEqual(json.loads(first[0])['body']['mode'], 'FULL')
        enc.acknowledge(1)
        self.ui.handle_action(app.Action.RIGHT)
        second = enc.frame(self.ui)
        self.assertEqual(json.loads(second[0])['body']['mode'], 'DELTA')
        for cmd in ('nav', 'saved', 'sensors', 'log', 'ai', 'near'):
            self.h.go(app.Screen.HOME)
            self.render()
            if cmd == 'near':
                self.tap('nav')
            if cmd == 'saved':
                self.tap('log')
            self.tap(cmd)
            self.assertTrue(list(ProtocolEncoder().frame(self.ui)))
        self.h.go(app.Screen.HOME)
        self.render()
        router = MockRouter()
        link = BridgeLink(lambda: router)
        self.addCleanup(link.close)
        wait_for(link, self.ui, lambda: bool(router.frames) and link.encoder.baseline is not None)
        sid = link.encoder.session
        fid = link.encoder.acknowledged
        x, y = self.point('nav')
        self.assertFalse(link._event('touch', sid, fid, 'up,320,0', 100))
        self.assertTrue(link._event('touch', 'old-session', fid, f'down,{x},{y}', 99))
        link.update(self.ui)
        self.assertIsNone(self.h.press)
        self.assertTrue(link._event('touch', sid, fid, f'down,{x},{y}', 100))
        wait_for(link, self.ui, lambda: link.encoder.acknowledged > fid)
        self.assertIsNotNone(self.h.press)
        self.assertTrue(link._event('touch', sid, link.encoder.acknowledged, f'up,{x},{y}', 101))
        link.update(self.ui)
        self.assertEqual(self.ui.current_screen, app.Screen.NAVIGATION)
        link._event('touch', sid, fid, f'down,{x},{y}', 100)
        link.update(self.ui)
        self.assertIsNone(self.h.press)

    def test_debounce_diagnostics_and_focus(self):
        self.tap('sensors')
        self.tap('sensor_details')
        self.tap('sim_fix')
        self.assertFalse(self.ui.sim_has_fix)
        x, y = self.point('sim_fix')
        self.h.contact('down', x, y, self.now + 0.12)
        self.h.contact('up', x, y, self.now + 0.13)
        self.assertFalse(self.ui.sim_has_fix)
        self.ui.handle_action(app.Action.BACK)
        self.render()
        self.h.go(app.Screen.NAVIGATION)
        self.render()
        self.tap('find')
        self.assertEqual(self.ui.current_screen, app.Screen.PLACES_SEARCH)
        self.render()
        self.tap('query')
        self.ui.handle_action(app.Action.CHAR_INPUT, 'a')
        self.ui.handle_action(app.Action.BACKSPACE)
        self.assertEqual(self.ui.places_query, '')

    def test_black_canvas_and_scrolled_speaker(self):
        from wokwi.display_adapter import TFTDisplay
        display = TFTDisplay(handheld=True)
        self.ui.ai.messages = [('You', 'Question?'), ('CDC reference', 'Reference text. ' * 90)]
        self.h.go(app.Screen.ASSISTANT_INFO)
        self.ui.render(display)
        self.assertEqual(display.background, (0, 0, 0))
        self.assertTrue(any(op[0] == 't' and op[-1] == 'CDC REFERENCE' for op in display.ops))
        self.assertIn('ask', [t[-1] for t in self.h.targets])

    def test_primary_swipes_and_protected_content(self):
        def drag(start, end, expected):
            self.now += 1
            x, y = start
            self.h.contact('down', x, y, self.now)
            self.h.contact('move', *end, self.now+.1)
            before = self.ui.current_screen
            self.render()
            self.assertEqual(self.ui.current_screen, before)
            self.h.contact('up', *end, self.now+.2)
            self.render()
            self.assertEqual(self.ui.current_screen, expected)
        ai, nav, log, status = self.h.primary
        self.h.go(ai)
        self.assertEqual(self.ui.current_screen, ai)
        self.ui.ai_input = 'draft question'
        for start, end, expected in [
                ((60,50),(230,50),ai), ((210,50),(190,49),ai),
                ((210,50),(110,50),nav), ((210,50),(110,50),log),
                ((210,50),(110,50),status), ((210,50),(110,50),status),
                ((100,50),(220,50),log), ((100,50),(220,50),nav)]:
            drag(start, end, expected)
        drag(self.point('find'), (300,199),nav)
        self.h.go(ai)
        self.assertEqual(self.ui.ai_input, 'draft question')
        self.ui.ai.messages = [('AI', 'Line one.\n' * 14)]
        self.render()
        drag((240,85),(70,85),ai)
        drag((100,78),(100,125),ai)
        self.assertGreater(self.ui.ai_scroll, 0)
        self.tap('ask')
        drag((230,110),(65,110),ai)
        self.assertEqual(self.h.editor, 'ai_input')
        self.assertEqual(self.ui.ai_input, 'draft question')

    def test_recent_history_requires_no_recording(self):
        self.tap('log')
        self.tap('history')
        self.pending(lambda: self.h.history_read is None)
        self.assertEqual(self.h.sessions, [])
        self.assertIsNone(self.ui.recorder)
        self.assertFalse((self.root/'survivex-journeys.sqlite').exists())

    def test_native_finger_swipe(self):
        self.enterContext(patch.dict(os.environ, SDL_VIDEODRIVER='dummy'))
        display = app.PygameDisplayAdapter(scale=2)
        self.addCleanup(display.close)
        adapter = app.PygameInputAdapter(self.ui)
        self.h.go(app.Screen.ASSISTANT_INFO)
        self.ui.render(display)
        for kind,x in [(app.pygame.FINGERDOWN,.8),(app.pygame.FINGERMOTION,.55),(app.pygame.FINGERUP,.2)]:
            app.pygame.event.post(app.pygame.event.Event(kind, x=x, y=.22, finger_id=5))
        while (action := adapter.read_action()) != app.Action.NONE:
            self.ui.handle_action(action, adapter.last_char)
        self.assertEqual(self.ui.current_screen, app.Screen.NAVIGATION)

    def test_pygame_mouse(self):
        self.enterContext(patch.dict(os.environ, SDL_VIDEODRIVER='dummy'))
        display = app.PygameDisplayAdapter(scale=2)
        try:
            adapter = app.PygameInputAdapter(self.ui)
            self.ui.render(display)
            self.tap('nav')
            self.h.last_up -= 1
            x, y = self.point('find')
            for kind, touch in [(app.pygame.MOUSEBUTTONDOWN, False), (app.pygame.MOUSEBUTTONUP, False), (app.pygame.MOUSEBUTTONDOWN, True), (app.pygame.MOUSEBUTTONUP, True)]:
                app.pygame.event.post(app.pygame.event.Event(kind, pos=(x * 2, y * 2), button=1, touch=touch))
            count = 0
            while (act := adapter.read_action()) != app.Action.NONE:
                self.ui.handle_action(act, adapter.last_char)
                count += 1
            self.assertEqual(count, 2)
            self.assertEqual(self.ui.current_screen, app.Screen.PLACES_SEARCH)
            self.ui.render(display)
            x, y = self.point('query')
            self.h.last_up -= 1
            for kind in (app.pygame.FINGERDOWN, app.pygame.FINGERUP):
                app.pygame.event.post(app.pygame.event.Event(kind, x=x/320, y=y/240, finger_id=1))
            while (act := adapter.read_action()) != app.Action.NONE:
                self.ui.handle_action(act, adapter.last_char)
            self.assertEqual(self.h.editor, 'places_query')
        finally:
            display.close()
