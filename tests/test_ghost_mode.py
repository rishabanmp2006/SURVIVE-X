"""Deterministic engine, ingress, source isolation and incident recovery tests."""
from dataclasses import asdict, replace
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

_ROOT = str(Path(__file__).resolve().parent.parent)
_BENCH = str(Path(__file__).resolve().parent.parent / "tools" / "benchmarks")
for p in (_ROOT, _BENCH):
    if p not in sys.path:
        sys.path.insert(0, p)

import app
import journey
import navigation as nav
from benchmark_ghost import BASE, WALL, NO_FIX, evaluate, fix, train, trajectory
from ghost_mode import Gait, Mode, Motion, Reconstruction, angle, offset
from ghost_runtime import GhostRuntime, MotionPipe, StrideStore
from hardware_sensors import LiveSensors
from test_stage6 import sentence
from wokwi.display_adapter import TFTDisplay


class GhostTests(unittest.TestCase):
    def test_stationary_noise_tilt_and_isolated_shock(self):
        g = Gait()
        count = 0
        for i in range(500):
            z = 9.80665+.12*math.sin(i) + (2 if i == 75 else 0)
            count += g.sample(Motion(i/25,(z*.6,0,z*.8)),0)
        self.assertEqual(count,0)
        self.assertIsNone(g.heading)

    def test_orientation_and_gyro_sign(self):
        g = Gait()
        for t,_,m,_,_ in trajectory(100,927):
            g.sample(m,4.)
            leg = t-85.
            truth = 37.+(0 if leg<0 else 52*math.sin(leg/23)+17*math.sin(leg/8))
            self.assertLess(abs(angle(g.heading-truth)),3)
        g.sample(Motion(101,(9.81,0,0),(0,0,0),(35,0,1),True,True),0)
        self.assertIsNone(g.heading)  # Forward axis vertical.

    def test_gyro_optional_mag_and_declination_required(self):
        for declination,mag,cal,expected in [(4,(30,0,-35),True,True),(None,(30,0,-35),True,False),
                (4,None,True,False),(4,(30,0,-35),False,False),(4,(170,0,0),True,False)]:
            gait = Gait()
            gait.sample(Motion(0,(0,0,9.8),None,mag,cal,True),declination)
            self.assertEqual(gait.heading is not None,expected)
            self.assertFalse(gait.gyro_ok)

    def test_persistent_equal_strength_field_rotation(self):
        gait = Gait()
        normal = Motion(1.,(0,0,9.8),(0,0,0),(30,0,-35),True,True)
        gait.sample(normal,0)
        for i in range(1,51):
            gait.sample(replace(normal,t=1+i/25,mag=(0,30,-35)),0)
            self.assertIsNone(gait.heading)
        gait.sample(replace(normal,t=3.04),0)
        self.assertEqual(gait.heading,0)

    def test_geodesic_edges(self):
        for base in ((0,179.99999),(89.99999,60),(-90,120),(90,-40)):
            p = offset(base,50.,130.)
            self.assertTrue(nav.validate_wgs84(*p)[0])
            self.assertAlmostEqual(nav.haversine_distance_m(*base,*p),math.hypot(50,130),places=5)
        self.assertLess(offset((0,179.99999),0,10)[1],0)

    def test_degrade_loss_candidate_hysteresis_and_jump(self):
        events = []
        e = Reconstruction(event=lambda k,**d: events.append((k,d)))
        for t in range(4):
            g = fix(BASE,t)
            e.tick(t,WALL+t,g)
        self.assertEqual(e.mode,Mode.GNSS_ACTIVE)
        e.tick(4.6,WALL+4.6,g)
        self.assertEqual(e.mode,Mode.GNSS_DEGRADED)
        e.tick(6,WALL+6,NO_FIX)
        self.assertEqual(e.mode,Mode.POSITION_UNAVAILABLE)
        self.assertIsNone(e.estimate)
        for t in (7,8,9):
            e.tick(t,WALL+t,fix((50,100),t))
        self.assertEqual(e.trusted,g)
        for t in (10,11):
            e.tick(t,WALL+t,fix(BASE,t))
            self.assertEqual(e.mode,Mode.GNSS_REACQUIRING)
        e.tick(12,WALL+12,NO_FIX)
        for t in (13,14,15):
            e.tick(t,WALL+t,fix(BASE,t))
        self.assertEqual(e.mode,Mode.GNSS_ACTIVE)
        self.assertIsNone(next(d["error_m"] for k,d in events if k=="correction"))
        self.assertEqual(sum(k=="gnss_loss" for k,d in events),1)

    def test_reject_bad_fix_sources_and_metadata(self):
        g = fix(BASE,0)
        for edit in [dict(accuracy_m=50),dict(accuracy_m=0),dict(hdop=4),dict(satellites=3),
                     dict(sensor_mode=nav.SensorMode.MANUAL),dict(sensor_mode=nav.SensorMode.PHONE),
                     dict(fix_quality=6),dict(fix_quality=True),dict(lat=math.nan),dict(timestamp=WALL+5)]:
            self.assertFalse(Reconstruction.quality(replace(g,**edit),WALL))
        self.assertFalse(Reconstruction.quality(g,WALL+3))

    def test_heldout_walks_baselines_and_long_outage(self):
        h = train()
        self.assertGreaterEqual(len(h),3)
        for seconds in (30,60,120,300):
            r = evaluate(seconds,h)
            self.assertLess(r['adaptive']['rmse_m'], r['fixed']['rmse_m'])
            self.assertLess(r['fixed']['rmse_m'],r['baseline']['rmse_m'])
            self.assertLessEqual(abs(r['steps']-r['true_steps']),2)
            self.assertLess(r['latency_s'],3)
            if seconds >= 120:
                self.assertLess(r['active_s'],seconds-10)
                self.assertGreater(r['model_m'],35)

    def test_carry_interference_sensor_gaps_and_uncertainty(self):
        for fault in ('carry','mag','accel','gap'):
            e = Reconstruction()
            radii = []
            for t,_,m,g,_ in trajectory(100,58,(85,100)):
                if t > 90:
                    m = {'carry':replace(m,fixed_carry=False),'mag':replace(m,mag=(0,90,100)),
                         'accel':replace(m,accel=(math.nan,0,9.8)),'gap':None}[fault]
                if m: e.motion(m,4.)
                e.tick(t,WALL+t,g)
                if 88 <= t <= 90:
                    self.assertEqual(e.mode,Mode.GHOST_ACTIVE)
                if t > 85:
                    radii.append(e.radius)
            self.assertEqual(radii,sorted(radii))
            self.assertIsNone(e.bearing(nav.Waypoint("Far",30,40)))
            self.assertIsNone(e.alignment)
            self.assertNotEqual(e.mode,Mode.GHOST_ACTIVE)

    def test_free_hand_never_calibrates_course_or_stride(self):
        e = Reconstruction()
        for t,_,m,g,_ in trajectory(75,18):
            e.motion(replace(m,fixed_carry=False),4)
            e.tick(t,WALL+t,g)
        self.assertGreater(e.total_steps,90)
        self.assertFalse(e.history)
        self.assertIsNone(e.alignment)

    def test_inconsistent_course_and_stationary_calibration(self):
        for stationary in (False,True):
            e = Reconstruction()
            for t,_,m,g,_ in trajectory(75,18):
                if stationary:
                    g = replace(g,lat=BASE[0],lon=BASE[1])
                else:
                    m = replace(m,mag=(28*math.cos(t),28*math.sin(t),-30))
                e.motion(m,4)
                e.tick(t,WALL+t,g)
            self.assertFalse(e.history)

    def test_suspension_reacquisition_and_preserved_estimate(self):
        events = []
        e = Reconstruction(limit=10,event=lambda k,**d: events.append((k,d)))
        modes = set()
        for t,_,m,g,_ in trajectory(118,927,(85,115)):
            e.motion(replace(m,fixed_carry=False) if t > 91 else m,4)
            e.tick(t,WALL+t,g)
            if t == 89:
                self.assertIsNotNone(e.bearing(nav.Waypoint("Far",30,40)))
                self.assertIsNone(e.bearing(nav.Waypoint("Near",*e.estimate)))
                old = e.trusted
                e.trusted = replace(old,accuracy_m=None)
                self.assertIsNone(e.bearing(nav.Waypoint("Far",30,40)))
                e.trusted = old
            if t > 85: modes.add(e.mode)
        for mode in Mode: self.assertIn(mode,modes)
        correction = next(d for k,d in events if k=='correction')
        self.assertAlmostEqual(correction['error_m'],nav.haversine_distance_m(*correction['estimated'],correction['lat'],correction['lon']))
        self.assertTrue(any(d['source']=='PDR' for k,d in events if k=='estimate'))
        self.assertEqual(e.mode,Mode.GNSS_ACTIVE)
        self.assertEqual(e.steps,0)
        self.assertIsNone(e.estimate)

    def test_plausible_speed_but_inconsistent_reacquisition(self):
        e = Reconstruction(train())
        for t,truth,m,g,_ in trajectory(149,927,(85,145)):
            e.motion(m,4)
            if t > 145:
                g = replace(g,lat=offset(truth,-90,0)[0])
            e.tick(t,WALL+t,g)
        self.assertLess(nav.haversine_distance_m(e.trusted.lat,e.trusted.lon,g.lat,g.lon),3*64)
        self.assertGreater(nav.haversine_distance_m(*e.estimate,g.lat,g.lon),2*e.radius+2)
        self.assertIsNone(e.candidate)
        self.assertEqual(e.trusted.timestamp,WALL+85)

    def test_clock_and_sample_order(self):
        e = Reconstruction()
        sample = Motion(20,(0,0,9.8),None,(31,0,-30),True,True)
        e.motion(sample,4)
        e.motion(replace(sample,t=19),4)
        e.motion(replace(sample,t=math.nan),4)
        self.assertEqual(e.gait.last,20)
        e.tick(21,WALL+21,NO_FIX)
        with self.assertRaises(ValueError): e.tick(20,WALL+20,NO_FIX)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_stride_store_atomicity_conflict_and_corruption(self):
        path = self.root/'stride'
        a,b = StrideStore(path),StrideStore(path)
        self.assertEqual(a.load(),())
        b.load()
        a.submit((.81,.83))
        a.close()
        b.submit((1.,))
        b.close()
        self.assertIn('another session',b.error)
        self.assertEqual(StrideStore(path).load(),(.81,.83))
        with sqlite3.connect(path) as db: db.execute('update strides set metres=-3')
        self.assertEqual(StrideStore(path).load(),())
        path.write_bytes(b'corrupted')
        s = StrideStore(path)
        e = Reconstruction(s.load())
        self.assertTrue(s.error)
        self.assertEqual(e.stride,.72)
        s.submit((.9,))
        self.assertEqual(path.read_bytes(),b'corrupted')

    def test_pubx_accuracy_pairing_in_both_orders(self):
        t = [10.]
        gga = sentence('GPGGA,120000,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,')
        body = 'PUBX,00,120000.00,4807.0380,N,01131.0000,E,545.4,G3,2.3,3,0,0,0,,0.9,1,1,8,0,0'
        for first in (True,False):
            sensor = LiveSensors(clock=lambda:t[0],monotonic=lambda:t[0])
            if first:
                sensor.feed_nmea(sentence(body))
                self.assertFalse(sensor.gps().has_fix)
            sensor.feed_nmea(gga)
            stamp=sensor.gps().timestamp
            if not first:
                t[0]+=.2
                sensor.feed_nmea(sentence(body))
            self.assertEqual(sensor.gps().accuracy_m,2.3)
            self.assertEqual(sensor.gps().timestamp,stamp)
            sensor.disconnect_gnss()
            self.assertFalse(sensor.gps().has_fix)
        for bad in (body.replace('G3','DR'),body.replace('120000','120001'),
                    body.replace('4807.0380','4907.0380'),body.replace('2.3','0')):
            sensor = LiveSensors()
            sensor.feed_nmea(sentence(bad)+gga)
            self.assertIsNone(sensor.gps().accuracy_m)

    def test_receiver_revokes_same_epoch_in_live_engine(self):
        e = Reconstruction()
        for t in range(4):
            e.tick(t,WALL+t,fix(BASE,t,None))
        e.tick(3.1,WALL+3.1,fix(BASE,3,3.2))
        self.assertEqual(e.trusted.accuracy_m,3.2)
        self.assertEqual(e.fix_time,3.)
        e.tick(3.2,WALL+3.2,fix(BASE,3,60.))
        self.assertEqual(e.trusted.timestamp,WALL+2)
        self.assertNotEqual(e.mode,Mode.GNSS_ACTIVE)
        self.assertIsNone(e.estimate)

    def test_bounded_fifo_partial_future_stale_and_invalid(self):
        path = self.root/'motion'
        path.touch()
        with self.assertRaises(ValueError): MotionPipe(path)
        path.unlink()
        os.mkfifo(path)
        pipe = MotionPipe(path)
        self.addCleanup(pipe.close)
        w = os.open(path,os.O_WRONLY|os.O_NONBLOCK)
        self.addCleanup(os.close,w)
        good = json.dumps(asdict(Motion(12.,(0,0,9.8)))).encode()
        os.write(w,b'x'*700)
        bad,received = [],[]
        def poll(): pipe.poll(12.,received.append,lambda: bad.append(True))
        poll()
        os.write(w,b'\n'+good[:10])
        poll()
        os.write(w,good[10:]+b'\n'+good.replace(b'12.0',b'16.0')+b'\n'+good.replace(b'12.0',b'10.0')+b'\n')
        poll()
        self.assertEqual(len(received),1)
        self.assertGreaterEqual(len(bad),3)

    def test_live_nmea_maps_and_recorder_gate(self):
        wall = time.time()-2
        now = [wall]
        mono = [0.]
        sensors = LiveSensors(clock=lambda:now[0],monotonic=lambda:mono[0])
        ghost = GhostRuntime(self.root,clock=lambda:mono[0])
        rec = journey.Recorder(self.root/'journey')
        ui = app.SURVIVEXApp(str(self.root/'wp'),live_sensors=sensors,live_start=True,ghost=ghost,handheld=True,recorder=rec)
        try:
            ui.current_screen=app.Screen.NAVIGATION
            for i in range(3):
                mono[0]=i
                now[0]=wall+i
                sensors.feed_nmea(sentence(f'GPGGA,12000{i},4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,'))
                ui.tick(now[0])
                self.assertEqual(ui.get_current_gps().has_fix,i==2)
            sensors.disconnect_gnss()
            mono[0]+=4
            ui.tick(now[0]+4)
            self.assertFalse(ui.get_current_gps().has_fix)
            wire = TFTDisplay(handheld=True)
            ui.render(wire)
            labels = ' '.join(op[-1] for op in wire.ops if op[0]=='t')
            self.assertIn('POSITION UNAVAILABLE',labels)
            self.assertIn('GUIDANCE SUSPENDED',labels)
            self.assertIn('Last GNSS',labels)
            ui.sensor_mode=nav.SensorMode.SIMULATED
            ui.tick(now[0]+4)
            self.assertIsNone(ghost.engine.trusted)
        finally:
            ui.close()
        with journey.database(rec.path) as db:
            rows = [json.loads(s) for s, in db.execute("select record from events order by seq")]
        self.assertTrue(any(r['kind']=='ghost' and r['data']['event']=='gnss_loss' for r in rows))
        self.assertFalse(any(r['kind']=='position' and r['data']['source']=='PDR' for r in rows))

    def test_fifo_to_maps_bearing_and_suspension(self):
        path=self.root/'sensors.fifo'
        os.mkfifo(path)
        clock=[0.]
        runtime=GhostRuntime(self.root,path,limit=15.,clock=lambda:clock[0])
        w=os.open(path,os.O_WRONLY|os.O_NONBLOCK)
        self.addCleanup(os.close,w)
        class Source:
            reading=NO_FIX
            def gps(self): return self.reading
            def compass(self): return None
        source=Source()
        ui=app.SURVIVEXApp(str(self.root/'wp'),live_sensors=source,live_start=True,
                            live_declination=4.,ghost=runtime,handheld=True)
        self.addCleanup(ui.close)
        ui.current_screen=app.Screen.NAVIGATION
        ui.waypoint_mgr.add_waypoint('Survey target',*offset(BASE,300,200),source='survey')
        for t,_,m,g,_ in trajectory(142,927,(85,138)):
            clock[0]=t
            source.reading=g
            os.write(w,json.dumps(asdict(m)).encode()+b'\n')
            runtime.tick(ui,WALL+t)
            if t in (89,136,139,141):
                wire=TFTDisplay(handheld=True)
                ui.render(wire)
                words=' '.join(op[-1] for op in wire.ops if op[0]=='t')
                for op in wire.ops:
                    if op[0]=='t':
                        _,x,y,scale,_,value=op
                        self.assertLessEqual(x+6*scale*len(value),320)
                        self.assertLessEqual(y+8*scale,240)
                if t==89:
                    self.assertFalse(ui.get_current_gps().has_fix)
                    self.assertIn('Est. direct bearing',words)
                    self.assertIn('ESTIMATED POSITION',words)
                elif t==136:
                    self.assertIn('POSITION UNCERTAINTY HIGH',words)
                    self.assertIn('GUIDANCE SUSPENDED',words)
                elif t==139:
                    self.assertIn('REACQUIRING',words)
                    self.assertFalse(ui.get_current_gps().has_fix)
                else:
                    self.assertTrue(ui.get_current_gps().has_fix)
                    self.assertIn('GPS REACQUIRED',words)
                    self.assertIsNotNone(ui.get_current_compass())

    def test_abrupt_exit_recovers_ghost_evidence_without_live_continuity(self):
        path = self.root/'incident'
        script = """
            import os, sqlite3, sys, time
            sys.path.insert(0, os.path.abspath('tools/benchmarks'))
            import journey
            from benchmark_ghost import trajectory,WALL
            from ghost_mode import Reconstruction
            rec=journey.Recorder(sys.argv[1],session='cut',origin=journey.DEMO)
            eng=Reconstruction(event=lambda k,**d:rec.emit('ghost','observation',event=k,**d))
            for t,_,m,g,_ in trajectory(97,927,(85,97)):
                eng.motion(m,4)
                eng.tick(t,WALL+t,g)
            deadline=time.monotonic()+2
            while time.monotonic()<deadline:
                if rec.ready:
                    with sqlite3.connect(sys.argv[1]) as reader:
                        if reader.execute("select 1 from events where record like '%PDR%' limit 1").fetchone(): break
                time.sleep(.01)
            os._exit(0)
        """
        subprocess.run([sys.executable,'-c',textwrap.dedent(script),str(path)],check=True)
        before = hashlib.sha256(path.read_bytes()).digest()
        out = self.root/'evidence.json'
        journey.export(path,'cut',out)
        self.assertEqual(before,hashlib.sha256(path.read_bytes()).digest())
        doc=json.loads(out.read_text())
        previous=journey.ZERO
        for line,check in doc['events']:
            previous=journey.digest(previous,line)
            self.assertEqual(previous,check)
        rows=[json.loads(s) for s,_ in doc['events']]
        self.assertTrue(any(r['data'].get('source')=='PDR' for r in rows))
        self.assertFalse(any(r['kind']=='journey_end' for r in rows))
        new=GhostRuntime(self.root)
        self.addCleanup(new.close)
        self.assertIsNone(new.engine.estimate)
        self.assertIsNone(new.engine.trusted)
        self.assertEqual(new.engine.mode,Mode.POSITION_UNAVAILABLE)

    def test_ghost_mode_consensus_override_safety_audit(self):
        """Rigorous safety audit of 5-fix consensus override and failure modes."""
        from benchmark_ghost import trajectory, WALL

        def make_engine():
            eng = Reconstruction(limit=35.0)
            for t, _, m, g, _ in trajectory(97, 927, (85, 97)):
                if m: eng.motion(m, 4)
                if g: eng.tick(t, WALL + t, g)
            return eng

        camp = nav.Waypoint("Camp", 12.98, 77.60)

        # Case A: Degraded accuracy (accuracy=25m > 15m limit) MUST NOT trigger consensus override
        e = make_engine()
        for i in range(6):
            t_bad = 98.0 + i * 1.0
            bad_acc_fix = nav.GPSReading(12.9701, 77.5910, 900., WALL + t_bad, True, 25.0, 1.0, 8,
                                         nav.SensorMode.LIVE_GNSS, int(WALL + t_bad), 1)
            e.tick(t_bad, WALL + t_bad, bad_acc_fix)
            self.assertNotEqual(e.mode, Mode.GNSS_ACTIVE)
            self.assertIsNone(e.bearing(camp))

        # Case B: Large coordinate jump (> 3m/s from trusted anchor) MUST NOT override
        e = make_engine()
        for i in range(6):
            t_jump = 98.0 + i * 1.0
            teleport_fix = nav.GPSReading(13.50, 77.59, 900., WALL + t_jump, True, 3.0, 1.0, 8,
                                          nav.SensorMode.LIVE_GNSS, int(WALL + t_jump), 1)
            e.tick(t_jump, WALL + t_jump, teleport_fix)
            self.assertNotEqual(e.mode, Mode.GNSS_ACTIVE)

        # Case C: Erratic jump between candidate fixes (> 3.5 m/s step) resets sequence
        e = make_engine()
        t_c1 = 98.0
        fix1 = nav.GPSReading(12.9701, 77.5910, 900., WALL + t_c1, True, 3.0, 1.0, 8, nav.SensorMode.LIVE_GNSS, int(WALL + t_c1), 1)
        e.tick(t_c1, WALL + t_c1, fix1)
        self.assertIsNotNone(e.override_candidate)
        self.assertEqual(e.override_candidate[3], 1)

        t_c2 = 99.0
        # 15m jump in 1 second (15 m/s > 3.5 m/s maximum speed) resets candidate sequence
        fix2 = nav.GPSReading(12.97023, 77.5910, 900., WALL + t_c2, True, 3.0, 1.0, 8, nav.SensorMode.LIVE_GNSS, int(WALL + t_c2), 1)
        e.tick(t_c2, WALL + t_c2, fix2)
        # Sequence resets to count 1
        self.assertIsNotNone(e.override_candidate)
        self.assertEqual(e.override_candidate[3], 1)
        self.assertNotEqual(e.mode, Mode.GNSS_ACTIVE)

        # Case D: Stationary / consistent progression overrides drifted PDR and commits fix
        e = make_engine()
        events = []
        e.event = lambda k, **d: events.append(k)
        for i in range(5):
            t_good = 98.0 + i * 1.0
            stat_fix = nav.GPSReading(12.9701, 77.5910, 900., WALL + t_good, True, 2.5, 0.9, 8,
                                      nav.SensorMode.LIVE_GNSS, int(WALL + t_good), 1)
            e.tick(t_good, WALL + t_good, stat_fix)

        self.assertIn("gnss_override_pdr", events)
        self.assertEqual(e.mode, Mode.GNSS_ACTIVE)
        self.assertAlmostEqual(e.trusted.lat, 12.9701, places=4)
        self.assertFalse(e.lost)
