"""Time actual encoding and host transport against an immediate-accept RPC peer."""
import argparse
import os
import math
import resource
import statistics
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
if os.environ.get("SX_RENDER_BASELINE"):
    sys.path.insert(0, os.environ["SX_RENDER_BASELINE"])
import app
from unoq_bridge import BridgeLink
from wokwi.display_adapter import IncrementalEncoder


class Peer:
    def __init__(self):
        self.calls = 0

    def call(self, *args, **kwargs):
        self.calls += 1
        return 'OK'


def main(rounds, live_ai):
    measurements = defaultdict(list)
    with patch.object(BridgeLink,'_worker'):
        transport = BridgeLink(touch_points=[(0,0),(3190,0),(0,2390)])
    transport._new_session()
    # Keep the worker busy while update() routes real touchraw callbacks.
    # This harness drives frame delivery and acknowledgement synchronously.
    transport.work.get_nowait()
    action_ms = []
    event_seq = 0
    missed = 0
    with tempfile.TemporaryDirectory() as directory:
        ui = app.SURVIVEXApp(str(Path(directory)/'waypoints.json'), handheld=True)
        h = ui.handheld
        try:
            for _ in range(rounds):
                enc = IncrementalEncoder('bench')
                enc.local_arrow = True
                transport.encoder = enc
                transport.touch_layouts.clear()
                def frame(label):
                    peer = Peer()
                    start = time.perf_counter()
                    packets = enc.frame(ui, 1000)
                    encoded = time.perf_counter()
                    if packets:
                        transport._transmit_records(peer, packets)
                        transport.events.get()
                        enc.acknowledge(enc.pending[0])
                        transport.touch_layouts[enc.acknowledged] = transport._touch_layout(ui)
                    end = time.perf_counter()
                    measurements[label].append(((encoded-start)*1000,(end-start)*1000,
                        sum(map(len, packets or ())),peer.calls))
                h.go(app.Screen.HOME)
                frame('home_full')
                frame('home_idle')
                h.go(app.Screen.NAVIGATION)
                frame('transition')
                for angle in (359,0,1):
                    ui.sim_mag_heading = angle
                    frame('compass_view')
                h.go(app.Screen.ASSISTANT_INFO)
                h.edit('ai_input')
                ui.ai_input = ''
                frame('keyboard_full')
                for c in 'asdfasdf':
                    x,y,w,height,_ = next(t for t in h.targets if t[-1]==('char',c))
                    x += w//2
                    y += height//2
                    before = ui.ai_input
                    down = time.perf_counter()
                    for phase in ('down','up'):
                        event_seq += 1
                        transport._event('touchraw',enc.session,enc.acknowledged,
                                         f'{phase},{10*x},{10*y}',event_seq)
                    transport.update(ui)
                    action_ms.append((time.perf_counter()-down)*1000)
                    missed += ui.ai_input != before+c
                    frame('typing')
            if live_ai:
                h.go(app.Screen.ASSISTANT_INFO)
                if not ui.ai.submit('How should I organize my supplies before a hike?'):
                    raise RuntimeError('AI worker rejected benchmark prompt')
                last_sample = time.monotonic()
                gaps = []
                rendered = 0
                started = last_sample
                while ui.ai.thread.is_alive():
                    now = time.monotonic()
                    # Synthetic 50 Hz sensor service alongside real streamed UI.
                    gaps.append((now-last_sample)*1000)
                    last_sample = now
                    ui.sim_mag_heading = (ui.sim_mag_heading + 1) % 360
                    old_frame = enc.frame_id
                    frame('live_ai_view')
                    rendered += enc.frame_id != old_frame
                    time.sleep(max(0,.02-(time.monotonic()-now)))
                frame('live_ai_view')
                if ui.ai.error:
                    raise RuntimeError(ui.ai.error)
                print('live_ai_updates',rendered,'updates_per_s',round(rendered/(time.monotonic()-started),2),
                      'synthetic_sensor_service_gap_max_ms',round(max(gaps),3))
        finally:
            transport.close()
            ui.close()
    print('case  p95_encode_ms  p95_host_to_mock_ms  median_bytes  median_rpc')
    for name, rows in measurements.items():
        enc,total,size,calls = zip(*rows)
        def p95(values):
            return sorted(values)[math.ceil(len(values)*.95)-1]
        print(name,round(p95(enc),3),round(p95(total),3),statistics.median(size),statistics.median(calls))
    print('p95_host_action_ms',round(p95(action_ms),3),'missed_keyboard_actions',missed,'peak_rss_native',resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rounds',default=20,type=int)
    parser.add_argument('--live-ai', action='store_true')
    args = parser.parse_args()
    main(args.rounds,args.live_ai)
