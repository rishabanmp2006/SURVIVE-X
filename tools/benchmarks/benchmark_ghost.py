"""Deterministic synthetic held-out pedestrian trajectories. No device or AI needed."""
import argparse
from dataclasses import asdict, replace
from pathlib import Path
import sys
import tempfile

_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import journey
import json
import math
import os
import random
import statistics
import time
import tracemalloc
from types import SimpleNamespace

import navigation as nav
from ghost_runtime import GhostRuntime
from ghost_mode import Motion, Mode, Reconstruction, offset

RATE = 25
BASE = (12.97, 77.59)
WALL = 1800000000.
NO_FIX = nav.GPSReading(0,0,has_fix=False,sensor_mode=nav.SensorMode.LIVE_GNSS)


def fix(point, t, accuracy=2.):
    return nav.GPSReading(*point,timestamp=WALL+t,accuracy_m=accuracy,hdop=.9,satellites=9,
                          fix_quality=1,receiver_utc=f"{int(t)//3600:02}{int(t)//60%60:02}{int(t)%60:02}",sensor_mode=nav.SensorMode.LIVE_GNSS)


def trajectory(seconds, seed, outage=None, training=False):
    """Ground truth is integrated from gait phase and prescribed course, independently of detector."""
    rng = random.Random(seed)
    n = e = phase = 0.
    gps = NO_FIX
    previous_heading = None
    for i in range(int(seconds*RATE)+1):
        t = i/RATE
        leg = t-85.
        walking_course = (18. if training else 68.) + (0 if leg < 0 or training else
                        52*math.sin(leg/23) + 17*math.sin(leg/8))
        cadence = (1.78 if training else 1.7) + .16*math.sin(t/17)
        length = (.89 if training else .87) + .032*math.sin(t/25)
        if i:
            phase += cadence/RATE
            n += length*cadence/RATE*math.cos(math.radians(walking_course))
            e += length*cadence/RATE*math.sin(math.radians(walking_course))
        position = offset(BASE,n,e)
        heading = walking_course + (24 if training else -31)
        yaw_rate = 0 if previous_heading is None else math.radians(heading-previous_heading)*RATE
        previous_heading = heading
        # Fixed, oblique carry. True north projected into the tilted body plane.
        pitch, roll = (.18,.26) if training else (-.34,.21)
        up = (math.sin(pitch),math.cos(pitch)*math.sin(roll),math.cos(pitch)*math.cos(roll))
        horizontal = math.sqrt(1-up[0]**2)
        forward = ((1-up[0]**2)/horizontal,-up[0]*up[1]/horizontal,-up[0]*up[2]/horizontal)
        left = (0.,up[2]/horizontal,-up[1]/horizontal)
        a = math.radians(heading-4.)  # local east-positive declination
        mag = tuple(24*(math.cos(a)*f+math.sin(a)*l)-34*u+rng.gauss(0,.25)
                    for f,l,u in zip(forward,left,up))
        dynamic = 2.15*math.sin(2*math.pi*phase)
        accel = tuple(u*(9.80665+dynamic)+rng.gauss(0,.09) for u in up)
        gyro = tuple(-yaw_rate*u+rng.gauss(0,.008) for u in up)
        motion = Motion(t,accel,gyro,mag,True,True)
        if i%RATE == 0:
            gps = fix(offset(position,rng.gauss(0,.55),rng.gauss(0,.55)),t)
        if outage and outage[0] < t <= outage[1]:
            gps = NO_FIX
        yield t,position,motion,gps,int(phase)


def train():
    engine = Reconstruction()
    for t,_,m,g,_ in trajectory(150,31415,training=True):
        engine.motion(m,4.)
        engine.tick(t,WALL+t,g)
    return tuple(engine.history)


def evaluate(seconds, history, seed=927):
    engines = [Reconstruction(history,learn_stride=False), Reconstruction(adaptive=False)]
    errors = [[],[],[]]
    start = 85.
    activated = None
    directed = 0
    previous = None
    distance = 0.
    elapsed_ns = 0
    for t,truth,m,g,cycles in trajectory(start+seconds,seed,(start,start+seconds)):
        begin = time.perf_counter_ns()
        engines[0].motion(m,4.)
        engines[0].tick(t,WALL+t,g)
        elapsed_ns += time.perf_counter_ns()-begin
        engines[1].motion(m,4.)
        engines[1].tick(t,WALL+t,g)
        if t == start:
            last = (g.lat,g.lon)
            first_cycle = cycles
        if t > start:
            distance += nav.haversine_distance_m(*previous,*truth)
            if activated is None and engines[0].mode == Mode.GHOST_ACTIVE:
                activated = t-start
            directed += engines[0].mode == Mode.GHOST_ACTIVE
            for data,est in zip(errors,[last,engines[1].estimate or last,engines[0].estimate or last]):
                data.append(nav.haversine_distance_m(*truth,*est))
        previous = truth
    def metrics(data):
        return dict(endpoint_m=round(data[-1],2),rmse_m=round(math.sqrt(statistics.mean(v*v for v in data)),2),
                    drift_pct=round(100*data[-1]/distance,2))
    return dict(seconds=seconds,walked_m=round(distance,2),
                baseline=metrics(errors[0]),fixed=metrics(errors[1]),adaptive=metrics(errors[2]),
                steps=engines[0].steps,true_steps=cycles-first_cycle,
                latency_s=round(activated,2) if activated is not None else None,
                active_s=directed/RATE,model_m=round(engines[0].radius,2),
                us_per_update=round(elapsed_ns/1000/((start+seconds)*RATE+1),2))


def memory(history):
    # Create inputs before starting the allocation tracer; exclude harness storage.
    rows = list(trajectory(145,927,(85,145)))
    tracemalloc.start()
    e = Reconstruction(history,learn_stride=False)
    for t,_,m,g,_ in rows:
        e.motion(m,4.)
        e.tick(t,WALL+t,g)
    current,peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return dict(retained_bytes=current,peak_bytes=peak)


def runtime_cost():
    """Time the real FIFO decoder and runtime tick. Measure allocations on a separate pass."""
    frames = [(t,json.dumps(asdict(m)).encode()+b"\n",g)
              for t,_,m,g,_ in trajectory(145,927,(85,145))]
    timings = []
    with tempfile.TemporaryDirectory() as folder:
        pipe = Path(folder)/"motion"
        os.mkfifo(pipe)
        for profile in (False,True):
            if profile: tracemalloc.start()
            clock = [0.]
            runtime = GhostRuntime(folder,pipe,clock=lambda:clock[0])
            ui = SimpleNamespace(sensor_mode=nav.SensorMode.LIVE_GNSS,recorder=None,
                                 live_sensors=SimpleNamespace(gps=lambda:current),live_declination=4.)
            fd = os.open(pipe,os.O_WRONLY | os.O_NONBLOCK)
            try:
                for clock[0],wire,current in frames:
                    os.write(fd,wire)
                    begin = time.perf_counter_ns()
                    runtime.tick(ui,WALL+clock[0])
                    if not profile: timings.append((time.perf_counter_ns()-begin)/1000)
                if profile:
                    retained,peak = tracemalloc.get_traced_memory()
                    tracemalloc.stop()
            finally:
                os.close(fd)
                runtime.close()
    return dict(mean_us=round(statistics.mean(timings),2),p95_us=round(sorted(timings)[int(.95*len(timings))],2),
                max_us=round(max(timings),2),retained_bytes=retained,peak_bytes=peak)


def demonstration(export_path=None):
    """Replay state changes and optionally export a disposable, explicitly synthetic incident."""
    clock = [WALL]
    with tempfile.TemporaryDirectory() as folder:
        rec = journey.Recorder(Path(folder)/"demo.sqlite", origin=journey.DEMO,
                               clock=lambda:clock[0]) if export_path else None
        def observe(kind, **data):
            if kind in ("transition", "correction", "estimate"):
                print(f"{clock[0]-WALL:6.2f} s  {kind:12} {data}")
            if rec:
                rec.emit("ghost","observation",event=kind,**data)
        e = Reconstruction(train(),event=observe,learn_stride=False)
        print("SYNTHETIC WALK  |  GNSS removed after 85 s and restored at 206 s")
        try:
            for t,_,m,g,_ in trajectory(211,927,(85,205)):
                clock[0] = WALL+t
                e.motion(m,4.)
                e.tick(t,clock[0],g)
                if rec and t.is_integer():
                    selected = g if e.mode == Mode.GNSS_ACTIVE else NO_FIX
                    state = nav.NavigationState.from_readings(
                        replace(selected,sensor_mode=nav.SensorMode.SIMULATED),None,None,clock[0])
                    rec.observe(state,None,mono=t)
        finally:
            if rec:
                rec.close()
        if rec:
            if rec.error or rec.losses:
                raise RuntimeError(rec.error or str(rec.losses))
            journey.export(rec.path,rec.id,export_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed",type=int,default=927)
    parser.add_argument("--demo", action="store_true", help="Print a synthetic outage and reacquisition timeline")
    parser.add_argument("--export", type=Path, help="Save a NEW synthetic journey export for offline review")
    args = parser.parse_args()
    if args.demo or args.export:
        demonstration(args.export)
        raise SystemExit
    history = train()
    print(json.dumps(dict(training_windows=len(history),stride_m=statistics.median(history),
                    results=[evaluate(d,history,args.seed) for d in (30,60,120,300)],
                    python_allocations=memory(history),host_fifo_runtime=runtime_cost()),indent=2))
