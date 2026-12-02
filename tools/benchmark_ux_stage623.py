#!/usr/bin/env python3
"""SURVIVE-X — Stage 6.2.3 Unified Performance & UX Benchmark Suite.

Supports:
  --host-only   Run deterministic host & wire-protocol benchmarks (no UNO Q hardware needed).
  --target      Query live UNO Q MCU & Bridge telemetry over Router Bridge (run on UNO Q).
"""
import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app
from joystick_calibration import JoystickCalibrator
from wokwi.display_adapter import IncrementalEncoder, TFTDisplay


def percentile(values, pct):
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return s[idx]


def run_host_benchmark():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = app.plc.PlacesDatabase(root / "places.db")
        db.populate_synthetic_fixtures()
        db.close()
        ui = app.SURVIVEXApp(str(root / "wp.json"), str(root / "places.db"), async_search=True, handheld=True)
        d = TFTDisplay(handheld=True)
        enc = IncrementalEncoder("bench")
        enc.local_arrow = True

        # 1. Touch-to-render latency across 100 simulated taps (Home <-> AI <-> Keyboard)
        touch_ms = []
        ui.render(d)
        for i in range(100):
            t0 = time.perf_counter()
            if ui.handheld.targets:
                x, y, w, h, _ = ui.handheld.targets[0]
                ui.handheld.contact("down", x + w // 2, y + h // 2, 100.0 + i)
                ui.handheld.contact("up", x + w // 2, y + h // 2, 100.05 + i)
            ui.render(d)
            touch_ms.append((time.perf_counter() - t0) * 1000.0)

        # 2. Full-frame vs Delta-frame encoding latency & byte counts
        ui.handheld.go(app.Screen.NAVIGATION)
        ui.waypoint_mgr.add_waypoint("Camp", 13.0, 78.0)
        ui.sim_lat, ui.sim_lon = 12.97, 77.59
        ui.sim_has_fix = True
        full_ms, full_bytes = [], []
        delta_ms, delta_bytes = [], []

        for i in range(20):
            enc.baseline = None
            enc.pending = None
            t0 = time.perf_counter()
            pkt = enc.frame(ui, now=1000 + i * 100)
            full_ms.append((time.perf_counter() - t0) * 1000.0)
            full_bytes.append(sum(len(p.encode()) for p in pkt))
            enc.acknowledge(enc.frame_id)

            ui.sim_mag_heading = (ui.sim_mag_heading + 37.0) % 360.0
            t0 = time.perf_counter()
            dpkt = enc.frame(ui, now=1050 + i * 100)
            delta_ms.append((time.perf_counter() - t0) * 1000.0)
            delta_bytes.append(sum(len(p.encode()) for p in dpkt) if dpkt else 0)
            if dpkt:
                enc.acknowledge(enc.frame_id)

        # 3. Joystick classification latency
        jcal = JoystickCalibrator()
        joy_us = []
        for i in range(500):
            t0 = time.perf_counter()
            jcal.classify_direction(500 + (i % 3000), 2048, armed=(i % 2 == 0))
            joy_us.append((time.perf_counter() - t0) * 1e6)

        ui.close()

    report = {
        "measurement_scope": "HOST_SIMULATOR_ONLY (not physical MCU/TFT timings)",
        "touch_to_host_render_ms": {
            "median": round(statistics.median(touch_ms), 3),
            "p95": round(percentile(touch_ms, 95), 3),
            "max": round(max(touch_ms), 3),
        },
        "full_frame_encode_ms": {
            "median": round(statistics.median(full_ms), 3),
            "p95": round(percentile(full_ms, 95), 3),
            "bytes_median": int(statistics.median(full_bytes)),
        },
        "delta_frame_encode_ms": {
            "median": round(statistics.median(delta_ms), 3),
            "p95": round(percentile(delta_ms, 95), 3),
            "bytes_median": int(statistics.median(delta_bytes)),
        },
        "joystick_classify_us": {
            "median": round(statistics.median(joy_us), 2),
            "p95": round(percentile(joy_us, 95), 2),
        },
    }
    print(json.dumps(report, indent=2))


def run_target_benchmark():
    from arduino.router_bridge import Bridge
    bridge = Bridge()
    if not bridge.connect(timeout=2):
        print("Router Bridge unavailable", file=sys.stderr)
        return 1
    try:
        rtt_ms = []
        for _ in range(10):
            t0 = time.perf_counter()
            mag = bridge.call("sx_mag_telemetry", timeout=0.5)
            rtt_ms.append((time.perf_counter() - t0) * 1000.0)
        joy = bridge.call("sx_joy_diag", timeout=0.5)
        touch = bridge.call("sx_touch_diag", timeout=0.5)
        print(json.dumps({
            "measurement_scope": "ACTUAL_UNOQ_TARGET_RPC",
            "rpc_rtt_ms": {
                "median": round(statistics.median(rtt_ms), 2),
                "p95": round(percentile(rtt_ms, 95), 2),
                "max": round(max(rtt_ms), 2),
            },
            "mcu_mag_telemetry": json.loads(mag) if isinstance(mag, str) and mag.startswith("{") else mag,
            "mcu_joy_diag": json.loads(joy) if isinstance(joy, str) and joy.startswith("{") else joy,
            "mcu_touch_diag": json.loads(touch) if isinstance(touch, str) and touch.startswith("{") else touch,
        }, indent=2))
    finally:
        bridge.disconnect()
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", action="store_true", help="Query live UNO Q target telemetry over Router Bridge")
    args = parser.parse_args()
    if args.target:
        sys.exit(run_target_benchmark())
    run_host_benchmark()
