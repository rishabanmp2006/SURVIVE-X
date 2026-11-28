"""Compare two recorder implementations with identical synthetic observations."""
import argparse
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time

_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import journey
import navigation as nav


def measure(module, path, hours, scenario):
    now = 100000.0
    recorder = module.Recorder(path, origin=module.DEMO, clock=lambda: now)
    try:
        for elapsed in range(0, hours * 3600 + 1, 10):
            now = 100000.0 + elapsed
            lat = 12 + (elapsed * 0.000009 if scenario == 'walking' else 0)
            gps = nav.GPSReading(lat, 77, timestamp=now, accuracy_m=5,
                                 has_fix=scenario != 'outage' or elapsed % 3600 < 900)
            state = nav.NavigationState.from_readings(gps, None, None, current_time=now)
            dest = nav.Waypoint(str(elapsed // 60), 12, 77) if scenario == 'destinations' else None
            recorder.observe(state, dest, mono=elapsed)
            while recorder.pending.qsize() > 100 and recorder.worker.is_alive():
                time.sleep(0.001)
    finally:
        recorder.close()
    if recorder.losses or recorder.error:
        raise RuntimeError((recorder.losses, recorder.error))
    output = path.with_suffix('.json')
    module.export(path, recorder.id, output)
    doc = json.loads(output.read_text())
    head = module.ZERO
    for raw, stored in doc['events']:
        head = module.digest(head, raw)
        if head != stored:
            raise ValueError('Event hash mismatch')
    if head != doc['head'] or len(doc['events']) != doc['count']:
        raise ValueError('Export summary mismatch')
    return path.stat().st_size


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path, help='Trusted local copy of baseline journey.py')
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location('baseline_journey', args.baseline)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    with tempfile.TemporaryDirectory() as directory:
        print('hours scenario before_bytes after_bytes')
        for hours in (1, 10):
            for scenario in ('stationary', 'walking', 'outage', 'destinations'):
                sizes = [measure(m, Path(directory) / f'{hours}-{scenario}-{m.__name__}', hours, scenario)
                         for m in (baseline, journey)]
                print(hours, scenario, *sizes)
