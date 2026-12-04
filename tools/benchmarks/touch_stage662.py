"""Operator-counted trials against the running graphical app with --touch-benchmark."""
import argparse
import json
import math
import statistics
import time
from pathlib import Path


def elapsed_us(end, start):
    return (end - start) & 0xffffffff


def percentile(values, fraction):
    return sorted(values)[math.ceil(fraction*len(values))-1] if values else None


def main():
    from arduino.router_bridge import Bridge
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace', type=Path)
    parser.add_argument('x', type=int)
    parser.add_argument('y', type=int)
    parser.add_argument('--command',required=True,type=json.loads,help='Expected command as JSON, e.g. ["char","a"]')
    parser.add_argument('--trials', type=int, default=100)
    args = parser.parse_args()
    if not (0 <= args.x < 320 and 0 <= args.y < 240 and args.trials > 0):
        parser.error('Choose a visible key centre and a positive number of trials')
    bridge = Bridge()
    if not bridge.connect(timeout=2):
        raise SystemExit('Router Bridge unavailable')
    def snapshot():
        start = time.monotonic()
        data = json.loads(bridge.call('sx_touch_diag', timeout=1))
        return data, start, time.monotonic()
    errors, feedback, action_upper, rates = [], [], [], []
    missed = duplicate = matches = once = wrong = 0
    try:
        with args.trace.open() as trace:
            for trial in range(args.trials):
                trace.seek(0,2)
                before, _, _ = snapshot()
                input(f'Trial {trial+1}: tap ({args.x},{args.y}) ONCE, release, then press Enter: ')
                after, sent, received = snapshot()
                # Include delayed dispatch without extending the measured action timestamp.
                time.sleep(0.55)
                events = [json.loads(line) for line in trace]
                actions = [e for e in events if e['phase']=='up' and e['activated']]
                correct = [e for e in actions if e["target"]==args.command]
                wrong += len(actions)-len(correct)
                once += len(correct)==1 and len(actions)==1
                missed += not correct
                duplicate += max(0,len(actions)-1)
                down = next((e for e in events if e['phase']=='down' and e['seq']==after['down_seq']),None)
                up = next((e for e in correct if e['seq']==after['up_seq']),None)
                elapsed = elapsed_us(after['now_us'],before['now_us'])
                if elapsed:
                    rates.append(1e6*elapsed_us(after['samples'],before['samples'])/elapsed)
                single_down = elapsed_us(after['down'],before['down']) == 1
                if down and single_down:
                    error = math.hypot(down['x']-args.x,down['y']-args.y)
                    errors.append(error)
                    matches += up is not None and len(actions)==1 and error<=5
                if single_down and after['draw_us']:
                    feedback.append(elapsed_us(after['draw_us'],after['start_us'])/1000)
                if single_down and down and up:
                    # MCU snapshot occurred somewhere inside [sent,received].
                    earliest = sent-elapsed_us(after['now_us'],after['start_us'])/1e6
                    action_upper.append(1000*(up['handled']-earliest))
                print(json.dumps(dict(trial=trial+1,actions=len(actions),events=events,
                     mcu_gap_max_us=after['gap_us'],sync_rtt_ms=1000*(received-sent))))
        print(json.dumps(dict(trials=args.trials,missed=missed,wrong_actions=wrong,extra_actions=duplicate,
             single_action_within_5px=matches, recognised_once_fraction=once/args.trials,
             median_error_px=statistics.median(errors) if errors else None,
             adc_to_draw_p95_ms=percentile(feedback,.95),
             adc_to_host_action_upper_p95_ms=percentile(action_upper,.95),
             median_sample_hz=statistics.median(rates) if rates else None,
             matched_latency_trials=len(action_upper))))
    finally:
        bridge.disconnect()


if __name__=='__main__':
    main()
