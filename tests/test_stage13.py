"""Run directly for the isolated trek with real Qwen and the offline Chrome dashboard."""
import argparse
import json
import os
from pathlib import Path
import resource
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

_ROOT = str(Path(__file__).resolve().parent.parent)
_TESTS = str(Path(__file__).resolve().parent)
for p in (_ROOT, _TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)

import app
import journey
from test_stage5 import FakeWorker
from wokwi.display_adapter import IncrementalEncoder


def trek(root, real):
    os.environ['SDL_VIDEODRIVER'] = 'dummy'
    parser = argparse.ArgumentParser()
    parser.add_argument('--waypoints', default=str(root/'wp.json'))
    journey.add_options(parser)
    rec = journey.configured(parser.parse_args(['--checkpoint', '1']), origin=journey.DEMO)
    assert rec and rec.automatic and not rec.ai
    app.plc.PlacesDatabase(root/'regional.db').close()
    app.nav.WaypointManager(root/'wp.json').save()
    ui = app.SURVIVEXApp(str(root/'wp.json'), str(root/'regional.db'), global_db=app.world.DEFAULT_DB,
                         async_search=True, handheld=True, recorder=rec)
    if not real:
        ui.ai = FakeWorker()
    display = app.PygameDisplayAdapter(scale=1)
    h = ui.handheld
    timings = []
    contact_time = 0

    def tap(cmd):
        nonlocal contact_time
        ui.render(display)
        x, y, w, height, _ = next(t for t in h.targets if t[-1] == cmd)
        contact_time += 1
        start = time.perf_counter()
        for phase, stamp in [('down', contact_time), ('up', contact_time + .1)]:
            h.contact(phase, x + w//2, y + height//2, stamp)
        ui.render(display)
        timings.append(1000*(time.perf_counter()-start))

    def wait(condition, deadline=10):
        start = time.monotonic()
        longest = 0
        ticks = 0
        while not condition():
            before = time.perf_counter()
            if ui.tick():
                ui.render(display)
            longest = max(longest, (time.perf_counter()-before)*1000)
            ticks += 1
            assert time.monotonic()-start < deadline, 'scenario timed out'
            time.sleep(.005)
        return round(time.monotonic()-start, 3), ticks, round(longest, 3)

    ui.sim_lat, ui.sim_lon = 12.9716, 77.5946
    ui.declination_deg = ui.sim_mag_heading = 0
    ui.session_starts.clear()
    ui.sim_has_fix = False
    ui.tick()
    screenshots = os.environ.get('SURVIVEX_SCREENSHOTS') if real else None
    def capture(name):
        if screenshots:
            folder = Path(screenshots)
            folder.mkdir(parents=True, exist_ok=True)
            ui.render(display)
            app.pygame.image.save(display.surface, folder/(name+'.png'))
    capture('welcome')
    tap('nav')
    ui.sim_has_fix = True
    ui.capture_start()
    ui.tick()
    tap('find')
    tap('query')
    for c in 'tumakuru':
        tap(('char', c))
    tap('done')
    tap('search')
    search = wait(lambda: not ui.search_busy)
    hit = next(p for p in ui.places_results if p.id == 1254089)
    tap(('place', hit.result_key, ui.search_generation))
    tap('navigate_place')
    wait(lambda: ui.current_screen == app.Screen.NAVIGATION)
    dest = ui.waypoint_mgr.get_active_waypoint()
    solution = ui.navigation_state().to_destination(dest)
    assert 67320 < solution.distance_m < 67340 and 307 < solution.bearing_deg < 308
    encoder = IncrementalEncoder('trek')
    full = list(encoder.frame(ui))
    encoder.acknowledge(1)
    probe = app.HeadlessDisplayAdapter()
    turns = []
    for heading in (90, 270, 359, 0):
        start = time.perf_counter()
        ui.sim_mag_heading = heading
        ui.tick()
        ui.render(display)
        turns.append((time.perf_counter()-start)*1000)
        ui.render(probe)
        assert h.display_heading == heading
        angle = probe.arrow_log[-1]['angle_deg']
        assert abs((solution.bearing_deg - heading - angle + 180) % 360 - 180) < 1e-8
    ui.sim_mag_heading = 90
    delta = list(encoder.frame(ui))
    assert json.loads(delta[0])['body']['mode'] == 'DELTA'
    time.sleep(1.05)
    ui.sim_lat += .001
    ui.tick()
    ui.sim_has_fix = False
    ui.tick()
    ui.render(probe)
    assert probe.arrow_log[-1]['angle_deg'] is None
    assert ui.navigation_state().to_destination(dest).turn_angle_deg is None
    ui.sim_lat += .001
    ui.sim_has_fix = True
    ui.tick()
    assert ui.navigation_state().to_destination(dest).turn_angle_deg is not None
    time.sleep(1.05)
    # Force the asynchronous writer to wait briefly while touch and rendering run.
    with sqlite3.connect(rec.path, timeout=2) as lock:
        lock.execute('BEGIN IMMEDIATE')
        ui.sim_lat += .001
        ui.tick()
        tap('back')
        sqlite_touch = timings[-1]
    tap('ai')
    ui.ai_input = 'What is a map? One sentence.'
    tap('send')
    contact_time += 1
    swipe_start = time.perf_counter()
    for phase, x, dt in [('down', 250, 0), ('move', 170, .05), ('up', 85, .1)]:
        h.contact(phase, x, 52, contact_time + dt)
    ui.render(display)
    swipe_ms = (time.perf_counter()-swipe_start)*1000
    assert ui.current_screen == app.Screen.NAVIGATION
    ai = wait(lambda: ui.ai.status in ('READY','ERROR'), 150) if real else None
    assert ui.ai.messages[-1][0] == 'AI' and not ui.ai.error
    assert ui.waypoint_mgr.get_active_waypoint() == dest
    if screenshots:
        ui.notification_time = 0
        capture('navigation')
        for cmd, name in [('ai','assistant'), ('log','journey'), ('sensors','device')]:
            tap(cmd)
            capture(name)
        tap('nav')
    ui.ai.close()  # Isolate interruption to evidence storage. Leave no inference child.
    start = time.process_time()
    ticks = []
    for _ in range(30):
        before = time.perf_counter()
        if ui.tick():
            ui.render(display)
        ticks.append((time.perf_counter()-before)*1000)
        time.sleep(1/30)
    cpu = time.process_time()-start
    print(dict(search_s_ticks_max_ms=search, ai_s_ticks_max_ms=ai,
               distance_m=solution.distance_m, bearing=solution.bearing_deg,
               sqlite_touch_ms=sqlite_touch, ai_swipe_render_ms=swipe_ms, touch_render_max_ms=max(timings), heading_render_max_ms=max(turns),
               idle_tick_max_ms=max(ticks), idle_process_cpu_s=cpu,
               peak_rss_native_units=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
               full_delta_bytes=[sum(len(s.encode()) for s in frame) for frame in (full,delta)]), flush=True)
    assert not rec.error and not rec.losses
    (root/'session').write_text(rec.id)
    os._exit(17)


def recover(real=False):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        journey.set_auto_record(root, True)
        child = subprocess.run([sys.executable, __file__, '--child', directory, str(int(real))], timeout=180)
        assert child.returncode == 17
        db = root/'survivex-journeys.sqlite'
        output = root/'recovered.json'
        journey.export(db, (root/'session').read_text(), output)
        doc = json.loads(output.read_text())
        head = journey.ZERO
        events = []
        for raw, stored in doc['events']:
            head = journey.digest(head, raw)
            assert head == stored
            events.append(json.loads(raw))
        assert head == doc['head'] and len(events) == doc['count']
        kinds = [e['kind'] for e in events]
        assert kinds[:2] == ['startup','journey_start'] and 'shutdown' not in kinds and 'journey_end' not in kinds
        assert any(e['kind']=='request' and e['data'].get('command')=='AI question' for e in events)
        assert 'ai_question' not in kinds and 'ai_response' not in kinds
        assert [e['data']['valid'] for e in events if e['kind']=='sensor'] == [False,True,False,True]
        print('Verified recovered events:', len(events), flush=True)
        if real:
            test_rescue_path = str(Path(__file__).resolve().parent / 'test_rescue.mjs')
            subprocess.run(['node', test_rescue_path, str(output)], check=True)


class TrekTests(unittest.TestCase):
    def test_display_heading_hysteresis(self):
        from handheld import Handheld
        from types import SimpleNamespace
        h = Handheld(SimpleNamespace(recorder=None, current_screen=app.Screen.HOME), app.Action, app.Colors)
        self.addCleanup(h.writer.shutdown)
        def reading(raw, stamp=100, mode=app.nav.SensorMode.LIVE_GNSS):
            gps = app.nav.GPSReading(0, 0, timestamp=stamp, accuracy_m=5, sensor_mode=mode)
            compass = app.nav.CompassReading(raw, stamp, True) if raw is not None else None
            state = app.nav.NavigationState.from_readings(gps, compass, 2, stamp)
            return h.update_heading(state)
        self.assertEqual(reading(357.8), 359.8)
        self.assertEqual(reading(358.1), 359.8)
        for raw in (359, 89, 269, 358):
            self.assertEqual(reading(raw), (raw + 2) % 360)
        self.assertIsNone(reading(None))
        self.assertEqual(reading(358.3), (358.3 + 2) % 360)
        self.assertEqual(reading(358.5, 110), .5)
        self.assertAlmostEqual(reading(358.6, 110, app.nav.SensorMode.SIMULATED), .6)

    @unittest.skipUnless(app.world.DEFAULT_DB.exists(), 'requires installed GeoNames index')
    def test_trek(self):
        recover()


if __name__ == '__main__':
    if sys.argv[1:2] == ['--child']:
        trek(Path(sys.argv[2]), bool(int(sys.argv[3])))
    else:
        recover(real=True)
