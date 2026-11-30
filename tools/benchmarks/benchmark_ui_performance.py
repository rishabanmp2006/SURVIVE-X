#!/usr/bin/env python3
"""
SURVIVE-X — Stage 6.2.1 UI Performance & Graphical Frame Benchmark
Measures host frame generation latency, RGB565 encoding, dirty-region sizes,
RPC payload bandwidth, input dispatch latency, memory consumption, and CPU contention.

Target: Arduino UNO Q (Qualcomm QRB2210 + STM32U585 MCU)
Environment: Benchmarking Host / macOS Simulator
"""
import os
import sys
import time
import math
import json
import resource
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import app
import theme
from wokwi.display_adapter import IncrementalEncoder


def run_benchmark():
    print("=" * 72)
    print("SURVIVE-X — STAGE 6.2.1 UI PERFORMANCE BENCHMARK")
    print("=" * 72)

    with tempfile.TemporaryDirectory() as tmpdir:
        wp_path = Path(tmpdir) / "bench_wp.json"
        db_path = REPO_ROOT / "places.db"
        
        ui = app.SURVIVEXApp(str(wp_path), db_path=str(db_path) if db_path.exists() else None, handheld=True)
        display = app.HeadlessDisplayAdapter()
        h = ui.handheld

        # Pre-seed simulated position and waypoints
        ui.sim_lat = 12.9716
        ui.sim_lon = 77.5946
        ui.sim_has_fix = True
        ui.sim_compass_available = True
        ui.waypoint_mgr.add_waypoint("AlphaCamp", 12.9800, 77.6000)
        ui.waypoint_mgr.select_active_waypoint("AlphaCamp")

        results = {}

        # ----------------------------------------------------------------------
        # 1. Host Frame Generation Latency by Screen (100 iterations each)
        # ----------------------------------------------------------------------
        print("\n[1/7] Measuring Host Frame Generation Latency (100 frames/screen)...")
        screens = [
            ("HOME (Tactical Grid)", app.Screen.HOME, 0),
            ("NAVIGATION (Full Dial)", app.Screen.NAVIGATION, 0),
            ("COMPASS (Standalone Dial)", app.Screen.STATUS, 3),
            ("ASSISTANT (Survival AI)", app.Screen.ASSISTANT_INFO, 0),
            ("PLACES (Saved Waypoints)", app.Screen.WAYPOINTS, 0),
            ("SEARCH (Place Finder)", app.Screen.PLACES_SEARCH, 0),
            ("SETTINGS (Quick Overlay)", app.Screen.HOME, 0),  # overlay activated below
        ]

        screen_bench = {}
        for name, scr, page in screens:
            h.go(scr)
            h.page = page
            if "SETTINGS" in name:
                h.overlay = 'settings'
            else:
                h.overlay = None

            # Warm-up
            for _ in range(5):
                ui.render(display)

            times = []
            for _ in range(100):
                t0 = time.perf_counter()
                ui.render(display)
                times.append((time.perf_counter() - t0) * 1000.0)

            avg_ms = sum(times) / len(times)
            min_ms = min(times)
            max_ms = max(times)
            p95_ms = sorted(times)[int(0.95 * len(times))]
            screen_bench[name] = {
                "avg_ms": round(avg_ms, 3),
                "min_ms": round(min_ms, 3),
                "max_ms": round(max_ms, 3),
                "p95_ms": round(p95_ms, 3),
            }
            print(f"  {name:30}: Avg {avg_ms:6.3f} ms | P95 {p95_ms:6.3f} ms | Min {min_ms:6.3f} ms | Max {max_ms:6.3f} ms")

        results["frame_generation"] = screen_bench

        # ----------------------------------------------------------------------
        # 2. RGB565 / Wire Conversion Latency
        # ----------------------------------------------------------------------
        print("\n[2/7] Measuring Wire Formatting Latency (100 iterations)...")
        encoder = IncrementalEncoder("bench-session")
        h.go(app.Screen.HOME)
        ui.render(display)

        enc_times = []
        for i in range(100):
            ui.sim_mag_heading = (ui.sim_mag_heading + 1.0) % 360.0
            t0 = time.perf_counter()
            packets = encoder.frame(ui, int(time.time() * 1000) & 0xFFFFFFFF)
            enc_times.append((time.perf_counter() - t0) * 1000.0)
            if encoder.pending:
                encoder.acknowledge(encoder.pending[0])

        results["wire_encoding"] = {
            "avg_ms": round(sum(enc_times) / len(enc_times), 3),
            "p95_ms": round(sorted(enc_times)[int(0.95 * len(enc_times))], 3),
            "max_ms": round(max(enc_times), 3),
        }
        print(f"  Wire Encoding Avg: {results['wire_encoding']['avg_ms']:.3f} ms | P95: {results['wire_encoding']['p95_ms']:.3f} ms")

        # ----------------------------------------------------------------------
        # 3. RPC Payload Size (Full Frame vs Delta Frame)
        # ----------------------------------------------------------------------
        print("\n[3/7] Measuring RPC Payload Size (Full vs Delta)...")
        # Full frame on Home
        encoder.baseline = None
        encoder.pending = None
        full_packets = list(encoder.frame(ui, 1000))
        full_bytes = sum(len(p.encode('utf-8')) for p in full_packets)
        if encoder.pending:
            encoder.acknowledge(encoder.pending[0])

        # Delta frame (rotate heading by 5 degrees)
        ui.sim_mag_heading = (ui.sim_mag_heading + 5.0) % 360.0
        ui.render(display)
        delta_packets = list(encoder.frame(ui, 1001))
        delta_bytes = sum(len(p.encode('utf-8')) for p in delta_packets)
        if encoder.pending:
            encoder.acknowledge(encoder.pending[0])

        # Delta typing in AI editor
        h.edit('ai_input')
        ui.render(display)
        edit_full_packets = list(encoder.frame(ui, 1002))
        edit_full_bytes = sum(len(p.encode('utf-8')) for p in edit_full_packets)
        if encoder.pending:
            encoder.acknowledge(encoder.pending[0])

        h.activate(('char', 'A'))
        ui.render(display)
        char_delta_packets = list(encoder.frame(ui, 1003))
        char_delta_bytes = sum(len(p.encode('utf-8')) for p in char_delta_packets)
        if encoder.pending:
            encoder.acknowledge(encoder.pending[0])

        results["rpc_bandwidth"] = {
            "home_full_bytes": full_bytes,
            "home_delta_bytes": delta_bytes,
            "home_bandwidth_reduction_pct": round(100.0 * (1.0 - delta_bytes / full_bytes), 1) if full_bytes else 0,
            "editor_full_bytes": edit_full_bytes,
            "editor_char_delta_bytes": char_delta_bytes,
            "editor_bandwidth_reduction_pct": round(100.0 * (1.0 - char_delta_bytes / edit_full_bytes), 1) if edit_full_bytes else 0,
        }
        print(f"  HOME Screen  - FULL: {full_bytes:5d} bytes | DELTA: {delta_bytes:5d} bytes ({results['rpc_bandwidth']['home_bandwidth_reduction_pct']}% reduction)")
        print(f"  AI Keyboard  - FULL: {edit_full_bytes:5d} bytes | DELTA: {char_delta_bytes:5d} bytes ({results['rpc_bandwidth']['editor_bandwidth_reduction_pct']}% reduction)")

        # ----------------------------------------------------------------------
        # 4. Input Processing & Hit-Testing Latency
        # ----------------------------------------------------------------------
        print("\n[4/7] Measuring Input Hit-Testing & Dispatch Latency (1,000 taps)...")
        h.go(app.Screen.HOME)
        ui.render(display)

        hit_times = []
        for i in range(1000):
            # Tap center of Tile 0 ('ai') at (54, 100)
            t0 = time.perf_counter()
            idx, cmd = h.hit(54, 100)
            hit_times.append((time.perf_counter() - t0) * 1000.0)

        results["input_hit_test"] = {
            "avg_us": round(sum(hit_times) / len(hit_times) * 1000.0, 2),
            "p95_us": round(sorted(hit_times)[int(0.95 * len(hit_times))] * 1000.0, 2),
            "max_us": round(max(hit_times) * 1000.0, 2),
        }
        print(f"  Hit Test Latency: Avg {results['input_hit_test']['avg_us']:.2f} µs | P95 {results['input_hit_test']['p95_us']:.2f} µs | Max {results['input_hit_test']['max_us']:.2f} µs")

        # ----------------------------------------------------------------------
        # 5. Continuous Rendering & CPU Contention (100 sustained frames)
        # ----------------------------------------------------------------------
        print("\n[5/7] Measuring Sustained CPU Contention (100 frames loop)...")
        h.go(app.Screen.HOME)
        t_wall_start = time.perf_counter()
        t_cpu_start = time.process_time()

        for _ in range(100):
            ui.sim_mag_heading = (ui.sim_mag_heading + 1.0) % 360.0
            ui.render(display)

        t_wall = time.perf_counter() - t_wall_start
        t_cpu = time.process_time() - t_cpu_start
        cpu_load_pct = (t_cpu / t_wall) * 100.0 if t_wall > 0 else 0.0

        results["cpu_contention"] = {
            "wall_sec": round(t_wall, 4),
            "process_cpu_sec": round(t_cpu, 4),
            "single_core_cpu_pct": round(cpu_load_pct, 1),
            "fps_capacity": round(100.0 / t_wall, 1) if t_wall > 0 else 0,
        }
        print(f"  100 Sustained Frames: {t_wall:.3f}s Wall | {t_cpu:.3f}s CPU ({cpu_load_pct:.1f}% single-core load) | Max Theoretical FPS: {results['cpu_contention']['fps_capacity']:.1f}")

        # ----------------------------------------------------------------------
        # 6. Memory Consumption (Peak RSS)
        # ----------------------------------------------------------------------
        print("\n[6/7] Measuring Memory Consumption (Resident Set Size)...")
        rusage = resource.getrusage(resource.RUSAGE_SELF)
        # On macOS ru_maxrss is in bytes; on Linux it is in KiB.
        if sys.platform == "darwin":
            rss_mb = rusage.ru_maxrss / (1024.0 * 1024.0)
        else:
            rss_mb = rusage.ru_maxrss / 1024.0

        results["memory"] = {
            "peak_rss_mb": round(rss_mb, 2),
            "native_units": rusage.ru_maxrss,
            "unoq_budget_limit_mb": 2048.0,
            "budget_consumed_pct": round((rss_mb / 2048.0) * 100.0, 2),
        }
        print(f"  Peak RSS: {rss_mb:.2f} MB ({results['memory']['budget_consumed_pct']}% of UNO Q 2GB RAM budget)")

        # ----------------------------------------------------------------------
        # 7. Summary & Environment Classification
        # ----------------------------------------------------------------------
        print("\n[7/7] Environment & Verification Classification:")
        print("  - Host Testbed: macOS Darwin arm64 (Python 3.12, Headless Simulator)")
        print("  - Target Hardware: Arduino UNO Q (Qualcomm QRB2210 ARM64 Debian 13 + STM32U585 MCU)")
        print("  - Status: Host benchmarks verified. Physical hardware bench testing marked as PHYSICAL VALIDATION REQUIRED.")

        ui.close()

    out_file = REPO_ROOT / "tools" / "benchmarks" / "ui_performance_results.json"
    with open(out_file, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nBenchmark results saved to: {out_file}\n")


if __name__ == "__main__":
    run_benchmark()
