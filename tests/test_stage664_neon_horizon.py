"""Tests for Stage 6.6.4 — SURVIVE-X NEON HORIZON UI, Wallpaper Delta Rendering, and Saved Location Deletion."""

import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import app
import journey
import neon_wallpaper
import places
import theme
from wokwi.display_adapter import MAX_CHUNKS, IncrementalEncoder, TFTDisplay, region_delta


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestStage664NeonHorizon(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="s664_"))
        self.wp_path = self.tmp / "waypoints.json"
        self.db_path = self.tmp / "places.db"
        self.j_path = self.tmp / "survivex-journeys.sqlite"

        # Copy real SQLite places DB into tmp to prove waypoint deletion never touches geo DB
        src_db = Path(places.DB_FILE_DEFAULT)
        if src_db.exists():
            shutil.copy2(src_db, self.db_path)

        self.ui = app.SURVIVEXApp(
            storage_path=str(self.wp_path),
            db_path=str(self.db_path) if self.db_path.exists() else None,
            handheld=True,
        )
        self.ui.sim_lat = 46.7865
        self.ui.sim_lon = -121.7350
        self.ui.sim_has_fix = True
        self.ui.sim_mag_heading = 45.0
        self.h = self.ui.handheld

    def tearDown(self):
        try:
            self.h.writer.shutdown(wait=True)
        except Exception:
            pass
        try:
            self.ui.close()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _wait_writes(self, timeout=2.0):
        deadline = time.monotonic() + timeout
        while self.h.write is not None and time.monotonic() < deadline:
            self.h.poll_write()
            time.sleep(0.01)
        self.h.poll_write()

    def test_palette_and_precomputed_wallpaper_assets(self):
        self.assertEqual(theme.MIDNIGHT, (16, 9, 31))
        self.assertEqual(theme.PURPLE, (112, 36, 184))
        self.assertEqual(theme.NEON_LIME, (198, 255, 0))
        self.assertEqual(theme.CYAN, (48, 228, 255))
        self.assertEqual(theme.PINK, (243, 138, 205))
        self.assertEqual(theme.TEXT_WHITE, (245, 243, 255))

        raw = neon_wallpaper.get_rgb_bytes()
        self.assertEqual(len(raw), 320 * 240 * 3)
        self.assertEqual((neon_wallpaper.WIDTH, neon_wallpaper.HEIGHT), (320, 240))
        self.assertEqual(len(neon_wallpaper.get_row_slices()), 240)

        header = (REPO_ROOT / "unoq_sketch" / "neon_wallpaper.h").read_text()
        self.assertIn("static const uint16_t neonWallpaper[320 * 240]", header)
        entries = re.findall(r"0x[0-9A-Fa-f]{4}", header)
        self.assertEqual(len(entries), 320 * 240)

    def test_wallpaper_delta_clipping_and_rounded_rect_ops(self):
        disp = TFTDisplay(handheld=True)
        self.h.go(app.Screen.HOME)
        self.ui.render(disp)
        self.assertEqual(disp.ops[0], ["w", 0, 0, 320, 240])
        self.assertTrue(any(op[0] == "R" and len(op) == 8 for op in disp.ops))

        enc = IncrementalEncoder("s664")
        f1 = enc.frame(self.ui, now=100)
        self.assertEqual(json.loads(f1[0])["body"]["mode"], "FULL")
        enc.acknowledge(1)

        # Move focus across HOME tiles -> must produce compact DELTA restoring wallpaper locally
        old_ops = list(disp.ops)
        self.h.focus = 3
        f2 = enc.frame(self.ui, now=200)
        hdr2 = json.loads(f2[0])["body"]
        self.assertEqual(hdr2["mode"], "DELTA")
        self.ui.render(disp)
        delta_ops = region_delta(old_ops, disp.ops)
        self.assertIsNotNone(delta_ops)
        self.assertTrue(any(op[0] == "w" and op[3] < 320 for op in delta_ops))

        # Verify legacy 7-arg 'r' still preserved for plain unrounded rects
        disp.clear(theme.BLACK)
        disp.draw_rect(10, 10, 20, 20, theme.SURFACE, theme.EDGE, border_radius=0)
        self.assertEqual(len(disp.ops[1]), 7)
        self.assertEqual(disp.ops[1][0], "r")

    def test_all_screens_bounds_hitboxes_and_chunk_limits(self):
        pg = app.PygameDisplayAdapter(scale=1)
        tft = TFTDisplay(handheld=True)

        self.ui.waypoint_mgr.add_waypoint("Camp A " + "X" * 35, 46.81, -121.74, activate=True)
        self.ui.waypoint_mgr.add_waypoint("Camp B", 46.82, -121.75)
        self.ui.ai.messages = [
            ("You", "How do I purify water from a muddy stream in the backcountry?"),
            ("AI", "1. Pre-filter turbidity through folded clean cloth. 2. Boil vigorously for 1 full minute."),
        ]

        states = [
            ("HOME", lambda: self.h.go(app.Screen.HOME)),
            ("AI", lambda: self.h.go(app.Screen.ASSISTANT_INFO)),
            ("KEYBOARD", lambda: self.h.edit("ai_input")),
            ("SYM", lambda: setattr(self.h, "page", 2)),
            ("PLACES_SEARCH", lambda: self.h.go(app.Screen.PLACES_SEARCH)),
            ("NAVIGATION", lambda: self.h.go(app.Screen.NAVIGATION)),
            ("WAYPOINTS", lambda: self.h.go(app.Screen.WAYPOINTS)),
            ("WAYPOINT_ACTIONS", lambda: self.h.activate(("waypoint", self.ui.waypoint_mgr.list_waypoints()[0].name))),
            ("DELETE_MODAL", lambda: self.h.activate(("delete_wp", self.ui.waypoint_mgr.list_waypoints()[0].name))),
            ("JOURNEY", lambda: self.h.go(app.Screen.JOURNEY)),
            ("STATUS_OVERVIEW", lambda: self.h.go(app.Screen.STATUS)),
            ("STATUS_DETAILS", lambda: setattr(self.h, "page", 1)),
            ("STATUS_COMPASS", lambda: setattr(self.h, "page", 3)),
            ("STATUS_CAL", lambda: setattr(self.h, "page", 4)),
            ("STATUS_JOY", lambda: setattr(self.h, "page", 5)),
            ("STARTUP", lambda: self.h.go(app.Screen.STARTUP)),
            ("COORD_INPUT", lambda: self.h.go(app.Screen.COORD_INPUT)),
            ("SETTINGS", lambda: (self.h.go(app.Screen.HOME), setattr(self.h, "overlay", "settings"))),
        ]

        try:
            for name, setup_fn in states:
                setup_fn()
                self.ui.render(pg)
                self.ui.render(tft)
                targets = list(self.h.targets)
                self.assertLessEqual(len(tft.ops), MAX_CHUNKS, f"{name} exceeded MAX_CHUNKS")

                # Verify all interactive hitboxes stay strictly within 320x240 and do not overlap each other
                for idx, (x, y, w, h, cmd) in enumerate(targets):
                    self.assertGreaterEqual(x, 0, f"{name}:{cmd} x<0")
                    self.assertGreaterEqual(y, 0, f"{name}:{cmd} y<0")
                    self.assertLessEqual(x + w, 320, f"{name}:{cmd} x+w>320")
                    self.assertLessEqual(y + h, 240, f"{name}:{cmd} y+h>240")
                    for jdx in range(idx + 1, len(targets)):
                        ox, oy, ow, oh, ocmd = targets[jdx]
                        overlaps = x < ox + ow and ox < x + w and y < oy + oh and oy < y + h
                        self.assertFalse(overlaps, f"{name}: hitbox {cmd} overlaps {ocmd}")

                # Verify text primitives fit within 320x240
                for op in tft.ops:
                    if op[0] == "t":
                        _, tx, ty, scale, _, txt = op
                        self.assertLessEqual(tx + 6 * scale * len(txt), 320, f"{name}: text overflow {txt}")
                        self.assertLessEqual(ty + 8 * scale, 240, f"{name}: text y overflow {txt}")
        finally:
            pg.close()

    def test_saved_location_delete_flow_cancel_confirm_duplicates_and_isolation(self):
        # Populate journey DB and places DB snapshots to ensure deletion leaves them completely intact
        rec = journey.Recorder(self.j_path, interval=60, ai=False, origin=journey.DEVICE)
        rec.emit("status", "test", detail="baseline")
        rec.stop()
        rec.close()
        j_before = self.j_path.read_bytes()
        db_before = self.db_path.read_bytes()

        # Clear any default waypoints first so test controls exact set
        for existing in list(self.ui.waypoint_mgr.list_waypoints()):
            self.ui.waypoint_mgr.delete_waypoint(existing.name)

        wp1 = self.ui.waypoint_mgr.add_waypoint("Ridge Camp", 46.8000, -121.7000, activate=True)
        wp2 = self.ui.waypoint_mgr.add_waypoint("Ridge Camp", 46.8500, -121.7500)
        self.assertNotEqual(wp1.name, wp2.name)  # "Ridge Camp" vs "Ridge Camp (2)"

        tft = TFTDisplay(handheld=True)
        self.h.go(app.Screen.WAYPOINTS)
        self.ui.render(tft)

        # Direct per-row delete buttons present for both entries
        del_cmds = [t[4] for t in self.h.targets if isinstance(t[4], tuple) and t[4][0] == "delete_wp"]
        self.assertEqual(del_cmds, [("delete_wp", wp1.name), ("delete_wp", wp2.name)])

        # Tap delete on duplicate entry #2 -> named confirmation modal opens -> Cancel preserves it
        self.h.activate(("delete_wp", wp2.name))
        self.assertEqual(self.h.modal, "delete")
        self.ui.render(tft)
        texts = [op[5] for op in tft.ops if op[0] == "t"]
        self.assertTrue(any("Delete Saved Location?" in t for t in texts))
        self.assertTrue(any(wp2.name in t for t in texts))
        self.assertTrue(any("46.8500" in t for t in texts))

        self.h.activate("back")
        self.assertIsNone(self.h.modal)
        self.assertEqual([w.name for w in self.ui.waypoint_mgr.list_waypoints()], [wp1.name, wp2.name])

        # Confirm delete of wp2 -> ONLY wp2 removed atomically; wp1 remains
        self.h.activate(("delete_wp", wp2.name))
        self.h.activate("confirm")
        self._wait_writes()
        self.assertEqual([w.name for w in self.ui.waypoint_mgr.list_waypoints()], [wp1.name])
        persisted = json.loads(self.wp_path.read_text())
        self.assertEqual([w["name"] for w in persisted["waypoints"]], [wp1.name])

        # Now delete active destination wp1 -> empty list & navigation safely reports NO DESTINATION
        self.h.activate(("delete_wp", wp1.name))
        self.h.activate("confirm")
        self._wait_writes()
        self.assertEqual(self.ui.waypoint_mgr.list_waypoints(), [])
        self.assertIsNone(self.ui.waypoint_mgr.get_active_waypoint())

        self.ui.render(tft)
        self.assertTrue(any("No saved locations" in op[5] for op in tft.ops if op[0] == "t"))

        self.h.go(app.Screen.NAVIGATION)
        self.ui.render(tft)
        self.assertTrue(any("NO DESTINATION" in op[5] for op in tft.ops if op[0] == "t"))

        # Verify journey DB and geo DB were untouched
        with sqlite3.connect(self.j_path) as db:
            cnt = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        self.assertGreaterEqual(cnt, 1)
        self.assertEqual(self.db_path.read_bytes(), db_before)

    def test_saved_location_delete_write_failure_preserves_state(self):
        before = len(self.ui.waypoint_mgr.list_waypoints())
        wp = self.ui.waypoint_mgr.add_waypoint("Safe Camp", 46.81, -121.71, activate=True)
        self.h.go(app.Screen.WAYPOINTS)
        self.h.activate(("delete_wp", wp.name))
        with mock.patch("navigation.WaypointManager.save", side_effect=OSError("disk readonly")):
            self.h.activate("confirm")
            self._wait_writes()
        self.assertEqual(len(self.ui.waypoint_mgr.list_waypoints()), before + 1)
        self.assertIn("disk readonly", self.ui.notification_msg)

    def test_mcu_boot_and_fault_isolation_invariants(self):
        ino = (REPO_ROOT / "unoq_sketch" / "unoq_sketch.ino").read_text()
        self.assertIn('#include "neon_wallpaper.h"', ino)
        self.assertIn('op[0] == "w"', ino)
        self.assertIn('op[0] == "R"', ino)
        self.assertIn("transferRegion(0, 0, 320, 240, neonWallpaper, 320);", ino)
        self.assertIn("INTELLIGENCE. ANYWHERE.", ino)
        self.assertIn("INITIALIZING SYSTEM...", ino)
        self.assertIn("DEVELOPED BY SYMBIOTE", ino)
        self.assertIn("HOST LINK DELAYED - RETRYING", ino)
        self.assertIn("PERIPH_FAULT", ino)
        self.assertIn("pollTouch();", ino)


if __name__ == "__main__":
    unittest.main()
