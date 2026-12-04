"""Tests for Stage 6.6.4.1 — Comprehensive Compass Reliability Repair."""

import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import app
import navigation as nav
import neon_wallpaper
import theme
from compass_calibration import CompassCalibrator
from hardware_sensors import LiveSensors
from unoq_bridge import BridgeLink
from wokwi.display_adapter import MAX_CHUNKS, IncrementalEncoder, TFTDisplay, region_delta


REPO_ROOT = Path(__file__).resolve().parent.parent


def _rasterize_ops_to_rgb565(ops, fb=None):
    """Minimal software rasterizer matching unoq_sketch primitives for dirty-vs-full equivalence tests."""
    buf = list(fb) if fb is not None else [0] * (320 * 240)
    wp_rows = neon_wallpaper.get_rgb_bytes()

    def _wp_px(x, y):
        off = (y * 320 + x) * 3
        r, g, b = wp_rows[off], wp_rows[off + 1], wp_rows[off + 2]
        return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)

    def _plot(x, y, c):
        if 0 <= x < 320 and 0 <= y < 240:
            buf[y * 320 + x] = c

    def _draw_line(x0, y0, x1, y1, c):
        dx = abs(x1 - x0)
        sx = 1 if x0 < x1 else -1
        dy = -abs(y1 - y0)
        sy = 1 if y0 < y1 else -1
        err = dx + dy
        while True:
            _plot(x0, y0, c)
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    for op in ops:
        k = op[0]
        if k == "w":
            x0, y0, w, h = op[1], op[2], op[3], op[4]
            for yy in range(max(0, y0), min(240, y0 + h)):
                for xx in range(max(0, x0), min(320, x0 + w)):
                    buf[yy * 320 + xx] = _wp_px(xx, yy)
        elif k in ("r", "R"):
            x0, y0, w, h, col, bc = op[1], op[2], op[3], op[4], op[5], op[6]
            for yy in range(max(0, y0), min(240, y0 + h)):
                for xx in range(max(0, x0), min(320, x0 + w)):
                    buf[yy * 320 + xx] = col
            if bc is not None:
                for xx in range(max(0, x0), min(320, x0 + w)):
                    _plot(xx, y0, bc)
                    _plot(xx, y0 + h - 1, bc)
                for yy in range(max(0, y0), min(240, y0 + h)):
                    _plot(x0, yy, bc)
                    _plot(x0 + w - 1, yy, bc)
        elif k == "l":
            _draw_line(op[1], op[2], op[3], op[4], op[5])
        elif k == "t":
            # Hash glyph cells into deterministic pixel markers across exact bounding box
            tx, ty, sc, col, txt = op[1], op[2], op[3], op[4], op[5]
            for idx, ch in enumerate(txt):
                cx = tx + idx * 6 * sc
                code = (col ^ (ord(ch) * 131)) & 0xFFFF
                for dy in range(8 * sc):
                    for dx in range(6 * sc):
                        if ((dx + dy + ord(ch)) & 1) == 0:
                            _plot(cx + dx, ty + dy, code)
        elif k == "a":
            ang, col, bg = op[1] % 360, op[2], op[3]
            cx, cy = (op[5], op[6]) if len(op) >= 7 else (259, 100)
            x0, y0 = max(0, min(239, cx - 40)), max(0, min(159, cy - 40))
            for yy in range(y0, y0 + 81):
                for xx in range(x0, x0 + 81):
                    buf[yy * 320 + xx] = bg
            rad = math.radians(ang)
            _draw_line(x0 + 40, y0 + 40, x0 + 40 + round(34 * math.sin(rad)), y0 + 40 - round(34 * math.cos(rad)), col)
        elif k == "p":
            col = op[1]
            for p1, p2 in zip(op[2:], op[3:] + [op[2]]):
                _draw_line(p1[0], p1[1], p2[0], p2[1], col)
    return buf


class _CompassMockBridge:
    """Mock RouterBridge supporting sx_part, sx_sensor_heartbeat, sx_mag_telemetry, and sx_nav_lease."""

    def __init__(self):
        self.handler = None
        self.seq = 0
        self.parts = []
        self.session = ""
        self.baseline = 0
        self.tx_sequence = 0
        self.connected = threading.Event()
        self.target_deg = 0.0
        self.shown_deg = 0.0
        self.active_screen = "BOOT"
        self.valid_samples = 0
        self.lease_calls = []

    def provide(self, name, callback):
        assert name == "sx_event"
        self.handler = callback

    def connect(self, timeout):
        self.connected.set()
        return True

    def disconnect(self):
        pass

    def emit(self, kind, session="", fid=0, action=""):
        self.seq += 1
        self.handler(kind, session, fid, action, self.seq)

    def push_compass(self, x, y, z, t_ms=0):
        self.valid_samples += 1
        self.emit("compass", self.session, t_ms, f"{int(x)},{int(y)},{int(z)}")

    def call(self, name, *args, **kwargs):
        if name == "sx_sensor_heartbeat":
            sess, tick = args[0], args[1]
            self.session = sess
            return f"OK,{self.valid_samples},25,200,0,0"
        if name == "sx_mag_telemetry":
            return json.dumps({
                "id": 128, "phase": 3, "err": 0, "drdy": self.valid_samples, "ovl": 0,
                "valid": self.valid_samples, "emit": self.valid_samples, "rec": 0, "age": 25,
                "render_max_ms": 12, "mag_gap_max_ms": 80, "lease_exp": 0,
                "dial_frames": len(self.lease_calls), "disappear": 0,
                "target_deg": round(self.target_deg, 1),
                "shown_deg": round(self.shown_deg, 1),
                "anim": 1 if self.lease_calls and self.lease_calls[-1][2] > 0 else 0,
                "screen": self.active_screen,
            })
        if name == "sx_nav_lease":
            sess, tgt, ttl = args[0], float(args[1]), int(args[2])
            self.lease_calls.append((sess, tgt, ttl))
            if ttl > 0:
                self.target_deg = tgt % 360.0
                # Simulate one shortest-path eased step toward target
                diff = (self.target_deg - self.shown_deg + 180.0) % 360.0 - 180.0
                self.shown_deg = (self.shown_deg + diff) % 360.0
                return f"OK,99999,{self.target_deg:.1f}"
            return "OK,CLEARED"
        if name == "sx_part":
            index, count, piece = args[0], args[1], args[2]
            if index == 0:
                self.parts = []
            self.parts.append(piece)
            if index + 1 < count:
                return True
            msg = json.loads("".join(self.parts))
            if msg["kind"] == "hello":
                self.session = msg["session"]
                self.tx_sequence = msg["seq"]
                self.baseline = 0
                self.emit("resync", action="WAITING FOR FRAME")
            elif msg["kind"] == "frame_begin":
                self.active_screen = msg["body"]["screen"]
                self.tx_sequence = msg["seq"]
            elif msg["kind"] == "frame_end":
                self.baseline = msg["body"]["frame_id"]
                self.tx_sequence = msg["seq"]
                self.emit("ack", self.session, self.baseline)
            elif msg["kind"] == "ping":
                self.tx_sequence = msg["seq"]
                self.emit("ack", self.session, self.baseline)
            return True
        return True


class TestStage6641CompassReliability(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="s6641_"))
        self.cal_path = self.tmp / "compass_cal.json"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1. Reproducing & Rejecting Observed Physical Calibration Failures
    # ------------------------------------------------------------------
    def test_observed_partial_6_sector_rotation_rejected_without_corrupting_prior(self):
        cal = CompassCalibrator(self.cal_path)
        cal.begin_calibration()
        for ang in range(0, 720, 15):
            r = math.radians(ang)
            cal.add_sample(180 + 250 * math.cos(r), -125 + 250 * math.sin(r), -90)
        ok_init, msg_init = cal.complete_calibration()
        self.assertTrue(ok_init, msg_init)
        saved_off = (cal.offset_x, cal.offset_y)

        # Reproduce observed incomplete physical calibration (6/8 sectors only: 0..255 deg arc)
        cal.begin_calibration()
        for idx in range(177):
            ang = math.radians((idx % 256))
            cal.add_sample(181.5 + 154 * math.cos(ang), -128.5 + 210 * math.sin(ang), -93.5)

        cov, total = cal.coverage_progress()
        self.assertLess(cov, 8)
        self.assertEqual(total, 8)
        ok_bad, msg_bad = cal.validate_calibration()
        self.assertFalse(ok_bad)
        self.assertIn("sectors", msg_bad.lower())

        ok_done, _ = cal.complete_calibration()
        self.assertFalse(ok_done)
        # Prior valid calibration preserved atomically
        cal.cancel_calibration()
        self.assertTrue(cal.is_calibrated)
        self.assertEqual((cal.offset_x, cal.offset_y), saved_off)

    def test_observed_wild_vector_distortion_rejected_at_calibration_and_runtime(self):
        # Observed corrected vectors from physical diagnostic had |B| ranging 92.5 to 459.6
        distorted = [(75.7, -126.3), (81.7, -43.3), (147.4, 82.4), (-74.8, 453.5)]
        mags = [math.hypot(x, y) for x, y in distorted]
        self.assertGreater(max(mags) / min(mags), 4.0)

        # Feed heavily asymmetric/distorted circle (simulating one-sided metal disturbance) into calibrator
        cal = CompassCalibrator(self.cal_path)
        cal.begin_calibration()
        for deg in range(0, 360, 10):
            r = math.radians(deg)
            radius = 450.0 if 70 <= deg <= 140 else 100.0
            cal.add_sample(radius * math.cos(r), radius * math.sin(r), 0.0)
        ok, msg = cal.complete_calibration()
        self.assertFalse(ok, f"Distorted quadrant cluster should be rejected: {msg}")

        # Now calibrate cleanly and verify runtime disturbance gate catches (75,-126)->(-75,453) spikes
        cal.begin_calibration()
        for deg in range(0, 360, 10):
            r = math.radians(deg)
            cal.add_sample(181.5 + 180.0 * math.cos(r), -128.5 + 180.0 * math.sin(r), -93.5)
        ok_clean, msg_clean = cal.complete_calibration()
        self.assertTrue(ok_clean, msg_clean)
        self.assertAlmostEqual(cal.ref_field_mag, 180.0, delta=5.0)

        # Feed 3+ high-field disturbance spikes -> trips disturbance with persistence
        for _ in range(3):
            res = cal.assess_sample(181.5 - 80.0, -128.5 + 520.0, -93.5)
        self.assertTrue(res["disturbance"])
        self.assertEqual(res["disturbance_reason"], "STRONG_DISTURBANCE")

        # 1 good sample is not enough to clear hysteresis; 5 steady in-band samples recover
        res_one = cal.assess_sample(181.5 + 180.0, -128.5, -93.5)
        self.assertTrue(res_one["disturbance"])
        for deg in range(0, 50, 10):
            r = math.radians(deg)
            res_rec = cal.assess_sample(181.5 + 180.0 * math.cos(r), -128.5 + 180.0 * math.sin(r), -93.5)
        self.assertFalse(res_rec["disturbance"])

    def test_old_range_shifted_center_recovered_and_tilted_ellipse_with_outliers_calibrated(self):
        # Synthetic tilted ellipse matching observed X=307/Y=421 asymmetric spans + huge spike outliers
        cal = CompassCalibrator(self.cal_path)
        cal.begin_calibration()
        true_cx, true_cy = 337.5, -62.5  # Midpoint of observed raw X 35..640, Y -357..232
        theta = math.radians(28.0)
        for deg in range(0, 360, 8):
            r = math.radians(deg)
            ex = 280.0 * math.cos(r)
            ey = 190.0 * math.sin(r)
            rx = true_cx + ex * math.cos(theta) - ey * math.sin(theta)
            ry = true_cy + ex * math.sin(theta) + ey * math.cos(theta)
            cal.add_sample(rx, ry, -20.0)
        # Inject transient metal spikes that would have ruined naive min/max box
        cal.add_sample(2500.0, -2200.0, 0.0)
        cal.add_sample(-1800.0, 2100.0, 0.0)

        ok, msg = cal.complete_calibration()
        self.assertTrue(ok, msg)
        self.assertAlmostEqual(cal.offset_x, true_cx, delta=3.0)
        self.assertAlmostEqual(cal.offset_y, true_cy, delta=3.0)
        self.assertEqual(cal.cal_status, "VERIFIED")
        self.assertLess(cal.calibration_quality["residual_rms_pct"], 5.0)
        self.assertEqual(cal.calibration_quality["outlier_count"], 2)

        # Verify constant horizontal field magnitude across all 8 directions after calibration
        mags = []
        for deg in range(0, 360, 45):
            r = math.radians(deg)
            ex, ey = 280.0 * math.cos(r), 190.0 * math.sin(r)
            rx = true_cx + ex * math.cos(theta) - ey * math.sin(theta)
            ry = true_cy + ex * math.sin(theta) + ey * math.cos(theta)
            xc, yc, _ = cal.calibrated_vector(rx, ry, -20.0)
            mags.append(math.hypot(xc, yc))
        self.assertLess(max(mags) - min(mags), 10.0)

    def test_legacy_vs_verified_profile_distinction_and_bench_compatibility(self):
        bench = CompassCalibrator(REPO_ROOT / "bench_compass_cal.json")
        self.assertTrue(bench.is_calibrated)
        self.assertEqual(bench.cal_status, "LEGACY")

    # ------------------------------------------------------------------
    # 2. Runtime Safety, Disturbance Gating & LiveSensors Status
    # ------------------------------------------------------------------
    def test_disturbance_suppresses_steering_guidance_and_reports_status(self):
        sensors = LiveSensors(clock=lambda: 1000.0)
        self.assertEqual(sensors.compass_status(), "UNAVAILABLE")
        sensors.compass_sample(90.0, True, 999.9, field_mag=200.0, ref_field_mag=200.0)
        self.assertEqual(sensors.compass_status(), "LIVE")

        gps = nav.GPSReading(12.9716, 77.5946, timestamp=1000.0, has_fix=True, accuracy_m=4.0)
        dest = nav.Waypoint("NorthGate", 12.9800, 77.5946)
        sol_ok = nav.NavigationState.from_readings(gps, sensors.compass(), 0.0, current_time=1000.0).to_destination(dest)
        self.assertEqual(sol_ok.status, nav.NavStatus.OK)
        self.assertIsNotNone(sol_ok.turn_angle_deg)

        # Inject magnetic disturbance -> navigation must suppress steering
        sensors.compass_sample(
            90.0, True, 1000.0,
            field_mag=650.0, ref_field_mag=200.0,
            magnetic_disturbance=True, disturbance_reason="STRONG_DISTURBANCE",
        )
        self.assertEqual(sensors.compass_status(), "DISTURBED:STRONG_DISTURBANCE")
        state_dist = nav.NavigationState.from_readings(gps, sensors.compass(), 0.0, current_time=1000.0)
        self.assertIsNone(state_dist.true_heading)
        sol_dist = state_dist.to_destination(dest)
        self.assertEqual(sol_dist.status, nav.NavStatus.MISSING_HEADING)
        self.assertEqual(sol_dist.arrow_label, "MAG_DISTURBANCE")
        self.assertIsNone(sol_dist.turn_angle_deg)

    # ------------------------------------------------------------------
    # 3. Host <-> MCU Sync Across BridgeLink & C++ dial_motion.h
    # ------------------------------------------------------------------
    def test_host_to_mcu_target_sync_across_wraparound_and_sensor_diag_mode(self):
        cal = CompassCalibrator(self.cal_path)
        cal.offset_x, cal.offset_y, cal.scale_x, cal.scale_y = 0.0, 0.0, 1.0, 1.0
        cal.mounting_offset_deg = 0.0
        cal.ref_field_mag = 200.0
        cal.cal_status = "VERIFIED"
        cal.is_calibrated = True

        router = _CompassMockBridge()
        sensors = LiveSensors()
        endpoint = type("Endpoint", (), {"live_sensors": sensors})()
        link = BridgeLink(
            bridge_factory=lambda: router,
            calibrator=cal,
            sensor_only=True,
            ui_metrics=True,
            nav_lease_sync=True,
        )
        self.addCleanup(link.close)

        end = time.monotonic() + 3.0
        while not link.confirmed and time.monotonic() < end:
            link.update(endpoint)
            time.sleep(0.01)
        self.assertTrue(link.confirmed)

        # Rotate across 359 <-> 0 and verify MCU target_deg + shown_deg update dynamically (never frozen)
        observed_targets = []
        for ang in (350, 359, 1, 15, 90, 209):
            rad = math.radians(ang)
            t_ms = int(link.clock() * 1000) & 0xFFFFFFFF
            router.push_compass(200 * math.cos(rad), 200 * math.sin(rad), 0, t_ms=t_ms)
            link.update(endpoint)
            comp = sensors.compass()
            self.assertIsNotNone(comp)
            tgt = (0.0 - comp.magnetic_heading_deg + 360.0) % 360.0
            link.send_nav_lease(tgt, 2500)
            time.sleep(0.05)
            link.update(endpoint)
            observed_targets.append(router.target_deg)

        # Verify distinct updated targets track smoothly without sticking at 10 or -151
        self.assertGreaterEqual(len(set(round(x, 0) for x in observed_targets)), 5)
        self.assertAlmostEqual(router.shown_deg, observed_targets[-1], delta=2.0)

    def test_cpp_dial_motion_signed_wraparound_and_shortest_arc(self):
        code = r'''#include "dial_motion.h"
#include <cassert>
int main() {
  // Verify -151 == 209.0f and shortest arc never exceeds [-180, 180)
  assert(fabsf(dialNorm360(-151.0f) - 209.0f) < 0.001f);
  assert(fabsf(dialDifference(1.0f, 359.0f) - 2.0f) < 0.001f);
  assert(fabsf(dialDifference(359.0f, 1.0f) + 2.0f) < 0.001f);
  assert(fabsf(dialDifference(-151.0f, 209.0f)) < 0.001f);

  // Shortest-path convergence across 359 <-> 0
  float cur = 355.0f, tgt = 5.0f;
  for (int i = 0; i < 40; ++i) {
    cur = dialStep(tgt, cur, 32);
    assert(cur >= 0.0f && cur < 360.0f);
    assert(fabsf(dialDifference(tgt, cur)) <= 10.001f);
  }
  assert(fabsf(dialDifference(tgt, cur)) < 0.05f);
}'''
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "dial_test"
            subprocess.run(
                ["c++", "-std=c++17", "-Iunoq_sketch", "-x", "c++", "-", "-o", exe],
                input=code, text=True, check=True,
            )
            subprocess.run([exe], check=True)

    # ------------------------------------------------------------------
    # 4. Neon Horizon Renderer & Dirty-vs-Full Pixel Equivalence
    # ------------------------------------------------------------------
    def test_compass_and_navigation_dirty_vs_full_equivalence_and_bounds(self):
        ui = app.SURVIVEXApp(storage_path=str(self.tmp / "wps.json"), live_sensors=LiveSensors(), handheld=True)
        self.addCleanup(ui.close)
        ui.sim_lat, ui.sim_lon, ui.sim_has_fix = 46.7865, -121.7350, True
        ui.declination_deg = 0.0
        ui.waypoint_mgr.add_waypoint("Summit", 46.8523, -121.7603, activate=True)

        # A) Standalone Neon Horizon Compass (page=3): chunk limit, bounds, and delta-vs-full equivalence
        ui.handheld.go(app.Screen.STATUS)
        ui.handheld.page = 3
        enc = IncrementalEncoder("s6641c")
        fb = None
        for ang in (0.0, 45.0, 90.0, 180.0, 270.0, 359.0, 1.0):
            ui.sim_mag_heading = ang
            disp = TFTDisplay(handheld=True)
            ui.render(disp)
            self.assertLessEqual(len(disp.ops), MAX_CHUNKS)
            pkts = enc.frame(ui, now=int(1000 + ang * 10))
            full_px = _rasterize_ops_to_rgb565(disp.ops)
            if pkts is None:
                self.assertEqual(fb, full_px)
            else:
                mode = json.loads(pkts[0])["body"]["mode"]
                if mode == "FULL":
                    fb = _rasterize_ops_to_rgb565(disp.ops)
                else:
                    delta_ops = [json.loads(json.loads(p)["body"]["payload"]) for p in pkts[1:-1]]
                    # Apply delta ops onto existing fb (handling ['b', ...])
                    flat = []
                    for op in delta_ops:
                        flat.extend(op[1:] if op[0] == "b" else [op])
                    fb = _rasterize_ops_to_rgb565(flat, fb=fb)
                    self.assertEqual(fb, full_px, f"DELTA pixel mismatch at heading {ang}")
                enc.acknowledge(json.loads(pkts[0])["body"]["frame_id"])

        # Verify disturbed warning state also stays under MAX_CHUNKS and suppresses needle
        ui.sensor_mode = nav.SensorMode.LIVE_GNSS
        ui.live_sensors.compass_sample(
            45.0, True, time.time(),
            field_mag=650.0, ref_field_mag=200.0,
            magnetic_disturbance=True, disturbance_reason="STRONG_DISTURBANCE",
        )
        disp_d = TFTDisplay(handheld=True)
        ui.render(disp_d)
        self.assertLessEqual(len(disp_d.ops), MAX_CHUNKS)
        self.assertTrue(any("MAG DISTURB" in op[5] for op in disp_d.ops if op[0] == "t"))

        # B) NAVIGATION screen exact 81x81 dial backing & DELTA continuity across 359 <-> 0
        from wokwi.display_adapter import rgb565
        ui.sensor_mode = nav.SensorMode.SIMULATED
        ui.handheld.go(app.Screen.NAVIGATION)
        disp_n = TFTDisplay(handheld=True)
        ui.render(disp_n)
        self.assertLessEqual(len(disp_n.ops), MAX_CHUNKS)
        self.assertIn(["r", 120, 60, 81, 81, rgb565(theme.MIDNIGHT), None], disp_n.ops)

        enc_n = IncrementalEncoder("s6641n")
        enc_n.local_arrow = True
        ui.sim_mag_heading = 359.0
        fn1 = enc_n.frame(ui, now=2000)
        enc_n.acknowledge(json.loads(fn1[0])["body"]["frame_id"])
        ui.sim_mag_heading = 1.0
        fn2 = enc_n.frame(ui, now=2200)
        self.assertIsNotNone(fn2)
        self.assertEqual(json.loads(fn2[0])["body"]["mode"], "DELTA")


if __name__ == "__main__":
    unittest.main()
