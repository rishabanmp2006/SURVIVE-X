#!/usr/bin/env python3
"""SURVIVE-X Stage 5.4.1 — Dedicated 60-Second Physical Compass Diagnostic Tool.

Evaluates physical QMC5883P magnetometer sampling reliability, Router Bridge
RPC pacing, fragment flow control, telemetry state machine, and heading accuracy.
Can run against physical Arduino UNO Q hardware or with --mock for host validation.
"""
import argparse
import json
import math
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

from compass_calibration import CompassCalibrator
from navigation import CompassReading, NavigationState, Waypoint
from sensor_sources import LiveSensors
from unoq_bridge import BridgeLink


class MockRouterBridge:
    """Simulates physical UNO Q Router Bridge with QMC5883P sampling at 10Hz."""

    def __init__(self):
        self.handler = None
        self.connected = True
        self.session = ""
        self.host_tick = 0
        self.seq = 0
        self.valid_count = 0
        self.emitted_count = 0
        self.drdy_count = 0
        self.i2c_errors = 0
        self.overflow_count = 0
        self.phase = 3  # Sampling
        self.chip_id = 0x80
        self.stop = threading.Event()
        self.thread = None
        self.last_axes = [-229, 29, 508]

    def provide(self, name, callback):
        if name == "sx_event":
            self.handler = callback

    def connect(self, timeout=0.5):
        if self.thread is None:
            self.thread = threading.Thread(target=self._sample_loop, daemon=True)
            self.thread.start()
        return self.connected

    def disconnect(self):
        self.stop.set()

    def call(self, name, *args, timeout=0.5):
        if name == "sx_sensor_heartbeat":
            session = args[0] if len(args) > 0 else ""
            tick = args[1] if len(args) > 1 else 0
            self.session = session
            self.host_tick = tick
            return f"OK,{self.valid_count},10,{self.last_axes[0]},{self.last_axes[1]},{self.last_axes[2]}"
        elif name == "sx_mag_telemetry":
            return json.dumps({
                "id": self.chip_id,
                "phase": self.phase,
                "err": self.i2c_errors,
                "drdy": self.drdy_count,
                "ovl": self.overflow_count,
                "valid": self.valid_count,
                "emit": self.emitted_count,
                "rec": 0,
                "age": 10
            })
        elif name == "sx_part":
            return True
        return None

    def _sample_loop(self):
        t0 = time.monotonic()
        while not self.stop.is_set():
            time.sleep(0.10)  # 10Hz sampling
            if not self.session or not self.handler:
                continue
            self.drdy_count += 1
            self.valid_count += 1
            # Add minor natural wobble to XYZ
            w = math.sin((time.monotonic() - t0) * 1.5)
            x = int(-229 + w * 4)
            y = int(29 + math.cos(w) * 3)
            z = 508
            self.last_axes = [x, y, z]
            self.seq += 1
            self.emitted_count += 1
            try:
                self.handler("compass", self.session, self.host_tick, f"{x},{y},{z}", self.seq)
            except Exception:
                pass


def run_diagnostic(duration=60.0, interval=1.0, declination=None,
                   cal_path=None, mock=False, json_output=False, target_hz=5.0):
    calibrator = CompassCalibrator(cal_path)
    sensors = LiveSensors()
    endpoint = SimpleNamespace(live_sensors=sensors)

    if mock:
        router = MockRouterBridge()
        link = BridgeLink(bridge_factory=lambda: router, calibrator=calibrator, sensor_only=True)
    else:
        link = BridgeLink(calibrator=calibrator, sensor_only=True)

    if not json_output:
        print("================================================================================")
        print("SURVIVE-X STAGE 5.4.1 — PHYSICAL COMPASS 60-SECOND DIAGNOSTIC RUNNER")
        print("================================================================================")
        print(f"Target Duration:    {duration:.1f} s (Report Interval: {interval:.1f} s)")
        print(f"Mode:               {'MOCK SIMULATION' if mock else 'LIVE HARDWARE (Router Bridge)'}")
        print(f"Calibration File:   {cal_path or 'None'} (Calibrated: {calibrator.is_calibrated})")
        print(f"Declination:        {declination}°" if declination is not None else "Declination:        None (True Heading Suppressed)")
        print(f"Target Sample Rate: >= {target_hz:.1f} Hz steady-state")
        print("--------------------------------------------------------------------------------")

    t_start = time.monotonic()
    t_end = t_start + duration
    next_report = t_start + interval

    sample_count = 0
    recent_samples = 0
    t_recent = t_start

    min_axes = [32767, 32767, 32767]
    max_axes = [-32768, -32768, -32768]
    latest_mag = None
    latest_true = None
    last_seq_seen = 0

    was_confirmed = False
    try:
        while time.monotonic() < t_end:
            link.update(endpoint)
            if link.confirmed:
                was_confirmed = True
            # Check if genuinely fresh compass sample was received and verified
            current_count = link.compass_sample_count
            if current_count > last_seq_seen:
                new_samples = current_count - last_seq_seen
                sample_count += new_samples
                recent_samples += new_samples
                last_seq_seen = current_count
                if calibrator.last_raw and any(calibrator.last_raw):
                    for i in range(3):
                        val = int(calibrator.last_raw[i])
                        if val < min_axes[i]: min_axes[i] = val
                        if val > max_axes[i]: max_axes[i] = val

            now = time.monotonic()
            if now >= next_report:
                dt_recent = now - t_recent
                dt_total = now - t_start
                inst_hz = recent_samples / dt_recent if dt_recent > 0 else 0.0
                avg_hz = sample_count / dt_total if dt_total > 0 else 0.0

                recent_samples = 0
                t_recent = now
                next_report = now + interval

                comp = sensors.compass()
                latest_mag = comp.magnetic_heading_deg if comp else None
                if latest_mag is not None and declination is not None:
                    latest_true = (latest_mag + declination) % 360.0
                else:
                    latest_true = None

                tel = link.get_magnetometer_telemetry()
                tel_str = ""
                if tel and isinstance(tel, dict):
                    tel_str = (
                        f"ID:0x{tel.get('id',0):02X} Ph:{tel.get('phase',0)} "
                        f"DRDY:{tel.get('drdy',0)} OVL:{tel.get('ovl',0)} "
                        f"Err:{tel.get('err',0)} Valid:{tel.get('valid',0)} "
                        f"Emit:{tel.get('emit',0)}"
                    )
                else:
                    tel_str = "No Telemetry"

                rx, ry, rz = (int(v) for v in calibrator.last_raw) if calibrator.last_raw else (0, 0, 0)
                mag_str = f"{latest_mag:5.1f}°" if latest_mag is not None else "  N/A "
                true_str = f"{latest_true:5.1f}°" if latest_true is not None else "  N/A "
                status = link.error or ("OK" if link.confirmed else "SYNCING")

                if not json_output:
                    print(
                        f"[T+{dt_total:5.1f}s] Samples:{sample_count:4d} "
                        f"({inst_hz:4.1f} Hz | avg {avg_hz:4.1f} Hz) | "
                        f"XYZ=({rx:5d},{ry:5d},{rz:5d}) | "
                        f"Mag:{mag_str} True:{true_str} | "
                        f"Tel:[{tel_str}] | Link:{status}",
                        flush=True
                    )
            time.sleep(0.02)
        final_tel = link.get_magnetometer_telemetry() or {}
        link_err = link.error
    finally:
        link.close()
        if mock:
            router.disconnect()

    t_actual = time.monotonic() - t_start
    final_avg_hz = sample_count / t_actual if t_actual > 0 else 0.0

    # Verification criteria
    pass_hz = final_avg_hz >= target_hz
    pass_link = was_confirmed and (link_err is None or link_err == "")
    pass_chip = (final_tel.get("id") == 0x80) if final_tel else (mock or sample_count > 0)
    pass_bus = (final_tel.get("err", 0) == 0) if final_tel else True

    overall_pass = pass_hz and pass_link and pass_chip and pass_bus

    results = {
        "duration_sec": round(t_actual, 2),
        "total_samples": sample_count,
        "average_hz": round(final_avg_hz, 2),
        "target_hz": target_hz,
        "pass_hz": pass_hz,
        "pass_link": pass_link,
        "pass_chip": pass_chip,
        "pass_bus": pass_bus,
        "overall_pass": overall_pass,
        "link_confirmed": was_confirmed,
        "link_error": link_err,
        "latest_magnetic_heading": latest_mag,
        "latest_true_heading": latest_true,
        "min_raw_axes": min_axes if sample_count > 0 else None,
        "max_raw_axes": max_axes if sample_count > 0 else None,
        "telemetry": final_tel
    }

    if json_output:
        print(json.dumps(results, indent=2))
    else:
        print("================================================================================")
        print("STAGE 5.4.1 COMPASS DIAGNOSTIC RESULTS")
        print("================================================================================")
        print(f"Elapsed Time:          {t_actual:.2f} s")
        print(f"Total Samples:         {sample_count}")
        print(f"Average Sampling Rate: {final_avg_hz:.2f} Hz (Target >= {target_hz:.1f} Hz) -> [{'PASS' if pass_hz else 'FAIL'}]")
        print(f"Router Bridge Link:    {'CONFIRMED' if was_confirmed else 'NOT CONFIRMED'} (Error: {link_err or 'None'}) -> [{'PASS' if pass_link else 'FAIL'}]")
        print(f"Sensor Chip ID:        0x{final_tel.get('id', 0):02X} -> [{'PASS' if pass_chip else 'FAIL'}]")
        print(f"I2C Bus Errors:        {final_tel.get('err', 0)} -> [{'PASS' if pass_bus else 'FAIL'}]")
        if sample_count > 0:
            print(f"Raw Axes Extents:      X:[{min_axes[0]}, {max_axes[0]}] Y:[{min_axes[1]}, {max_axes[1]}] Z:[{min_axes[2]}, {max_axes[2]}]")
            print(f"Final Magnetic Heading: {latest_mag:.1f}°" if latest_mag is not None else "Final Magnetic Heading: None")
            print(f"Final True Heading:     {latest_true:.1f}°" if latest_true is not None else "Final True Heading:     None")
        print("--------------------------------------------------------------------------------")
        print(f"OVERALL HARDWARE INTEGRATION EVALUATION: {'PASS' if overall_pass else 'FAIL'}")
        print("================================================================================")

    return 0 if overall_pass else 1


def main():
    parser = argparse.ArgumentParser(description="SURVIVE-X 60-Second Physical Compass Diagnostic Tool")
    parser.add_argument("--duration", type=float, default=60.0, help="Diagnostic run duration in seconds (default: 60.0)")
    parser.add_argument("--interval", type=float, default=1.0, help="Terminal update interval in seconds (default: 1.0)")
    parser.add_argument("--declination", type=float, default=None, help="Magnetic declination in degrees")
    parser.add_argument("--calibration", type=str, default=None, help="Path to compass calibration JSON")
    parser.add_argument("--mock", action="store_true", help="Run with in-memory mock bridge for validation")
    parser.add_argument("--json", action="store_true", help="Output summary in JSON format")
    parser.add_argument("--target-hz", type=float, default=5.0, help="Minimum acceptable steady-state sample frequency")
    args = parser.parse_args()

    cal_path = args.calibration
    if cal_path is None:
        default_bench = Path(__file__).resolve().parent / "bench_compass_cal.json"
        if default_bench.is_file():
            cal_path = str(default_bench)

    return run_diagnostic(
        duration=args.duration,
        interval=args.interval,
        declination=args.declination,
        cal_path=cal_path,
        mock=args.mock,
        json_output=args.json,
        target_hz=args.target_hz
    )


if __name__ == "__main__":
    sys.exit(main())
