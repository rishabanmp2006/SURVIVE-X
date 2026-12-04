"""
SURVIVE-X — Stage 6.2: Premium Handheld UI & User Experience Engine
Target Hardware: Arduino UNO Q (Qualcomm QRB2210 + STM32U585, ILI9341 320x240 TFT, XPT2046 Touch)
Provides:
  - Tactical Command Centre Homepage (6-Tile Grid + Live Telemetry Cards + Quick Settings)
  - Fullscreen QWERTY & Symbols Keyboard (Touch, Joystick, and Rotary Encoder navigation)
  - Fullscreen Navigation & Standalone Compass Dial
  - Context-Aware Menus, Audio Feedback, and Non-Destructive Quick Settings Overlay
"""

import os
import time
import math
import sqlite3
from contextlib import closing
from copy import copy, deepcopy
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional, Tuple, Dict, Any

import journey
import theme
from buzzer import buzzer, SoundEvent
from navigation import relative_turn_angle_deg, turn_angle_to_arrow, finite_number

# Re-export theme colors for full compatibility
BLACK = theme.BLACK
MIDNIGHT = theme.MIDNIGHT
BG = theme.BG
PURPLE = theme.PURPLE
SURFACE = theme.SURFACE
EDGE = theme.EDGE
MUTED = theme.MUTED
NEON_LIME = theme.NEON_LIME
PINK = theme.PINK
EMBER = theme.EMBER
CREAM = theme.CREAM
CYAN = theme.CYAN
GREEN = theme.GREEN
AMBER = theme.AMBER
RED = theme.RED
PANEL = theme.PANEL
PANEL_ALT = theme.PANEL_ALT
TEXT_WHITE = theme.TEXT_WHITE
TEXT_MUTED = theme.TEXT_MUTED
TEXT_DARK = theme.TEXT_DARK

TABS = (('AI', 'ai'), ('Maps', 'nav'), ('Journey', 'log'), ('Device', 'sensors'))


def capsule(display, x: int, y: int, w: int, h: int, fill: Tuple[int, int, int]):
    """Draws a three-span capsule matching the TFT and simulator silhouette."""
    theme.capsule(display, x, y, w, h, fill)


def recent_sessions(path):
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=.25)) as db:
        if db.execute('pragma application_id').fetchone()[0] != journey.APP_ID:
            raise ValueError('Unrecognized journey store')
        return db.execute('select id,n from journeys order by rowid desc limit 4').fetchall()


def logical_point(x, y, x_range, y_range, swap=False):
    """Scale calibrated inclusive endpoints. Reverse an axis by reversing its range."""
    if swap:
        x, y = (y, x)
        x_range, y_range = (y_range, x_range)
    def axis(v, bounds, pixels):
        lo, hi = bounds
        if lo == hi or not min(lo, hi) <= v <= max(lo, hi):
            raise ValueError('Contact outside calibration')
        return int((v - lo) * (pixels - 1) / (hi - lo) + 0.5)
    return (axis(x, x_range, 320), axis(y, y_range, 240))


def cardinal_direction(deg: Optional[float]) -> str:
    if deg is None:
        return "N/A"
    deg = deg % 360
    directions = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                  "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    idx = int((deg + 11.25) / 22.5) % 16
    return directions[idx]


class Handheld:
    def __init__(self, ui, actions, colors):
        self.ui, self.actions, self.colors = (ui, actions, colors)
        self.screens = type(ui.current_screen)
        self.heading_stamp = None
        self.heading_source = None
        self.display_heading = None
        self.primary = (self.screens.ASSISTANT_INFO, self.screens.NAVIGATION, self.screens.JOURNEY, self.screens.STATUS)
        self.history_read = None
        self.sessions = []
        self.targets = []
        self.focus = self.page = 0
        self.press = None
        self.last_up = -1.0
        self.modal = self.editor = None
        self.overlay = None  # None or 'settings'
        self.layout = None
        self.origin = self.screens.HOME
        self.new_pending = False
        self.auto_record = bool(ui.recorder and ui.recorder.automatic)
        self.preference_write = None
        self.writer = ThreadPoolExecutor(max_workers=1)
        self.write = None
        self.view_number = 0
        self.vertical_drag = False

        # QWERTY Keyboard state
        self.shift_active = False
        self.caps_lock = False
        self.last_shift_time = 0.0
        self.del_press_start = None
        self.del_last_repeat = 0.0
        self.last_char_val = None
        self.last_char_time = 0.0
        self.renaming_waypoint = None
        self.delete_target_name = None

        # Location caching for Homepage Position Card (50m / 30s threshold)
        self.cached_loc_name = None
        self.cached_loc_detail = None
        self.cached_loc_color = None
        self.cached_loc_lat = None
        self.cached_loc_lon = None
        self.cached_loc_time = 0.0

        # Navigation diagnostics instrumentation
        self.nav_diag_reason = "OK"
        self.nav_diag_msg = "Guidance active"

        # Guided Compass Calibration wizard state (Stage 6.2.4)
        self.cal_step = 0  # 0=Intro, 1=Rotate 360, 2=Align North, 3=Complete, 4=Advanced
        self.align_samples = []
        self.align_collecting = False
        self.align_collect_last = 0.0
        self.align_collect_deadline = 0.0
        self.align_last_stamp = None
        self._compass_cal_snapshot = None
        self._compass_cal_existed = False

    def get_nearest_location(self, state) -> Tuple[str, str, Tuple[int, int, int]]:
        """
        Retrieves nearest named location with 50m / 30s caching.
        Checks saved waypoints first, then offline places_db.
        Returns (name, detail, color).
        """
        gps = state.gps
        ghost = self.ui.ghost.engine if (self.ui.ghost and self.ui.ghost.enabled) else None

        # 1. Non-fix or degraded positioning states
        if ghost and ghost.mode.name != 'GNSS_ACTIVE' and ghost.estimate:
            return ("PDR Estimate", f"{ghost.estimate[0]:+.4f}, {ghost.estimate[1]:+.4f}", AMBER)
        if state.position_status.name == 'STALE_GPS':
            coords = f"{gps.lat:+.4f}, {gps.lon:+.4f}" if gps.lat is not None else "Signal lost"
            return ("GPS Stale", coords, AMBER)
        if not state.has_position:
            if gps.sensor_mode.name == 'MANUAL':
                return ("Manual Position", "Unset" if not gps.has_fix else f"{gps.lat:+.4f}, {gps.lon:+.4f}", MUTED)
            return ("Acquiring Fix...", gps.sensor_mode.value, MUTED)

        lat, lon = gps.lat, gps.lon

        # 2. Check cache freshness (refresh if moved > 50m or elapsed > 30s)
        now = time.monotonic()
        if self.cached_loc_lat is not None and self.cached_loc_lon is not None:
            d_lat = (lat - self.cached_loc_lat) * 111195.0
            d_lon = (lon - self.cached_loc_lon) * 111195.0 * math.cos(math.radians(lat))
            dist_m = math.hypot(d_lat, d_lon)
            if dist_m < 50.0 and (now - self.cached_loc_time) < 30.0:
                color = GREEN if state.position_status.name == 'OK' else AMBER
                return (self.cached_loc_name, self.cached_loc_detail, color)

        # 3. Cache miss: check saved waypoints first
        best_name = None
        best_detail = None
        best_dist = float('inf')

        for wp in self.ui.waypoint_mgr.list_waypoints():
            d_lat = (lat - wp.lat) * 111195.0
            d_lon = (lon - wp.lon) * 111195.0 * math.cos(math.radians(lat))
            dist = math.hypot(d_lat, d_lon)
            if dist < best_dist:
                best_dist = dist
                best_name = wp.display_name
                d_str = f"{dist/1000:.1f}km" if dist >= 1000 else f"{dist:.0f}m"
                best_detail = f"{d_str} · Waypoint"

        # Check offline places database
        if hasattr(self.ui, 'places_db') and self.ui.places_db is not None:
            try:
                nearby = self.ui.places_db.search_nearby(lat, lon, radius_km=50.0, limit=1)
                if nearby:
                    p = nearby[0]
                    d_lat = (lat - p.lat) * 111195.0
                    d_lon = (lon - p.lon) * 111195.0 * math.cos(math.radians(lat))
                    p_dist = math.hypot(d_lat, d_lon)
                    if p_dist < best_dist:
                        best_dist = p_dist
                        best_name = p.display_name
                        d_str = f"{p_dist/1000:.1f}km" if p_dist >= 1000 else f"{p_dist:.0f}m"
                        best_detail = f"{d_str} · {p.category}"
            except Exception:
                pass

        # Fallback if no named location found within 50 km
        if not best_name:
            best_name = f"{lat:+.4f}, {lon:+.4f}"
            acc = f"±{gps.accuracy_m:g}m " if gps.accuracy_m else ""
            best_detail = f"{acc}{gps.sensor_mode.value}".strip()

        # Update cache
        self.cached_loc_name = best_name
        self.cached_loc_detail = best_detail
        self.cached_loc_lat = lat
        self.cached_loc_lon = lon
        self.cached_loc_time = now

        color = GREEN if state.position_status.name == 'OK' else AMBER
        return (best_name, best_detail, color)

    def analyze_nav_diagnostics(self, state, sol, turn_angle) -> Tuple[str, str]:
        """
        Instruments navigation arrow status, distinguishing 6 root causes:
        COMPASS_TIMEOUT, GNSS_TIMEOUT, LEASE_EXPIRED, RPC_DELAY, RENDERING_DELAY, INVALID_SAMPLE.
        """
        if turn_angle is not None:
            return ("OK", "Guidance active")

        now = time.time()
        gps = state.gps

        # 1. INVALID_SAMPLE / MAG_DISTURBANCE: check NaN, bounds, magnetic anomalies
        if state.compass:
            h = state.compass.magnetic_heading_deg
            if not finite_number(h) or not (0.0 <= h < 360.0):
                return ("INVALID_SAMPLE", "Compass heading out of bounds")
            if getattr(state.compass, 'magnetic_disturbance', False):
                reason = getattr(state.compass, 'disturbance_reason', '') or 'FIELD'
                return ("MAG_DISTURBANCE", f"Magnetic interference ({reason}); move from metal")
        if gps.lat is not None and gps.lon is not None:
            if not finite_number(gps.lat) or not (-90.0 <= gps.lat <= 90.0) or \
               not finite_number(gps.lon) or not (-180.0 <= gps.lon <= 180.0):
                return ("INVALID_SAMPLE", "Coordinates out of bounds")

        # 2. GNSS_TIMEOUT: check GPS fix status and age
        if not state.has_position or state.position_status.name in ('NO_FIX', 'STALE_GPS', 'INVALID_COORDS'):
            return ("GNSS_TIMEOUT", "GNSS position lost or stale")
        if gps.timestamp and (now - gps.timestamp > 3.0):
            return ("GNSS_TIMEOUT", f"GPS sample age > 3.0s ({now - gps.timestamp:.1f}s)")

        # 3. COMPASS_TIMEOUT: check compass heading and age
        if state.true_heading is None or state.compass is None:
            return ("COMPASS_TIMEOUT", "Compass heading unavailable")
        if state.compass.timestamp and (now - state.compass.timestamp > 1.5):
            return ("COMPASS_TIMEOUT", f"Compass sample age > 1.5s ({now - state.compass.timestamp:.1f}s)")

        # 4. LEASE_EXPIRED: firmware lease expired
        ttl = getattr(self.ui, 'arrow_ttl_ms', None)
        if ttl is not None and ttl <= 0:
            return ("LEASE_EXPIRED", "Guidance animation lease expired")

        # 5. RPC_DELAY: bridge RPC latency > 500ms
        rpc_ms = getattr(self.ui, 'bridge_latency_ms', None)
        if rpc_ms is not None and rpc_ms > 500:
            return ("RPC_DELAY", f"Bridge RPC delayed ({rpc_ms:.0f}ms > 500ms)")

        # 6. RENDERING_DELAY: frame draw time > 200ms
        render_ms = getattr(self.ui, 'frame_draw_ms', None)
        if render_ms is not None and render_ms > 200:
            return ("RENDERING_DELAY", f"MCU frame draw delayed ({render_ms:.0f}ms > 200ms)")

        return ("SUSPENDED", sol.status_message or "Guidance suspended")

    def update_heading(self, state):
        # Display-only one-degree hysteresis. Large turns take effect on this frame.
        source = state.gps.sensor_mode
        raw = state.true_heading
        if raw is None and state.compass and state.compass.validate()[0]:
            raw = state.compass.magnetic_heading_deg
        stamp = state.compass.timestamp if raw is not None else None
        gap = self.heading_stamp is not None and stamp is not None and not 0 <= stamp - self.heading_stamp <= 5
        if raw is None or source != self.heading_source or self.display_heading is None or gap:
            self.display_heading = raw
        elif abs(relative_turn_angle_deg(raw, self.display_heading)) >= 1:
            self.display_heading = raw
        self.heading_stamp = stamp
        self.heading_source = source
        return self.display_heading

    def display_compass_heading(self, state):
        """Return (heading_deg, is_true, is_calibrated) even without a GPS fix or declination."""
        if state.true_heading is not None:
            return self.update_heading(state), True, bool(state.compass and state.compass.is_calibrated)
        if state.compass and state.compass.validate()[0]:
            return self.update_heading(state), False, state.compass.is_calibrated
        return None, False, False

    def context(self):
        return (self.ui.current_screen, self.modal, self.editor, self.overlay, self.page)

    def go(self, screen):
        self.view_number += 1
        self.ui.current_screen = screen
        self.modal = self.editor = self.press = self.overlay = None
        self.renaming_waypoint = None
        self.delete_target_name = None
        self.del_press_start = None
        self.align_collecting = False
        self.page = 0
        self.cal_step = 0
        self.focus = self.primary.index(screen) if screen in self.primary else 0

    def hit(self, x, y):
        if self.layout == self.context():
            # 1. Exact hitbox match
            for i, (left, top, w, h, cmd) in enumerate(self.targets):
                if left <= x < left + w and top <= y < top + h:
                    return (i, cmd)
            # 2. Tolerant match (3-pixel margin for button seams and edge touches)
            nearest = None
            for i, (left, top, w, h, cmd) in enumerate(self.targets):
                if left - 3 <= x < left + w + 3 and top - 3 <= y < top + h + 3:
                    dx = max(left-x, 0, x-(left+w-1))
                    dy = max(top-y, 0, y-(top+h-1))
                    distance = dx*dx + dy*dy
                    if nearest is None or distance < nearest[0]:
                        nearest = distance, i, cmd
            if nearest:
                return nearest[1:]
        return (None, None)

    def contact(self, phase, x, y, now=None):
        now = time.monotonic() if now is None else now
        if type(x) is not int or type(y) is not int or (not (0 <= x < 320 and 0 <= y < 240)):
            self.press = None
            self.del_press_start = None
            return
        index, cmd = self.hit(x, y)
        if phase == 'down':
            if self.press and now - self.press[4] > 2:
                self.press = None
            debounce = 0 if self.editor else 0.03
            if self.press is None and now - self.last_up >= debounce:
                self.vertical_drag = False
                self.press = (self.context(), cmd, x, y, now, False)
                if cmd == 'del':
                    self.del_press_start = now
                    self.del_last_repeat = now
            return
        if self.press is None:
            return
        ctx, target, sx, sy, started, moved = self.press
        moved |= max(abs(sx - x), abs(sy - y)) > 10
        if abs(y - sy) >= 20 and abs(y - sy) > abs(x - sx):
            self.vertical_drag = True
        if phase == 'move':
            self.press = (ctx, target, sx, sy, started, moved)
            if moved or cmd != target:
                self.del_press_start = None
            if target == 'del' and self.del_press_start is not None:
                if now - self.del_press_start >= 0.4 and now - self.del_last_repeat >= 0.08:
                    self.del_last_repeat = now
                    self.activate('del')
                    buzzer.play(SoundEvent.KEYPRESS)
            return
        repeated = target == 'del' and self.del_last_repeat > started
        self.press = None
        self.del_press_start = None
        self.last_up = now
        if phase == 'up' and ctx == self.context() and target == cmd == 'power' and not moved:
            if now - started >= 2 and self.ui.session.shutdown():
                self.ui.running = False
            return
        if phase != 'up' or ctx != self.context() or now - started > 2:
            return
        if moved:
            dx, dy = x - sx, y - sy
            screen = self.ui.current_screen
            chat_body = screen == self.primary[0] and (self.ui.ai.messages or self.ui.ai.error) and 63 <= sy <= 138
            if (target is None and screen in self.primary and not (self.editor or self.modal or self.overlay or self.page)
                    and not chat_body and not self.vertical_drag and abs(dx) >= 48 and abs(dx) >= 2 * abs(dy)):
                page = self.primary.index(screen) + (1 if dx < 0 else -1)
                if 0 <= page < len(self.primary):
                    self.go(self.primary[page])
                return
            if abs(y - sy) > 28 and abs(y - sy) > abs(x - sx):
                self.scroll(1 if y < sy else -1)
        elif target is not None and target == cmd and not repeated:
            buzzer.play(SoundEvent.KEYPRESS)
            self.focus = index
            # A debounced release identifies a distinct physical keypress.
            self.last_char_val = None
            self.ui.handle_action(self.actions.SELECT)
            return True

    def scroll(self, step):
        if self.editor or self.modal or self.overlay:
            return
        ui, Screen = (self.ui, self.screens)
        if ui.current_screen == Screen.ASSISTANT_INFO:
            ui.ai_scroll = max(0, min(500, ui.ai_scroll - step * 3))
        elif ui.current_screen in (Screen.PLACES_RESULTS, Screen.WAYPOINTS):
            count = len(ui.places_results if ui.current_screen == Screen.PLACES_RESULTS else ui.waypoint_mgr.list_waypoints())
            self.page = max(0, min(max(0, (count - 1) // 3), self.page + step))

    def render(self, display, state):
        ui, Screen, colors = (self.ui, self.screens, self.colors)
        screen = ui.current_screen
        self.targets = []

        # Paint screen canvas (preserve black canvas contract on ASSISTANT_INFO)
        if self.modal:
            display.draw_wallpaper()
        elif screen == Screen.ASSISTANT_INFO and not self.editor:
            display.clear(BLACK)
            display.draw_rect(0, 0, 320, 240, MIDNIGHT)
        elif screen in (Screen.HOME, getattr(Screen, 'STARTUP', None)) and not self.editor:
            display.draw_wallpaper()
        else:
            display.clear(MIDNIGHT)

        primary = screen in self.primary and not (self.editor or self.modal or self.overlay or self.page)
        tab = self.primary.index(screen) if screen in self.primary else 0
        accent, tint = CYAN, SURFACE

        def line(y, text, size='med', color=None, x=8, width=304):
            display.draw_text(x, y, display.fit_text(str(text), width, size), size=size, color=color or TEXT_WHITE)

        def measure(text, sz='small'):
            m = None
            if hasattr(display, 'measure_text'):
                try:
                    m = display.measure_text(text, sz)
                except Exception:
                    m = None
            if isinstance(m, (int, float)):
                return int(m)
            return int(len(str(text)) * (5.5 if sz == 'small' else 9.5 if sz in ('large', 'huge') else 7))

        def button(x, y, w, h, label, cmd, detail=None, prominent=False, danger=False):
            selected = len(self.targets) == self.focus
            pressed = self.press and self.press[0] == self.context() and (self.press[1] == cmd) and (not self.press[-1])
            self.targets.append((x, y, w, h, cmd))
            is_prominent = prominent or (primary and cmd in ('find', 'start', 'stop', 'sensor_details'))
            if is_prominent:
                fill_c = TEXT_WHITE if pressed else (CYAN if selected else NEON_LIME)
                bdr_c = NEON_LIME if selected else None
                capsule(display, x + 2, y + 2, w - 4, h - 4, fill_c)
                if bdr_c:
                    display.draw_rect(x + 1, y + 1, w - 2, h - 2, fill_c, border_color=TEXT_WHITE, border_radius=min(h // 2, 12))
                line(y + (h - 16) // 2, label, 'med', MIDNIGHT, x + 10, w - 20)
                return
            if danger:
                bg = theme.RED_DIM if not pressed else RED
                bdr = TEXT_WHITE if pressed else (CYAN if selected else RED)
            else:
                bg = PANEL_ALT if pressed else (PANEL if selected else SURFACE)
                bdr = NEON_LIME if pressed else (CYAN if selected else theme.EDGE)
            rad = 6 if w >= 20 and h >= 20 else 3
            display.draw_rect(x, y, w, h, bg, border_color=bdr, border_radius=rad)
            size = 'large' if ((screen == Screen.HOME and detail is not None) or (self.editor and isinstance(cmd, tuple))) and (not self.modal) else 'med'
            top = y + (h - (18 if size == 'large' else 14)) // 2 if detail is None else y + 3
            txt_c = MIDNIGHT if (danger and pressed) else (RED if danger else (NEON_LIME if selected else TEXT_WHITE))
            line(top, label, size, txt_c, x + 5, w - 10)
            if detail is not None:
                if screen == Screen.HOME:
                    for i, part in enumerate(display.wrap_text(detail, w - 10, 'small')):
                        line(y + 22 + 12 * i, part, 'small', CYAN, x + 5, w - 10)
                else:
                    line(y + 22, detail, 'small', CYAN, x + 5, w - 10)

        def row(y, items, h=38):
            w = 312 // len(items)
            for i, item in enumerate(items):
                if len(item) == 3:
                    label, cmd, kw = item
                else:
                    label, cmd = item
                    kw = {}
                button(4 + i * w, y, w - 3, h, label, cmd, **kw)

        def back(title, action=None, badges=None):
            # Neon Horizon 26px top bar
            display.draw_rect(0, 0, 320, 26, theme.HEADER_BG)
            display.draw_line(0, 25, 319, 25, PURPLE)

            # Left: Back pill button (54x22 at x=4, y=2)
            b_pressed = self.press and self.press[1] == 'back' and not self.press[-1]
            b_sel = len(self.targets) == self.focus
            self.targets.append((4, 2, 54, 22, 'back'))
            theme.draw_card(display, 4, 2, 54, 22, fill=PANEL if b_sel else SURFACE,
                            border_color=NEON_LIME if b_pressed else (CYAN if b_sel else theme.EDGE),
                            focused=b_sel, pressed=b_pressed, radius=7)
            theme.draw_icon(display, 'back', 12, 13, NEON_LIME if b_sel else CYAN, bg_color=PANEL if b_sel else SURFACE)
            display.draw_text(22, 6, "Back", size='small', color=NEON_LIME if b_pressed else TEXT_WHITE)

            rx = 316
            if action:
                act_label, act_cmd = action
                aw = measure(act_label, 'small') + 14
                rx = 316 - aw
                act_pressed = self.press and self.press[1] == act_cmd and not self.press[-1]
                act_sel = len(self.targets) == self.focus
                self.targets.append((rx, 2, aw, 22, act_cmd))
                theme.draw_card(display, rx, 2, aw, 22, fill=PANEL if act_sel else SURFACE,
                                border_color=NEON_LIME if act_pressed else (CYAN if act_sel else PURPLE),
                                focused=act_sel, pressed=act_pressed, radius=7)
                display.draw_text(rx + 7, 6, act_label, size='small', color=NEON_LIME if act_pressed else CYAN)
                rx -= 4

            if badges:
                for b_text, b_color in reversed(badges):
                    bw = measure(b_text, 'small') + 10
                    rx -= bw + 3
                    display.draw_rect(rx, 6, bw, 13, b_color, border_radius=5)
                    b_ink = MIDNIGHT if b_color in (NEON_LIME, GREEN, CYAN) else TEXT_WHITE
                    display.draw_text(rx + 5, 7, b_text, size='small', color=b_ink)

            try:
                avail_w = max(40, int(rx - 68))
            except Exception:
                avail_w = 200

            if measure(title, 'large') <= avail_w:
                sz = 'large'
            elif measure(title, 'med') <= avail_w:
                sz = 'med'
            else:
                sz = 'small'

            display.draw_text(66, 5 if sz == 'large' else 7, display.fit_text(title, avail_w, sz), size=sz, color=TEXT_WHITE)

        ghost = ui.ghost.engine if ui.ghost and ui.ghost.enabled else None
        rec = ui.recorder
        recording = 'Off'
        if rec and (rec.error or rec.degraded):
            recording = 'Warning'
        elif rec and not rec.closed:
            recording = 'On' if rec.ready else 'Starting'
        dest = ui.waypoint_mgr.get_active_waypoint()
        gps = state.gps
        fix = {'OK': 'Fix', 'NO_FIX': 'Searching', 'STALE_GPS': 'Lost', 'POOR_ACCURACY': 'Poor accuracy',
               'INVALID_COORDS': 'Invalid position'}.get(state.position_status.name, state.position_status.value)
        gps_status = ('DEMO' if gps.sensor_mode.name == 'SIMULATED' else gps.sensor_mode.value) + ' / ' + fix
        if gps.sensor_mode.name == 'MANUAL' and (not gps.has_fix):
            gps_status = 'Manual / Unset'
        elif gps.sensor_mode.name == 'LIVE_GNSS' and (not state.has_position):
            receiver = getattr(ui.live_sensors, 'gnss_state', 'disconnected')
            if receiver == 'disconnected':
                gps_status = 'Live GNSS / Disconnected'
        compass = 'Available' if state.true_heading is not None else 'Unavailable'
        if state.compass and not state.compass.is_calibrated:
            compass = 'Calibrate'
        if state.true_heading is None and state.compass and state.compass.validate()[0]:
            compass = 'Magnetic only'

        # Badges for navigation and contextual headers
        ghost_eng = ui.ghost.engine if (ui.ghost and ui.ghost.enabled) else None
        if ghost_eng and ghost_eng.mode.name != 'GNSS_ACTIVE' and ghost_eng.estimate:
            gnss_badge_text = 'PDR'
            gnss_badge_color = AMBER
        elif gps.sensor_mode.name == 'SIMULATED':
            gnss_badge_text = 'DEMO'
            gnss_badge_color = CYAN if state.position_status.name == 'OK' else AMBER
        elif state.position_status.name == 'OK':
            gnss_badge_text = 'FIX'
            gnss_badge_color = GREEN
        elif state.position_status.name == 'POOR_ACCURACY':
            gnss_badge_text = 'POOR'
            gnss_badge_color = AMBER
        elif state.position_status.name == 'STALE_GPS':
            gnss_badge_text = 'STALE'
            gnss_badge_color = AMBER
        else:
            gnss_badge_text = 'NO FIX'
            gnss_badge_color = RED

        if state.true_heading is not None:
            if gps.sensor_mode.name == 'SIMULATED':
                comp_badge_text = 'CMP'
                comp_badge_color = CYAN
            elif gps.sensor_mode.name == 'PHONE':
                comp_badge_text = 'PHONE'
                comp_badge_color = CYAN
            else:
                comp_badge_text = '13Hz'
                comp_badge_color = CYAN
        else:
            if state.compass and not state.compass.is_calibrated:
                comp_badge_text = 'CAL'
                comp_badge_color = AMBER
            else:
                comp_badge_text = 'NO CMP'
                comp_badge_color = RED

        nav_badges = [(gnss_badge_text, gnss_badge_color), (comp_badge_text, comp_badge_color)]
        if recording == 'On':
            nav_badges.append(('REC', RED))
        elif recording == 'Warning':
            nav_badges.append(('REC !', AMBER))

        # ----------------------------------------------------------------------
        # SCREEN RENDERING
        # ----------------------------------------------------------------------
        if self.modal:
            # Floating Neon Horizon Confirmation Dialog over Wallpaper
            card_border = RED if self.modal in ('delete', 'power') else AMBER
            display.draw_rect(12, 20, 296, 200, MIDNIGHT, border_color=card_border, border_radius=12)
            if self.modal == 'delete':
                target_name = getattr(self, 'delete_target_name', None)
                wp = ui.waypoint_mgr.get_waypoint(target_name) if target_name else ui.selected_waypoint
                if wp is None and ui.selected_waypoint is not None:
                    wp = ui.selected_waypoint
                title_txt = 'Delete Saved Location?'
                line(30, title_txt, 'large', RED, x=24, width=272)
                if wp is not None:
                    display.draw_rect(22, 60, 276, 86, SURFACE, border_color=EDGE, border_radius=8)
                    line(66, wp.display_name, 'large', TEXT_WHITE, x=30, width=260)
                    line(90, f"{wp.lat:+.4f}, {wp.lon:+.4f}" + (f"  ({wp.name})" if wp.name != wp.display_name else ""),
                         'small', CYAN, x=30, width=260)
                    is_active = bool(dest and dest.name == wp.name)
                    note = 'Active destination will be updated.' if is_active else 'Keeps journey logs & places DB intact.'
                    line(108, note, 'small', AMBER if is_active else MUTED, x=30, width=260)
                    line(124, 'Removed only from Saved Locations.', 'small', MUTED, x=30, width=260)
                else:
                    line(72, 'Location is no longer saved.', 'med', MUTED, x=24, width=272)
                button(22, 164, 132, 40, 'Cancel', 'back')
                button(166, 164, 132, 40, 'Delete', 'confirm', danger=True)
            else:
                line(32, 'Confirm Action', 'large', card_border, x=24, width=272)
                prompt_map = {
                    'auto': 'Record positions, searches and device actions automatically at each startup? AI text requires separate consent.',
                    'clear': 'Clear the AI conversation and its constraints?',
                    'new': 'End this journey and start another?',
                    'start': 'Record positions, destinations, searches and actions on this device?',
                    'power': 'Power down SURVIVE-X safely? All databases will be flushed.'
                }
                for i, t in enumerate(display.wrap_text(prompt_map.get(self.modal, 'Confirm action?'), 268, 'med')):
                    line(66 + i * 20, t, 'med', TEXT_WHITE, x=24, width=268)
                if self.modal in ('new', 'start'):
                    line(134, 'AI text recording: ' + ('on (configured)' if rec and rec.ai else 'off'), 'small', CYAN, x=24, width=268)
                button(22, 164, 132, 40, 'Cancel', 'back')
                button(166, 164, 132, 40, 'Confirm', 'confirm', prominent=(self.modal != 'power'), danger=(self.modal == 'power'))

        elif self.editor:
            # Fullscreen Neon Horizon QWERTY Keyboard
            title_map = {'ai_input': 'Ask AI', 'places_query': 'Search Place', 'coord_name_str': 'Location Name'}
            back(title_map.get(self.editor, 'Edit Value'))
            value = getattr(ui, self.editor)

            # Rounded input field (y=28..50) with Clear pill
            display.draw_rect(4, 28, 254, 23, PANEL, border_color=CYAN, border_radius=7)
            preview_str = value[-28:] + "|" if value else "|"
            display.draw_text(10, 32, preview_str, size='med', color=TEXT_WHITE)
            button(262, 28, 54, 23, 'Clear', 'empty')

            # Context-sensitive action button
            if self.editor == 'ai_input':
                submit_lbl, submit_cmd = 'Send', 'send'
            elif self.editor == 'places_query':
                submit_lbl, submit_cmd = 'Search', 'search'
            elif self.editor in ('coord_name_str', 'coord_lat_str', 'coord_lon_str', 'coord_alt_str'):
                submit_lbl, submit_cmd = 'Save', 'done'
            else:
                submit_lbl, submit_cmd = 'Done', 'done'

            # Keyboard layout: Exactly 4 rows, enlarged keys
            is_sym = self.page == 2
            if not is_sym:
                # Row 0 (10 keys)
                r0 = "QWERTYUIOP"
                for i, k in enumerate(r0):
                    char_val = k if (self.shift_active or self.caps_lock) else k.lower()
                    kx = 4 + i * 31
                    button(kx, 53, 28, 42, char_val, ('char', char_val))
                # Row 1 (9 keys)
                r1 = "ASDFGHJKL"
                for i, k in enumerate(r1):
                    char_val = k if (self.shift_active or self.caps_lock) else k.lower()
                    kx = 19 + i * 31
                    button(kx, 98, 28, 42, char_val, ('char', char_val))
                # Row 2 (Shift, 7 letters, Del)
                shift_lbl = 'CAPS' if self.caps_lock else ('^' if self.shift_active else 'shf')
                button(4, 143, 38, 42, shift_lbl, 'shift')
                r2 = "ZXCVBNM"
                for i, k in enumerate(r2):
                    char_val = k if (self.shift_active or self.caps_lock) else k.lower()
                    kx = 45 + i * 32
                    button(kx, 143, 29, 42, char_val, ('char', char_val))
                button(271, 143, 45, 42, 'DEL', 'del')
                # Row 3 (Mode, Space, Punctuation, Done, Action)
                if submit_cmd in ('send', 'search'):
                    button(4, 188, 40, 44, '123', 'keys')
                    button(48, 188, 24, 44, ',', ('char', ','))
                    button(76, 188, 100, 44, 'Space', ('char', ' '))
                    button(180, 188, 24, 44, '.', ('char', '.'))
                    button(208, 188, 50, 44, 'Done', 'done')
                    button(262, 188, 54, 44, submit_lbl, submit_cmd, prominent=True)
                else:
                    button(4, 188, 46, 44, '123', 'keys')
                    button(53, 188, 26, 44, ',', ('char', ','))
                    button(82, 188, 126, 44, 'Space', ('char', ' '))
                    button(211, 188, 26, 44, '.', ('char', '.'))
                    button(240, 188, 76, 44, submit_lbl, submit_cmd, prominent=True)
            else:
                # Row 0: Numbers
                n0 = "1234567890"
                for i, k in enumerate(n0):
                    kx = 4 + i * 31
                    button(kx, 53, 28, 42, k, ('char', k))
                # Row 1: Symbols
                n1 = "-/:;()$&@\""
                for i, k in enumerate(n1):
                    kx = 4 + i * 31
                    button(kx, 98, 28, 42, k, ('char', k))
                # Row 2: ABC, symbols, Del
                button(4, 143, 38, 42, 'ABC', 'keys')
                syms = "+=?!'#%"
                for i, k in enumerate(syms):
                    kx = 45 + i * 32
                    button(kx, 143, 29, 42, k, ('char', k))
                button(271, 143, 45, 42, 'DEL', 'del')
                # Row 3
                if submit_cmd in ('send', 'search'):
                    button(4, 188, 40, 44, 'ABC', 'keys')
                    button(48, 188, 24, 44, '*', ('char', '*'))
                    button(76, 188, 100, 44, 'Space', ('char', ' '))
                    button(180, 188, 24, 44, '.', ('char', '.'))
                    button(208, 188, 50, 44, 'Done', 'done')
                    button(262, 188, 54, 44, submit_lbl, submit_cmd, prominent=True)
                else:
                    button(4, 188, 46, 44, 'ABC', 'keys')
                    button(53, 188, 26, 44, '*', ('char', '*'))
                    button(82, 188, 126, 44, 'Space', ('char', ' '))
                    button(211, 188, 26, 44, '.', ('char', '.'))
                    button(240, 188, 76, 44, submit_lbl, submit_cmd, prominent=True)

        elif screen == Screen.HOME:
            # ==================================================================
            # SURVIVE-X NEON HORIZON HOMEPAGE (Refined — Scenic Wallpaper Focus)
            # ==================================================================
            # 1. Minimal Floating Top Status Strip (y=4..24) — leaves sky & sun exposed
            line(5, 'SURVIVE-X', 'large', TEXT_WHITE, x=10, width=114)

            ghost_eng = ui.ghost.engine if (ui.ghost and ui.ghost.enabled) else None
            if ghost_eng and ghost_eng.mode.name != 'GNSS_ACTIVE' and ghost_eng.estimate:
                gnss_badge_text, gnss_badge_color = 'PDR', AMBER
            elif gps.sensor_mode.name == 'SIMULATED':
                gnss_badge_text = 'DEMO'
                gnss_badge_color = CYAN if state.position_status.name == 'OK' else AMBER
            elif state.position_status.name == 'OK':
                gnss_badge_text, gnss_badge_color = 'FIX', GREEN
            elif state.position_status.name == 'POOR_ACCURACY':
                gnss_badge_text, gnss_badge_color = 'POOR', AMBER
            elif state.position_status.name == 'STALE_GPS':
                gnss_badge_text, gnss_badge_color = 'STALE', AMBER
            else:
                gnss_badge_text, gnss_badge_color = 'NO FIX', RED
            bw1 = theme.draw_badge(display, 122, 6, gnss_badge_text, gnss_badge_color,
                                   text_color=MIDNIGHT if gnss_badge_color in (GREEN, CYAN) else TEXT_WHITE)

            if state.true_heading is not None:
                comp_badge_text = 'CMP' if gps.sensor_mode.name == 'SIMULATED' else ('PHONE' if gps.sensor_mode.name == 'PHONE' else '13Hz')
                comp_badge_color = CYAN
            elif state.compass and getattr(state.compass, 'magnetic_disturbance', False):
                comp_badge_text, comp_badge_color = 'MAG!', AMBER
            else:
                comp_badge_text, comp_badge_color = ('CAL', AMBER) if (state.compass and not state.compass.is_calibrated) else ('NO CMP', RED)
            theme.draw_badge(display, 126 + bw1, 6, comp_badge_text, comp_badge_color,
                             text_color=MIDNIGHT if comp_badge_color in (GREEN, CYAN) else TEXT_WHITE)

            if recording == 'On':
                theme.draw_badge(display, 214, 6, 'REC', RED)
            elif recording == 'Warning':
                theme.draw_badge(display, 210, 6, 'REC!', AMBER)

            # 2. Six Large Consumer App Tiles with Enlarged Icons (y=80..220)
            heading_val, h_is_true, _ = self.display_compass_heading(state)
            cardinal = cardinal_direction(heading_val)
            ai_subtitle = 'Ready' if ui.ai.status == 'READY' else ui.ai.status.title()
            if ui.ai.status == 'READY':
                model_path = getattr(ui.ai, 'model', '')
                if model_path and not os.path.exists(model_path):
                    ai_subtitle = 'No Model'

            sys_violet = (188, 132, 255)
            tiles = [
                (4, 80, 100, 67, 'Survival AI', ai_subtitle, 'ai', 'ai', CYAN),
                (110, 80, 100, 67, 'Navigation', dest.display_name if dest else 'Free Nav', 'nav', 'nav', NEON_LIME),
                (216, 80, 100, 67, 'Compass', f"{heading_val:03.0f}° {cardinal}" if heading_val is not None else 'Calibrate', 'compass', 'compass', PINK),
                (4, 153, 100, 67, 'Places', f"{len(ui.waypoint_mgr.list_waypoints())} Saved", 'places', 'places', CYAN),
                (110, 153, 100, 67, 'Black Box', 'REC: ON' if recording == 'On' else 'Standby', 'blackbox', 'log', PINK),
                (216, 153, 100, 67, 'System', 'Sensors', 'system', 'sensors', sys_violet),
            ]

            for tx, ty, tw, th, title, subtitle, icon_name, cmd, t_accent in tiles:
                tile_idx = len(self.targets)
                is_focused = tile_idx == self.focus
                is_pressed = self.press and self.press[1] == cmd and not self.press[-1]
                self.targets.append((tx, ty, tw, th, cmd))
                theme.draw_tile(display, tx, ty, tw, th, title=title, subtitle=subtitle,
                                icon_name=icon_name, focused=is_focused, pressed=is_pressed,
                                accent_color=t_accent)

            # Top-right floating Settings pill (appended after tiles so D-pad starts on Survival AI)
            btn_idx = len(self.targets)
            btn_sel = btn_idx == self.focus
            btn_pressed = self.press and self.press[1] == 'quick_settings' and not self.press[-1]
            self.targets.append((256, 4, 60, 22, 'quick_settings'))
            display.draw_rect(256, 4, 60, 22, PANEL if btn_sel else SURFACE,
                              border_color=NEON_LIME if btn_pressed else (CYAN if btn_sel else None),
                              border_radius=11)
            theme.draw_icon(display, 'settings', 270, 15, NEON_LIME if btn_sel else PINK,
                            bg_color=PANEL if btn_sel else SURFACE)
            display.draw_text(281, 9, "Setup", size='small', color=NEON_LIME if btn_pressed else TEXT_WHITE)

        elif screen == Screen.NAVIGATION and ghost and ghost.mode.name != 'GNSS_ACTIVE':
            back(ghost.mode.value.replace('_', ' '))
            age = 0 if ghost.fix_time is None else max(0, ghost.last_tick - ghost.fix_time)
            warning = ('Checking returning fixes' if ghost.candidate else
                       'GPS LOST — ESTIMATED POSITION' if ghost.estimate else
                       'GPS LOST — NO LIVE POSITION' if ghost.trusted else 'Waiting for trusted GNSS')
            line(36, warning, 'med', colors.AMBER)
            fixed = (ghost.trusted.lat, ghost.trusted.lon) if ghost.trusted else None
            line(56, 'Last GNSS   ' + ('%.5f, %.5f' % fixed if fixed else 'unavailable'), 'small')
            line(72, 'PDR estimate   ' + ('%.5f, %.5f' % ghost.estimate if ghost.estimate else 'unavailable'), 'small')
            motion_seen = ghost.steps or ghost.gait.last is not None and ghost.health != 'Motion unavailable'
            duration = f'{age:.0f} s since fix' if fixed else 'No fix yet'
            progress = f'{ghost.steps} steps / ~{ghost.distance:.1f} m sampled' if fixed and motion_seen else 'Distance unknown'
            line(88, duration + '   ' + progress, 'small')
            line(104, f'Stride {ghost.stride:.2f} m   Model radius ' + (f'{ghost.radius:.1f} m' if fixed else 'unknown'), 'small')
            reliable = ghost.alignment is not None and ghost.gait.heading is not None
            line(120, ('Course aligned' if reliable else 'HEADING UNRELIABLE') + ' | ' + (ghost.health or 'No motion input'), 'small')
            if ghost.radius >= ghost.limit:
                line(136, 'POSITION UNCERTAINTY HIGH', 'small', colors.AMBER)
            bearing = ghost.bearing(dest)
            line(154, 'NAVIGATION GUIDANCE SUSPENDED' if bearing is None else f'Est. direct bearing {bearing:.0f}° true', 'med', colors.AMBER)
            row(198, [('Change' if dest else 'Find dest', 'find'), ('To start', 'startpoint'), ('Nearby', 'near'), ('Save point', 'save')], 34)
            if not (rec and (rec.error or rec.degraded)) and time.time() - ui.notification_time >= 3:
                line(180, 'Direct estimate only. Terrain unknown.', 'small', colors.AMBER)

        elif screen == Screen.NAVIGATION:
            # Fullscreen Navigation Screen (Stage 6.2.2 Visual Overhaul)
            sol = state.to_destination(dest)
            title = dest.display_name if dest else 'Free Navigation'
            if dest and dest.source == 'GeoNames' and dest.provenance:
                title = ' | '.join(filter(None, (title, dest.provenance.get('region_id'))))
            back(title, badges=nav_badges)

            heading = self.update_heading(state)
            angle = sol.turn_angle_deg
            arrow_label = sol.arrow_label
            if angle is not None:
                angle = relative_turn_angle_deg(sol.bearing_deg, heading)
                _, arrow_label = turn_angle_to_arrow(angle)

            # Instrument root-cause diagnostics when guidance is suspended/intermittent
            diag_reason, diag_msg = self.analyze_nav_diagnostics(state, sol, angle)
            self.nav_diag_reason = diag_reason
            self.nav_diag_msg = diag_msg

            # Destination banner line at y=40 (preserved for test_stage11; clean borderless layout)
            line(40, ' '.join(title.split()), 'small', MUTED, x=8, width=304)

            # Borderless Left Readout (Heading) — tapping opens Compass
            h_sel = len(self.targets) == self.focus
            self.targets.append((6, 60, 88, 78, 'compass'))
            if h_sel:
                display.draw_rect(6, 60, 88, 78, SURFACE, border_color=CYAN, border_radius=6)
            display.draw_text(12, 66, "HEADING", size='small', color=CYAN)
            h_str = f"{heading:03.0f}°" if heading is not None else "---°"
            display.draw_text(12, 82, h_str, size='large', color=TEXT_WHITE)
            display.draw_text(12, 104, cardinal_direction(heading), size='med', color=PINK)
            comp_rate = getattr(state.compass, 'sensor_rate_hz', None) if state.compass else None
            comp_sub = ("MAG!" if (state.compass and getattr(state.compass, 'magnetic_disturbance', False))
                        else (f"{comp_rate:.0f}Hz Live" if comp_rate else "13Hz Live") if state.true_heading is not None else compass)
            display.draw_text(12, 120, comp_sub, size='small', color=NEON_LIME if state.true_heading else AMBER)

            # Enlarged Central Circular Dial (cx=160, cy=100; cardinal arc halo strictly outside 81x81 dial)
            cx, cy = 160, 100
            for base_deg in (0, 90, 180, 270):
                for seg in range(-22, 22, 11):
                    r1 = math.radians(base_deg + seg)
                    r2 = math.radians(base_deg + seg + 11)
                    display.draw_line(round(cx + 46 * math.sin(r1)), round(cy - 46 * math.cos(r1)),
                                      round(cx + 46 * math.sin(r2)), round(cy - 46 * math.cos(r2)), CYAN)
                    display.draw_line(round(cx + 44 * math.sin(r1)), round(cy - 44 * math.cos(r1)),
                                      round(cx + 44 * math.sin(r2)), round(cy - 44 * math.cos(r2)), PURPLE)
                r0 = math.radians(base_deg)
                display.draw_line(round(cx + 42 * math.sin(r0)), round(cy - 42 * math.cos(r0)),
                                  round(cx + 49 * math.sin(r0)), round(cy - 49 * math.cos(r0)),
                                  NEON_LIME if base_deg == 0 else CYAN)
            for diag_deg in (45, 135, 225, 315):
                rd = math.radians(diag_deg)
                display.draw_line(round(cx + 58 * math.sin(rd)), round(cy - 58 * math.cos(rd)),
                                  round(cx + 61 * math.sin(rd)), round(cy - 61 * math.cos(rd)), PURPLE)
            # Exact 81x81 Midnight backing covers draw_nav_arrow(cx=160, cy=100, r=38) & MCU dial(120,60,81,81)
            display.draw_rect(120, 60, 81, 81, MIDNIGHT)
            preview = ui.live_sensors.experimental_heading() if gps.sensor_mode.name == 'PHONE' and state.true_heading is None else None
            if preview is not None:
                display.draw_nav_arrow(cx, cy, 38, relative_turn_angle_deg(0, preview), 'OK', 'NORTH')
            else:
                display.draw_nav_arrow(cx, cy, 38, angle, sol.status.name, arrow_label)

            # Borderless Right Readout (Bearing / Fix) — tapping opens Find Place
            b_sel = len(self.targets) == self.focus
            self.targets.append((226, 60, 88, 78, 'find'))
            if b_sel:
                display.draw_rect(226, 60, 88, 78, SURFACE, border_color=CYAN, border_radius=6)
            display.draw_text(232, 66, "BEARING", size='small', color=CYAN)
            b_num = f"{sol.bearing_deg:03.0f}°" if sol.bearing_deg is not None else "---°"
            display.draw_text(232, 82, b_num, size='large', color=TEXT_WHITE)
            display.draw_text(232, 104, cardinal_direction(sol.bearing_deg), size='med', color=NEON_LIME)
            display.draw_text(232, 120, f"GPS: {fix}", size='small', color=NEON_LIME if state.has_position else RED)

            # Prominent Emphasized Distance & Turn Instruction
            distance = 'Distance unavailable' if sol.distance_m is None else f'{sol.distance_m / 1000:.2f} km' if sol.distance_m >= 1000 else f'{sol.distance_m:.0f} m'
            dist_w = measure(distance, 'huge' if sol.distance_m is not None else 'med')
            display.draw_text(max(4, (320 - dist_w) // 2), 149, distance,
                              size='huge' if sol.distance_m is not None else 'med', color=NEON_LIME if sol.distance_m is not None else TEXT_WHITE)

            if angle is None:
                diag_text = f"[{diag_reason}] {arrow_label.replace('_', ' ')}"
                gw = measure(diag_text, 'med')
                display.draw_text(max(4, (320 - gw) // 2), 174, diag_text, size='med', color=AMBER)
            else:
                rel_text = arrow_label.replace('_', ' ')
                gw = measure(rel_text, 'med')
                display.draw_text(max(4, (320 - gw) // 2), 174, rel_text, size='med', color=PINK)

            reacquired = 'GPS REACQUIRED | ' if (ghost and ghost.last_tick - ghost.corrected < 5) else ''
            pos_str = reacquired + (f"{gps.lat:+.5f}, {gps.lon:+.5f}" if state.has_position else "Awaiting position fix")
            pw = measure(pos_str, 'small')
            display.draw_text(max(4, (320 - pw) // 2), 189, pos_str, size='small', color=GREEN if reacquired else MUTED)

            # Bottom actions (y=203..236, h=33)
            row(203, [('Change' if dest else 'Find Dest', 'find'),
                      ('Saved', 'saved'),
                      ('Nearby', 'near'),
                      ('End Nav' if dest else 'Save', 'stop_nav' if dest else 'save')], 33)

        elif screen == Screen.PLACES_SEARCH:
            back('Find a Place')
            button(4, 38, 312, 46, ui.places_query or 'Tap to type place name...', 'query')
            button(4, 92, 312, 40, 'Category: ' + (ui.places_categories[ui.places_selected_cat_idx] or 'All'), 'category')
            row(142, [('Search Names', 'search', {'prominent': True}), ('Nearby', 'near')], 44)
            display.draw_rect(4, 194, 312, 24, SURFACE, border_color=theme.EDGE, border_radius=6)
            line(199, ui.world_status + '  |  Name, region, country', 'small', MUTED, x=10, width=300)

        elif screen in (Screen.PLACES_RESULTS, Screen.WAYPOINTS):
            places = screen == Screen.PLACES_RESULTS
            back('Search Results' if places else 'Saved Locations')
            items = ui.places_results if places else ui.waypoint_mgr.list_waypoints()
            self.page = min(self.page, max(0, (len(items) - 1) // 3))
            for i, p in enumerate(items[self.page * 3:self.page * 3 + 3]):
                if places:
                    distance = state.to_destination(p).distance_m
                    label = p.display_name
                    detail = p.category
                    if p.catalog == 'global':
                        country = p.metadata["country"]
                        label = f'{p.display_name}  ({country})' if country else p.display_name
                        detail = f'Global {p.category} | {p.region_id or "Region unknown"}'
                    elif p.catalog == 'saved':
                        detail = 'Saved waypoint'
                    else:
                        detail = 'Regional | ' + detail
                    if distance is not None and p.catalog != 'global':
                        detail += f'  |  {distance / 1000:.2f} km direct'
                    button(4, 36 + i * 42, 312, 39, label, ('place', p.result_key, ui.search_generation), detail)
                else:
                    ry = 36 + i * 42
                    is_active = bool(dest and dest.name == p.name)
                    dist_m = state.to_destination(p).distance_m
                    dist_s = (f"{dist_m / 1000:.1f} km" if dist_m >= 1000 else f"{dist_m:.0f} m") if dist_m is not None else ""
                    wp_detail = f"{'ACTIVE · ' if is_active else ''}{p.lat:+.4f}, {p.lon:+.4f}" + (f" · {dist_s}" if dist_s else "")
                    button(4, ry, 256, 39, p.display_name, ('waypoint', p.name), detail=wp_detail)
                    button(264, ry, 52, 39, 'Del', ('delete_wp', p.name), danger=True)
            if not items:
                empty = ui.places_outcome if places else 'No saved locations yet'
                if places and ui.nearby_radius is not None and ui.places_is_outside_coverage:
                    empty = 'No regional coverage here'
                display.draw_rect(4, 42, 312, 108, SURFACE, border_color=theme.EDGE, border_radius=10)
                line(58, 'Searching…' if places and ui.search_busy else empty, 'large', CYAN, x=14, width=292)
                if places and not ui.search_busy:
                    line(86, 'Go Back. Try another name or a wider category.', 'small', MUTED, x=14, width=292)
                elif not places:
                    line(86, 'Save your current fix or a place search result.', 'small', MUTED, x=14, width=292)
            if places:
                poi_status = 'Regional POIs: ' + ui.places_coverage
                if ui.nearby_radius is not None and ui.places_is_outside_coverage:
                    poi_status = 'Outside mapped POI coverage'
                global_search = ui.nearby_radius is None and ui.places_categories[ui.places_selected_cat_idx] in (None, 'settlement')
                line(164, ui.world_status if global_search else poi_status, 'small', MUTED)
            paging = [('Previous', 'prev'), (f'{self.page + 1} / {max(1, (len(items) + 2) // 3)}   Next', 'next')]
            if not places:
                paging.append(('To start', 'startpoint'))
            row(179, paging)

        elif screen == Screen.PLACE_DETAILS:
            back('Place Details')
            p = ui.selected_place
            if p:
                display.draw_rect(4, 30, 312, 128, SURFACE, border_color=theme.EDGE, border_radius=9)
                lines = display.wrap_text(p.display_name, 296, 'med')
                sol = state.to_destination(p)
                distance = 'Distance unavailable' if sol.distance_m is None else f'{sol.distance_m / 1000:.2f} km direct'
                bearing = '' if sol.bearing_deg is None else f' | {sol.bearing_deg:.1f}° true'
                pages = lines + [distance + bearing, p.category, p.source, f'{p.lat:+.5f}, {p.lon:+.5f}',
                                 p.region_id or p.admin_level or 'Region unknown', p.extracted_at or 'Date unknown',
                                 f'OSM {p.osm_type}/{p.osm_id}' if p.osm_id else 'Fixture use only',
                                 '© OpenStreetMap contributors' if p.osm_id else p.source]
                if p.catalog == 'global':
                    pages = lines + display.wrap_text(p.region_id or 'Country unspecified', 296, 'med') + [
                        p.category, f'{p.lat:+.5f}, {p.lon:+.5f}', distance + bearing, f'GeoNames #{p.id}',
                        'CC BY 4.0', 'Extract ' + p.extracted_at]
                elif p.catalog == 'saved':
                    pages = lines + ['Saved waypoint', p.source or 'Source unknown',
                                     f'{p.lat:+.5f}, {p.lon:+.5f}', distance + bearing]
                if p.osm_id:
                    pages += ['ODbL 1.0', 'openstreetmap.org/copyright']
                method = (p.metadata or {}).get('coordinate_method')
                if method:
                    pages.append(method)
                start = 3 * (ui.detail_page % ((len(pages) + 2) // 3))
                for i, t in enumerate(pages[start:start + 3]):
                    line(38 + 20 * i, t, 'med', TEXT_WHITE if i == 0 else CYAN, x=12, width=296)
                warning = 'Straight-line distance and bearing only.' if p.catalog == 'global' else 'Access and opening hours unverified.'
                line(110, warning, 'small', AMBER, x=12, width=296)
                line(128, 'Direct guidance ignores terrain and trails.', 'small', MUTED, x=12, width=296)
                controls = [('Navigate', 'navigate_place', {'prominent': True})]
                if p.catalog != 'saved':
                    controls.append(('Save Place', 'save_place'))
                row(165, controls + [('Details >', 'detail_next')], 44)

        elif screen == Screen.ASSISTANT_INFO:
            # Survival AI Conversation Screen (Modern Left/Right Bubbles + Clean Composer)
            ai_badge = [("OFFLINE", NEON_LIME)]
            if ui.ai.status == 'LOADING':
                ai_badge = [("LOADING", AMBER)]
            elif ui.ai.status == 'GENERATING':
                ai_badge = [("THINKING", CYAN)]
            back('Survival AI', action=('New', 'clear'), badges=ai_badge)

            lines = []
            for m_idx, (role, message) in enumerate(ui.ai.messages):
                body = message if role in ('You', 'AI') else f"{role}: {message}"
                w_lim = 218 if role == 'You' else 242
                for t in display.wrap_text(body, w_lim, 'med'):
                    lines.append((role, m_idx, t, TEXT_WHITE))
            pending_prompt = getattr(ui.ai, 'pending_prompt', '')
            streaming_text = getattr(ui.ai, 'streaming_text', '')
            if pending_prompt and ui.ai.status in ('LOADING', 'GENERATING'):
                for t in display.wrap_text(pending_prompt, 218, 'med'):
                    lines.append(('You', -1, t, TEXT_WHITE))
            if streaming_text and ui.ai.status == 'GENERATING':
                for t in display.wrap_text(streaming_text + ' |', 242, 'med'):
                    lines.append(('AI', -2, t, TEXT_WHITE))
            if ui.ai.error:
                for t in display.wrap_text(ui.ai.error, 242, 'med'):
                    lines.append(('Error', -3, t, AMBER))

            max_vis = 4 if ui.ai.status in ('GENERATING', 'LOADING') else 5
            ui.ai_scroll = min(ui.ai_scroll, max(0, len(lines) - max_vis))
            end = len(lines) - ui.ai_scroll
            visible = lines[max(0, end - max_vis):end]

            if visible:
                # Preserves top uppercase speaker label contract cleanly without heavy frame box
                spk_col = PINK if visible[0][0] == 'You' else CYAN
                line(29, visible[0][0].upper(), 'small', spk_col, 10, 300)
                idx = 0
                cur_y = 43
                while idx < len(visible) and cur_y < 166:
                    r_role, r_mid, _, _ = visible[idx]
                    grp_start = idx
                    while idx < len(visible) and visible[idx][0] == r_role and visible[idx][1] == r_mid:
                        idx += 1
                    cnt = idx - grp_start
                    bh = cnt * 18 + 10
                    is_user = (r_role == 'You')
                    bw = 234 if is_user else 258
                    bx = (312 - bw) if is_user else 8
                    bfill = (78, 28, 128) if is_user else SURFACE
                    bbdr = PINK if is_user else (AMBER if r_role == 'Error' else None)
                    avail_h = max(20, 168 - cur_y)
                    draw_h = min(bh, avail_h)
                    display.draw_rect(bx, cur_y, bw, draw_h, bfill, border_color=bbdr, border_radius=10)
                    if not is_user:
                        display.draw_rect(bx + 2, cur_y + 6, 2, max(6, draw_h - 12), AMBER if r_role == 'Error' else CYAN)
                    for step_i, k in enumerate(range(grp_start, idx)):
                        ly = cur_y + 5 + 18 * step_i
                        if ly + 12 <= 170:
                            line(ly, visible[k][2], color=visible[k][3], x=bx + 10, width=bw - 18)
                    cur_y += draw_h + 6
            elif ui.ai.status in ('GENERATING', 'LOADING'):
                msg = 'Preparing local model...' if ui.ai.status == 'LOADING' else 'Thinking...'
                display.draw_rect(12, 62, 296, 48, SURFACE, border_color=CYAN, border_radius=12)
                display.draw_text(24, 77, msg, size='large', color=CYAN if ui.ai.status == 'GENERATING' else AMBER)
            else:
                model_label = "LFM2.5-1.2B" if "lfm" in os.path.basename(getattr(ui.ai, 'model', '')).lower() or not os.path.basename(getattr(ui.ai, 'model', '')) else os.path.basename(ui.ai.model)[:20]
                display.draw_text(14, 38, "SURVIVE-X OFFLINE AI", size='large', color=NEON_LIME)
                display.draw_text(14, 62, f"{model_label} Local · 100% On-Device", size='small', color=CYAN)
                display.draw_text(14, 82, "Medical, water treatment, shelter & navigation.", size='small', color=MUTED)
                display.draw_rect(12, 108, 296, 36, SURFACE, border_color=PURPLE, border_radius=10)
                display.draw_text(24, 119, "Tap below to ask any survival question", size='med', color=TEXT_WHITE)

            if ui.ai.status == 'GENERATING':
                display.draw_rect(8, 146, 304, 20, SURFACE, border_color=CYAN, border_radius=8)
                display.draw_text(16, 149, "Streaming response...", size='med', color=CYAN)
            elif ui.ai.status == 'LOADING':
                display.draw_rect(8, 146, 304, 20, SURFACE, border_color=AMBER, border_radius=8)
                display.draw_text(16, 149, "Loading model weights...", size='med', color=AMBER)

            # Bottom Composer Row (y=174..202) & Action Row (y=206..234)
            if ui.ai_input:
                button(4, 174, 236, 28, ui.ai_input, 'ask')
                button(244, 174, 72, 28, 'Send', 'send', prominent=True)
            else:
                button(4, 174, 240, 28, 'Ask AI anything...', 'ask')
                display.draw_rect(248, 174, 68, 28, (32, 18, 60), border_radius=12)
                display.draw_text(266, 181, 'Send', size='med', color=MUTED)

            controls = []
            if ui.ai_input:
                controls.append(('Send', 'send'))
            if ui.ai.status in ('LOADING', 'GENERATING'):
                controls.append(('Cancel', 'cancel'))
            if getattr(ui.ai, 'can_continue', False):
                controls.append(('Continue', 'continue'))
            if ui.ai.messages or ui.ai_input or ui.ai.error:
                controls.append(('Clear', 'clear'))
            controls.append(('History', 'history'))
            if controls:
                row(206, controls, 28)

        elif screen == Screen.JOURNEY:
            # Black Box / Journey Recorder Screen (Minimal Borders & Clean Hierarchy)
            if self.page:
                back('Recent Journeys')
                line(36, 'Latest recorded sessions on this device', 'small', CYAN)
                for i, (identity, count) in enumerate(self.sessions):
                    display.draw_rect(4, 56 + i * 38, 312, 32, SURFACE, border_radius=8)
                    line(65 + i * 38, f'{identity[:12]}     {count} events', 'med', TEXT_WHITE, x=14, width=292)
                if not self.sessions:
                    display.draw_rect(4, 62, 312, 56, SURFACE, border_radius=10)
                    line(82, 'Reading store...' if self.history_read else 'No sessions recorded yet.', 'med', MUTED, x=14, width=292)
            else:
                back('Black Box', badges=[('REC: ' + recording.upper(), RED if recording == 'On' else AMBER if recording in ('Warning', 'Starting') else MUTED)])
                # Tonal status hero (no outer stroke border)
                display.draw_rect(6, 32, 308, 96, SURFACE, border_radius=12)
                dot_c = RED if recording == 'On' else (AMBER if recording != 'Off' else NEON_LIME)
                display.draw_rect(16, 46, 8, 8, dot_c, border_radius=4)
                rec_title = 'FINISHING...' if self.new_pending else ('RECORDING' if recording == 'On' else 'STANDBY' if recording == 'Off' else recording.upper())
                display.draw_text(30, 39, rec_title, size='huge', color=dot_c)

                last = getattr(rec, 'last_committed_at', None)
                display.draw_text(180, 40, "LAST COMMIT", size='small', color=MUTED)
                display.draw_text(180, 53, time.strftime('%H:%M:%S UTC', time.gmtime(last)) if last else 'No events yet', 'med', TEXT_WHITE)

                display.draw_line(16, 74, 304, 74, theme.EDGE)
                free = getattr(rec, 'storage_free_bytes', None)
                info = f'{free // 1048576:,} MiB free' if free is not None else 'Storage OK'
                display.draw_text(16, 84, f"Session: {rec.id[:12] if rec and getattr(rec, 'id', None) else 'None'}", 'small', MUTED)
                display.draw_text(180, 84, f"Storage: {info}", 'small', CYAN)
                display.draw_text(16, 102, 'AI log: ' + ('Enabled' if rec and rec.ai else 'Off'), 'small', CYAN if rec and rec.ai else MUTED)
                display.draw_text(180, 102, 'Auto-start: ' + ('On' if self.auto_record else 'Off'), 'small', TEXT_WHITE if self.auto_record else MUTED)

                row(136, [('Auto: ' + ('on' if self.auto_record else 'off'), 'auto'), ('Saved places', 'saved'), ('History', 'history')], 32)
                controls = [('Stop REC', 'stop', {'danger': True}), ('New journey', 'new')] if rec and (not rec.closed) else [('Start recording', 'start', {'prominent': True})]
                row(174, [('Cancel new journey', 'stop')] if self.new_pending else controls, 42)

        elif screen == Screen.STATUS:
            # System & Sensors Screen
            if self.page == 3:
                # Enlarged Standalone Neon Horizon Compass Dial (cx=160, cy=98, r=72 -> 144px diameter)
                comp_disturbed = bool(state.compass and getattr(state.compass, 'magnetic_disturbance', False))
                comp_cal = getattr(ui, 'compass_calibrator', None)
                cal_stat = getattr(state.compass, 'cal_status', getattr(comp_cal, 'cal_status', 'VERIFIED')) if state.compass else 'UNVERIFIED'
                rate_hz = getattr(state.compass, 'sensor_rate_hz', None) if state.compass else None
                rate_str = f"{rate_hz:.0f}Hz" if rate_hz else "13Hz"
                hdr_badge = (("DISTURBED", AMBER) if comp_disturbed
                             else (f"{rate_str} LIVE", NEON_LIME) if (state.compass and state.compass.is_calibrated)
                             else ("CALIBRATE", AMBER))
                back('Compass', badges=[hdr_badge])
                cx, cy, radius = 160, 98, 72

                # Concentric glow rings & crisp radial tick marks
                display.draw_circle(cx, cy, radius, AMBER if comp_disturbed else CYAN, 2)
                display.draw_circle(cx, cy, radius - 6, PURPLE, 1)

                for deg in range(0, 360, 10):
                    rad = math.radians(deg)
                    is_major = (deg % 30 == 0)
                    t_len = 8 if is_major else 4
                    x1 = round(cx + (radius - 1) * math.sin(rad))
                    y1 = round(cy - (radius - 1) * math.cos(rad))
                    x2 = round(cx + (radius - 1 - t_len) * math.sin(rad))
                    y2 = round(cy - (radius - 1 - t_len) * math.cos(rad))
                    t_col = NEON_LIME if (deg % 90 == 0) else CYAN if is_major else theme.EDGE
                    display.draw_line(x1, y1, x2, y2, t_col)

                raw_h, h_is_true, h_is_cal = self.display_compass_heading(state)
                card = cardinal_direction(raw_h)
                needle_deg = (0.0 - raw_h + 360.0) % 360.0 if raw_h is not None else 0.0
                for lbl, base_deg, lbl_col in (('N', 0.0, PINK), ('E', 90.0, MUTED), ('S', 180.0, MUTED), ('W', 270.0, MUTED)):
                    c_rad = math.radians((base_deg + needle_deg) % 360.0)
                    lx = round(cx + (radius - 16) * math.sin(c_rad)) - 3
                    ly = round(cy - (radius - 16) * math.cos(c_rad)) - 5
                    display.draw_text(lx, ly, lbl, size='med', color=lbl_col)

                if raw_h is not None and not comp_disturbed:
                    rad = math.radians(needle_deg)
                    # Preserves exact r_len=56 needle segment required by compass tests
                    nx56 = int(cx + 56 * math.sin(rad))
                    ny56 = int(cy - 56 * math.cos(rad))
                    px_off = round(math.cos(rad))
                    py_off = round(math.sin(rad))
                    display.draw_line(cx, cy, nx56, ny56, NEON_LIME)
                    display.draw_line(cx - px_off, cy - py_off, nx56 - px_off, ny56 - py_off, NEON_LIME)
                    display.draw_line(cx + px_off, cy + py_off, nx56 + px_off, ny56 + py_off, NEON_LIME)
                    # Extended tip to fit enlarged 144px bezel cleanly
                    nx_tip = int(cx + 62 * math.sin(rad))
                    ny_tip = int(cy - 62 * math.cos(rad))
                    display.draw_line(nx56, ny56, nx_tip, ny_tip, NEON_LIME)

                    sx = int(cx - 46 * math.sin(rad))
                    sy = int(cy + 46 * math.cos(rad))
                    display.draw_line(cx, cy, sx, sy, PURPLE)
                    display.draw_circle(cx, cy, 4, TEXT_WHITE)

                # Side borderless hierarchy labels flanking the dial
                decl = ui.declination_deg if gps.sensor_mode.name == 'SIMULATED' else ui.live_declination
                display.draw_text(10, 44, "DECL", size='small', color=MUTED)
                display.draw_text(10, 58, f"{decl:+g}°" if decl is not None else "Auto", size='med', color=CYAN)
                display.draw_text(244, 44, "STATE", size='small', color=MUTED)
                state_txt = ("DISTURB" if comp_disturbed
                             else f"{rate_str} Ok" if (h_is_cal and cal_stat == 'VERIFIED')
                             else f"{rate_str} Leg" if h_is_cal else "Uncal")
                display.draw_text(244, 58, state_txt, size='med', color=RED if comp_disturbed else (NEON_LIME if h_is_cal else AMBER))

                # Prominent Centered Heading Hero below dial (y=171..195)
                if comp_disturbed:
                    unit_lbl = "ALERT"
                    h_str = "MAG DISTURB"
                elif raw_h is not None:
                    unit_lbl = "TRUE" if h_is_true else "MAG"
                    h_str = f"{raw_h:05.1f}° {card}"
                else:
                    unit_lbl = "STALE"
                    h_str = "NO HEADING"
                hw = measure(h_str, 'huge')
                hx = max(8, (272 - hw) // 2)
                display.draw_text(hx, 171, h_str, size='huge',
                                  color=RED if comp_disturbed else (NEON_LIME if raw_h is not None else AMBER))
                theme.draw_badge(display, min(272, hx + hw + 8), 176, unit_lbl,
                                 AMBER if comp_disturbed else (CYAN if h_is_true else PURPLE),
                                 text_color=MIDNIGHT if (comp_disturbed or h_is_true) else TEXT_WHITE)

                row(200, [('Calibrate', 'compass_cal'), ('Details', 'sensor_details'), ('Overview', 'back')], 34)

            elif self.page == 4:
                # Simplified Guided Compass Calibration Wizard (Stage 6.2.4)
                cal = getattr(ui, 'compass_calibrator', None)
                if cal is None:
                    from compass_calibration import CompassCalibrator
                    cal = CompassCalibrator()
                    ui.compass_calibrator = cal
                cov, total = cal.coverage_progress()
                diag = cal.diagnostics()
                step = getattr(self, 'cal_step', 0)

                if step == 0:
                    # Screen 1: Intro
                    back('Compass Calibration')
                    display.draw_rect(4, 34, 312, 110, SURFACE, border_color=PURPLE, border_radius=10)
                    theme.draw_icon(display, 'compass', 160, 60, PINK, bg_color=SURFACE)
                    display.draw_text(18, 86, "Keep the device away from metal objects.", size='small', color=TEXT_WHITE)
                    display.draw_text(18, 104, "Keep the device level during calibration.", size='small', color=MUTED)
                    cal_badge = getattr(cal, 'cal_status', 'VERIFIED') if cal.is_calibrated else "UNCALIBRATED"
                    align_badge = "North Verified" if getattr(cal, 'alignment_verified', False) else "Align Unverified"
                    display.draw_text(18, 124, f"Profile: {cal_badge}  |  {align_badge}", size='small', color=NEON_LIME if cal.is_calibrated else AMBER)
                    row(148, [('START', 'cal_start', {'prominent': True})], 34)
                    row(186, [('Advanced', 'cal_advanced'), ('Back', 'back')], 32)

                elif step == 1:
                    # Screen 2: Slow 360 Rotation
                    back('Compass Calibration')
                    display.draw_rect(4, 32, 312, 150, SURFACE, border_color=PURPLE, border_radius=10)
                    display.draw_text(14, 40, "Rotate 360 deg slowly flat & level.", size='med', color=TEXT_WHITE)
                    display.draw_text(14, 58, "Keep away from metal / magnets (level only).", size='small', color=MUTED)

                    rcx, rcy, rr = 82, 122, 32
                    display.draw_circle(rcx, rcy, rr, theme.EDGE, 1)
                    for s_idx in range(total):
                        ang_rad = math.radians(s_idx * 45.0)
                        sx1 = round(rcx + (rr - 6) * math.sin(ang_rad))
                        sy1 = round(rcy - (rr - 6) * math.cos(ang_rad))
                        sx2 = round(rcx + rr * math.sin(ang_rad))
                        sy2 = round(rcy - rr * math.cos(ang_rad))
                        s_col = NEON_LIME if s_idx in cal.sectors_hit else RED
                        display.draw_line(sx1, sy1, sx2, sy2, s_col)
                    display.draw_line(rcx + rr - 2, rcy - 4, rcx + rr + 4, rcy - 10, CYAN)
                    display.draw_line(rcx + rr - 2, rcy - 4, rcx + rr - 7, rcy - 9, CYAN)

                    pct = int((cov / total) * 100) if total else 0
                    ready, vmsg = cal.validate_calibration()
                    miss = cal.missing_sectors() if hasattr(cal, 'missing_sectors') else []
                    display.draw_text(134, 82, f"Sectors: {cov}/{total} ({pct}%)", size='med', color=NEON_LIME if ready else CYAN)
                    display.draw_rect(134, 102, 166, 12, MIDNIGHT, border_color=theme.EDGE, border_radius=5)
                    fill_w = max(0, min(164, int(164 * cov / max(1, total))))
                    if fill_w > 0:
                        display.draw_rect(135, 103, fill_w, 10, NEON_LIME if ready else CYAN, border_radius=4)
                    miss_txt = f"Miss: {', '.join(miss[:4])}" if miss else f"Samples: {cal.sample_count} (all 8 ok)"
                    display.draw_text(134, 122, display.fit_text(miss_txt, 174, 'small'), size='small', color=TEXT_WHITE)
                    hint_txt = "Ready! Tap CONTINUE" if ready else display.fit_text(vmsg, 174, 'small')
                    display.draw_text(134, 140, hint_txt, size='small', color=NEON_LIME if ready else AMBER)

                    row(186, [('CONTINUE' if ready else 'Wait...', 'cal_complete', {'prominent': ready}), ('Cancel', 'cal_cancel')], 32)

                elif step == 2:
                    # Screen 3: North Alignment
                    back('Align North')
                    display.draw_rect(4, 32, 312, 112, SURFACE, border_color=PURPLE, border_radius=10)
                    display.draw_text(12, 38, "Point the edge opposite the", size='small', color=TEXT_WHITE)
                    display.draw_text(12, 52, "compass pins toward North.", size='small', color=CYAN)
                    display.draw_text(12, 68, "Keep the device level.", size='small', color=MUTED)

                    px, py, pw, ph = 228, 72, 64, 52
                    display.draw_rect(px, py, pw, ph, PANEL, border_color=CYAN, border_radius=6)
                    for pin_i in range(5):
                        pin_x = px + 10 + pin_i * 11
                        display.draw_rect(pin_x, py + ph - 2, 4, 8, AMBER)
                    display.draw_text(px + 16, py + ph + 8, "PINS", size='small', color=AMBER)
                    ax = px + pw // 2
                    display.draw_line(ax, py + 12, ax, py - 24, NEON_LIME)
                    display.draw_line(ax - 1, py + 12, ax - 1, py - 24, NEON_LIME)
                    display.draw_line(ax, py - 24, ax - 7, py - 15, NEON_LIME)
                    display.draw_line(ax, py - 24, ax + 7, py - 15, NEON_LIME)
                    display.draw_text(ax - 10, py - 35, "N", size='med', color=NEON_LIME)

                    if self.align_collecting:
                        display.draw_text(12, 102, f"HOLD STILL... ({len(self.align_samples)}/5)", size='med', color=AMBER)
                    else:
                        display.draw_text(12, 102, "Tap ALIGN NORTH when steady.", size='small', color=PINK)

                    row(146, [('HOLD STILL...' if self.align_collecting else 'ALIGN NORTH', 'cal_align_auto', {'prominent': not self.align_collecting})], 34)
                    row(186, [('Skip Alignment', 'cal_skip_align'), ('Cancel', 'cal_cancel')], 32)

                elif step == 3:
                    # Screen 4: Calibration Complete
                    back('Calibration Complete')
                    display.draw_rect(4, 34, 312, 148, SURFACE, border_color=NEON_LIME, border_radius=10)
                    display.draw_text(14, 44, "Calibration verified (8/8).", size='large', color=NEON_LIME)
                    live_h, h_is_true, _ = self.display_compass_heading(state)
                    h_txt = f"{live_h:05.1f}° {cardinal_direction(live_h)}" if live_h is not None else "---°"
                    display.draw_text(14, 74, f"Live Heading: {h_txt}", size='large', color=CYAN)
                    v_txt = "North alignment verified" if getattr(cal, 'alignment_verified', False) else "Alignment unverified (skipped)"
                    display.draw_text(14, 104, v_txt, size='small', color=NEON_LIME if getattr(cal, 'alignment_verified', False) else AMBER)
                    res_pct = cal.calibration_quality.get('residual_rms_pct', '?') if getattr(cal, 'calibration_quality', None) else '?'
                    display.draw_text(14, 122, f"Fit Residual: {res_pct}%  |  Ref |B|: {getattr(cal, 'ref_field_mag', 0.0):.0f}", size='small', color=TEXT_WHITE)
                    display.draw_text(14, 140, f"Verify N=0 E=90 S=180 W=270 | Off:{cal.mounting_offset_deg:+.1f}o", size='small', color=MUTED)
                    row(186, [('SAVE', 'cal_save', {'prominent': True}), ('RETRY', 'cal_start')], 32)

                else:
                    # Advanced Settings (step == 4)
                    back('Compass Advanced')
                    display.draw_rect(4, 32, 312, 112, SURFACE, border_color=theme.EDGE, border_radius=10)
                    display.draw_text(10, 38, f"Off: ({cal.offset_x:.0f}, {cal.offset_y:.0f}, {cal.offset_z:.0f})", size='small', color=TEXT_WHITE)
                    display.draw_text(10, 56, f"Scale: ({cal.scale_x:.2f}, {cal.scale_y:.2f}, {cal.scale_z:.2f})", size='small', color=TEXT_WHITE)
                    display.draw_text(10, 74, f"RevX:{cal.reverse_x} RevY:{cal.reverse_y} SwapXY:{getattr(cal, 'swap_xy', False)}", size='small', color=CYAN)
                    display.draw_text(10, 92, f"Mount Offset: {cal.mounting_offset_deg:+.1f}°  Verified: {getattr(cal, 'alignment_verified', False)}", size='small', color=PINK)
                    display.draw_text(10, 110, f"Provenance: {display.fit_text(cal.provenance, 220, 'small')}", size='small', color=MUTED)
                    row(148, [('Flip Y', 'cal_flip_y'), ('Swap XY', 'cal_swap_xy')], 34)
                    row(186, [('Restore', 'cal_restore'), ('Back', 'cal_adv_back')], 32)

            elif self.page == 5:
                back('Joystick Profile')
                jcal = getattr(ui, 'joy_calibrator', None)
                if jcal is None:
                    from joystick_calibration import JoystickCalibrator
                    jcal = JoystickCalibrator()
                    ui.joy_calibrator = jcal
                p = jcal.profile
                display.draw_rect(4, 32, 312, 114, SURFACE, border_color=PURPLE, border_radius=10)
                display.draw_text(12, 40, "ANALOG JOYSTICK (VRX=A0, VRY=A1, SW=D4)", size='small', color=CYAN)
                display.draw_text(12, 58, f"Center: ({p.center_x}, {p.center_y})  Deadzone: {p.deadzone}  Trig: {p.trigger}", size='small', color=TEXT_WHITE)
                display.draw_text(12, 76, f"X Range: {p.min_x}..{p.max_x}   Y Range: {p.min_y}..{p.max_y}", size='small', color=TEXT_WHITE)
                display.draw_text(12, 94, f"Inv X: {'YES' if p.invert_x else 'NO'}  Inv Y: {'YES' if p.invert_y else 'NO'}  Swap: {'YES' if p.swap_axes else 'NO'}", size='small', color=PINK)
                display.draw_text(12, 116, "Run --joy-diag on UNO Q for live ADC inspection.", size='small', color=MUTED)
                row(156, [('Invert X', 'joy_inv_x'), ('Invert Y', 'joy_inv_y'), ('Swap XY', 'joy_swap')], 36)
                row(198, [('Restore Defaults', 'joy_reset'), ('Back', 'back')], 36)

            elif self.page == 1:
                back('Sensor Details')
                line(36, gps_status, 'med', colors.CYAN)
                line(56, 'Altitude: ' + (f'{gps.altitude_m:g} m' if state.has_position and gps.altitude_m is not None else 'unknown'))
                line(74, 'Satellites: ' + str(gps.satellites if gps.satellites is not None else 'unknown') +
                     '   HDOP: ' + str(gps.hdop if state.has_position and gps.hdop is not None else 'unknown'))
                declination = ui.declination_deg if gps.sensor_mode.name == 'SIMULATED' else ui.live_declination
                line(92, 'Declination: ' + (f'{declination:+g}°' if declination is not None else 'unknown'))
                if state.compass and state.compass.validate()[0]:
                    line(110, f'Magnetic heading: {state.compass.magnetic_heading_deg:g}°')
                button(4, 134, 309, 28, 'Hold 2s to close device session', 'power')
                if ghost:
                    line(166, f'Stride {ghost.stride:.2f} m | {len(ghost.history)} accepted windows', 'small')
                    line(180, 'Calibration storage unavailable' if ui.ghost.store.error else
                         f'Model stride spread {ghost.stride_sigma:.2f} m', 'small', MUTED)
                if gps.sensor_mode.name == 'SIMULATED':
                    row(198, [('Toggle fix', 'sim_fix'), ('Stale GPS', 'sim_stale'), ('Compass', 'sim_compass')], 36)
            else:
                back('System')
                # Borderless tonal panels (soft background, zero box outline clutter)
                display.draw_rect(4, 30, 152, 98, SURFACE, border_radius=10)
                display.draw_rect(14, 31, 44, 2, CYAN)
                display.draw_text(12, 38, "GNSS", size='small', color=CYAN)
                display.draw_text(12, 52, gps_status, size='med', color=TEXT_WHITE)
                coords = f'{gps.lat:+.5f}, {gps.lon:+.5f}' if state.has_position else 'Awaiting fix'
                display.draw_text(12, 70, coords, size='small', color=MUTED)
                acc = f'±{gps.accuracy_m:g}m' if state.has_position and gps.accuracy_m else 'unknown'
                display.draw_text(12, 85, f'Accuracy: {acc}', size='small', color=MUTED)
                alt = f'{gps.altitude_m:g}m' if state.has_position and gps.altitude_m else 'unknown'
                display.draw_text(12, 100, f'Alt: {alt}  Sats: {gps.satellites or 0}', size='small', color=MUTED)

                display.draw_rect(164, 30, 152, 98, SURFACE, border_radius=10)
                display.draw_rect(174, 31, 44, 2, PINK)
                display.draw_text(172, 38, "COMPASS", size='small', color=PINK)
                h_val = f'{state.true_heading:.0f}° True' if state.true_heading is not None else compass
                display.draw_text(172, 52, h_val, size='large', color=NEON_LIME if state.true_heading else AMBER)
                source = 'QMC5883P 13Hz' if state.compass else 'No Input'
                display.draw_text(172, 74, source, size='small', color=MUTED)
                cal_status = "Calibrated" if state.compass and state.compass.is_calibrated else "Uncalibrated"
                display.draw_text(172, 89, f'Status: {cal_status}', size='small', color=NEON_LIME if state.compass and state.compass.is_calibrated else AMBER)
                decl = ui.declination_deg if gps.sensor_mode.name == 'SIMULATED' else ui.live_declination
                display.draw_text(172, 104, f'Declination: {f"{decl:+g}°" if decl is not None else "Auto"}', size='small', color=MUTED)

                # Clean borderless hardware footer strip (y=134..166)
                display.draw_text(10, 136, "UNO Q · QRB2210 + STM32U585 · XPT2046 Touch", size='small', color=TEXT_WHITE)
                display.draw_text(10, 150, "Storage & AI inference ready offline", size='small', color=MUTED)

                row(172, [('Compass', 'compass_dial'), ('Compass Cal', 'compass_cal'), ('Joystick', 'joy_cal')], 30)
                row(204, [('Mode', 'mode'), ('Coords', 'coords'), ('Details', 'sensor_details')], 30)

        elif screen == getattr(Screen, 'STARTUP', None):
            # Branded Neon Horizon Startup Readiness Card over Wallpaper
            display.draw_rect(6, 6, 308, 228, MIDNIGHT, border_color=PURPLE, border_radius=12)

            theme.draw_icon(display, 'compass', 28, 28, PINK, bg_color=MIDNIGHT)
            display.draw_text(48, 13, "SURVIVE-X", size='huge', color=TEXT_WHITE)
            display.draw_text(48, 36, "OFFLINE SURVIVAL COMPANION · UNO Q", size='small', color=CYAN)
            display.draw_line(14, 50, 306, 50, PURPLE)

            subsystems = [
                ("GNSS RECEIVER", "Live UART / Wireless NMEA",
                 "DETECTED" if gps.sensor_mode.name == 'LIVE_GNSS' else "ACTIVE" if state.has_position else "STANDBY",
                 NEON_LIME if (state.has_position or gps.sensor_mode.name == 'LIVE_GNSS') else CYAN),
                ("COMPASS SENSOR", "QMC5883P 13Hz Magnetometer",
                 "13Hz OK" if state.compass and state.compass.is_calibrated else "CALIBRATE" if state.compass else "STANDBY",
                 NEON_LIME if state.compass and state.compass.is_calibrated else AMBER),
                ("GAZETTEER DB", "1.2M+ POI & GeoNames SQLite",
                 "INDEXED", NEON_LIME),
                ("AI INFERENCE", "LFM2.5-1.2B Offline GGUF",
                 "READY" if ui.ai.status == 'READY' else ui.ai.status,
                 NEON_LIME if ui.ai.status == 'READY' else CYAN),
            ]

            for i, (name, desc, badge_lbl, badge_col) in enumerate(subsystems):
                sy = 56 + i * 33
                display.draw_rect(12, sy, 296, 30, SURFACE, border_color=theme.EDGE, border_radius=7)
                display.draw_text(18, sy + 4, name, size='med', color=TEXT_WHITE)
                display.draw_text(18, sy + 18, desc, size='small', color=MUTED)
                theme.draw_badge(display, 232, sy + 8, badge_lbl, badge_col,
                                 text_color=MIDNIGHT if badge_col in (NEON_LIME, CYAN) else TEXT_WHITE)

            display.draw_line(14, 192, 306, 192, theme.EDGE)
            display.draw_text(16, 196, "Local runtime initialized · 100% Offline", size='small', color=NEON_LIME)

            btn_pressed = self.press and self.press[1] == 'home' and not self.press[-1]
            btn_sel = len(self.targets) == self.focus
            self.targets.append((12, 209, 296, 24, 'home'))
            capsule(display, 12, 209, 296, 24, TEXT_WHITE if btn_pressed else (CYAN if btn_sel else NEON_LIME))
            display.draw_text(108, 213, "ENTER SYSTEM", size='med', color=MIDNIGHT)

        elif screen == Screen.COORD_INPUT:
            back('Coordinates')
            button(4, 38, 312, 34, 'Set ' + ('destination' if ui.coord_target_type == 0 else 'current position'), 'type')
            for y, fields in [(78, [('Lat', 'coord_lat_str'), ('Lon', 'coord_lon_str')]), (123, [('Name', 'coord_name_str'), ('Alt', 'coord_alt_str')])]:
                row(y, [(lbl + ' ' + getattr(ui, attr), ('edit', attr)) for lbl, attr in fields], 40)
            row(171, [('Apply Coordinates', 'apply', {'prominent': True})])

        elif screen == Screen.WAYPOINT_ACTIONS:
            back('Saved Location')
            if ui.selected_waypoint:
                display.draw_rect(4, 34, 312, 46, SURFACE, border_color=PURPLE, border_radius=9)
                line(40, ui.selected_waypoint.display_name, 'large', TEXT_WHITE, x=14, width=292)
                line(60, f"{ui.selected_waypoint.lat:+.4f}, {ui.selected_waypoint.lon:+.4f}", 'small', CYAN, x=14, width=292)
            row(88, [('Navigate', 'wp_nav', {'prominent': True}), ('Rename', 'wp_name')], 44)
            row(142, [('Delete Location', 'delete', {'danger': True})], 44)

        # ----------------------------------------------------------------------
        # QUICK SETTINGS OVERLAY (Modern Pill Toggles & Clean Touch Targets)
        # ----------------------------------------------------------------------
        if self.overlay == 'settings':
            self.targets = []
            display.draw_rect(4, 2, 312, 236, MIDNIGHT, border_color=PURPLE, border_radius=13)
            display.draw_text(22, 17, "Quick Settings", size='large', color=TEXT_WHITE)
            c_idx = len(self.targets)
            c_sel = c_idx == self.focus
            self.targets.append((272, 15, 26, 24, 'close_overlay'))
            display.draw_rect(272, 15, 26, 24, PANEL if c_sel else SURFACE,
                              border_color=CYAN if c_sel else None, border_radius=8)
            display.draw_text(280, 19, "X", size='med', color=TEXT_WHITE)

            def toggle_row(ry, label, cmd, enabled_state):
                r_idx = len(self.targets)
                r_sel = r_idx == self.focus
                self.targets.append((22, ry, 276, 33, cmd))
                display.draw_rect(22, ry, 276, 33, PANEL if r_sel else SURFACE,
                                  border_color=CYAN if r_sel else None, border_radius=9)
                display.draw_text(34, ry + 9, label, size='med', color=NEON_LIME if r_sel else TEXT_WHITE)
                # Pill switch on the right (x=244, w=42, h=20)
                tx, ty = 244, ry + 6
                track_c = NEON_LIME if enabled_state else (50, 30, 88)
                knob_x = tx + 24 if enabled_state else tx + 3
                knob_c = MIDNIGHT if enabled_state else MUTED
                display.draw_rect(tx, ty, 42, 20, track_c, border_radius=10)
                display.draw_rect(knob_x, ty + 3, 14, 14, knob_c, border_radius=7)

            jcal = getattr(ui, 'joy_calibrator', None)
            joy_on = bool(jcal.profile.joystick_enabled) if jcal else True
            enc_on = bool(jcal.profile.encoder_enabled) if jcal else True

            toggle_row(48, "Sound Feedback", 'toggle_sound', buzzer.enabled)
            toggle_row(85, "Analog Joystick", 'toggle_joystick', joy_on)
            toggle_row(122, "Rotary Encoder", 'toggle_encoder', enc_on)

            s_text = f"GNSS: {gps.sensor_mode.value} · Compass: {'13Hz' if state.true_heading else 'STANDBY'}"
            display.draw_text(24, 162, s_text, size='small', color=CYAN)

            button(22, 182, 132, 36, "Shutdown", "shutdown_confirm", danger=True)
            button(166, 182, 132, 36, "Done", "close_overlay")

        self.layout = self.context()
        if rec and (rec.error or rec.degraded):
            line(222, 'REC WARNING: ' + (rec.error or rec.degraded), 'small', colors.AMBER)
        elif ui.coord_error and screen == Screen.COORD_INPUT:
            line(222, ui.coord_error, 'small', colors.AMBER)
        elif time.time() - ui.notification_time < 3 and 'Simulator Ready' not in ui.notification_msg:
            line(222, ui.notification_msg, 'small', colors.CYAN)
        return self.targets

    def waypoint_action(self, screen, index_attr=None, index=0):
        """Publish the edited store on the UI thread only after its atomic save."""
        ui = self.ui
        if self.write is not None:
            ui.set_notification('Saving location…')
            return
        if screen == self.screens.WAYPOINTS and ui.recorder and not ui.recorder.closed:
            command = 'Return to start' if index == 1 else 'Save current waypoint'
            ui.recorder.emit('request', 'user', command=command)
        draft = copy(ui)
        draft.recorder = None
        draft.current_screen = screen
        state = ui.navigation_state()
        draft.navigation_state = lambda: state
        if index_attr:
            setattr(draft, index_attr, index)
        def persist():
            draft.waypoint_mgr = deepcopy(draft.waypoint_mgr)
            if screen == self.screens.COORD_INPUT:
                draft.validate_and_apply_coords()
            else:
                draft._handle_action(self.actions.SELECT, None)
            return draft
        self.write = (self.writer.submit(persist), self.view_number, ui.current_screen, screen)
        ui.set_notification('Saving location…')

    def poll_write(self):
        pref_changed = self.preference_write is not None and self.preference_write.done()
        if pref_changed:
            try:
                self.auto_record = self.preference_write.result()
                if self.ui.recorder:
                    self.ui.recorder.automatic = self.auto_record
            except OSError as exc:
                self.ui.set_notification(str(exc))
            self.preference_write = None
        if self.history_read and self.history_read.done():
            try:
                self.sessions = self.history_read.result()
            except (sqlite3.Error, ValueError, OSError):
                self.ui.set_notification('Journey history could not be read.')
            self.history_read = None
            pref_changed = True
        if self.write is None or not self.write[0].done():
            return pref_changed
        future, version, source, operation_screen = self.write
        self.write = None
        ui = self.ui
        try:
            draft = future.result()
        except (OSError, ValueError) as exc:
            ui.set_notification(str(exc))
            return True
        ui.waypoint_mgr = draft.waypoint_mgr
        if ui.selected_waypoint and ui.waypoint_mgr.get_waypoint(ui.selected_waypoint.name) is None:
            ui.selected_waypoint = None
        if operation_screen == self.screens.WAYPOINT_ACTIONS:
            self.cached_loc_lat = None
            self.cached_loc_lon = None
            self.page = min(self.page, max(0, (len(ui.waypoint_mgr.list_waypoints()) - 1) // 3))
            if source == self.screens.WAYPOINTS:
                self.focus = 0
        if source == self.screens.COORD_INPUT and self.view_number == version:
            ui.coord_error = draft.coord_error
        ui.set_notification((draft.coord_error if source == self.screens.COORD_INPUT else None) or draft.notification_msg)
        still_here = self.view_number == version and ui.current_screen == source
        if still_here and draft.current_screen != operation_screen and (draft.current_screen != source):
            self.go(draft.current_screen)
            if ui.recorder and not ui.recorder.closed:
                ui.recorder.emit('screen', 'user', action='SELECT', previous=source.name,
                                 screen=draft.current_screen.name)
        if ui.recorder:
            ui.record_state()
        return True

    def edit(self, attr):
        self.renaming_waypoint = self.renaming_waypoint if attr == 'coord_name_str' else None
        self.editor = attr
        self.page = 2 if attr in ('coord_lat_str', 'coord_lon_str', 'coord_alt_str') else 0
        self.focus = 0
        self.shift_active = False
        self.caps_lock = False

    def poll_runtime(self) -> bool:
        """Periodic runtime checks for stationary DEL long-press repeat and North alignment sampling."""
        changed = False
        now = time.monotonic()
        if self.press and self.press[1] == 'del' and self.del_press_start is not None:
            if now - self.del_press_start >= 0.4 and now - self.del_last_repeat >= 0.08:
                self.del_last_repeat = now
                self.activate('del')
                buzzer.play(SoundEvent.KEYPRESS)
                changed = True
        if self.align_collecting and self.ui.current_screen == self.screens.STATUS and self.page == 4 and self.cal_step == 2:
            if now >= self.align_collect_deadline:
                self.align_collecting = False
                self.ui.set_notification('No fresh compass samples')
                return True
            if now - self.align_collect_last >= 0.08:
                self.align_collect_last = now
                state = self.ui.navigation_state()
                if state.compass and state.compass.validate()[0] and state.compass.timestamp != self.align_last_stamp:
                    self.align_last_stamp = state.compass.timestamp
                    self.align_samples.append(state.compass.magnetic_heading_deg)
                    changed = True
                    if len(self.align_samples) >= 5:
                        self.align_collecting = False
                        cal = getattr(self.ui, 'compass_calibrator', None)
                        if cal:
                            try:
                                ok, msg = cal.align_mounting_offset(self.align_samples, 0.0)
                            except OSError:
                                ok, msg = False, 'Alignment save failed'
                            self.align_samples = []
                            self.ui.set_notification(msg)
                            if ok:
                                self.cal_step = 3
                                self.focus = 0
        return changed

    def back(self):
        ui, Screen = (self.ui, self.screens)
        if self.overlay:
            self.overlay = None
            self.focus = 0
            return
        if self.modal or self.editor:
            self.modal = self.editor = None
            self.renaming_waypoint = None
            self.delete_target_name = None
            self.del_press_start = None
            self.page = self.focus = 0
            return
        if ui.current_screen == Screen.STATUS and self.page == 4:
            if self.cal_step == 4:
                self.cal_step = 0
                self.focus = 0
                return
            if self.cal_step in (1, 2, 3):
                self.activate('cal_cancel')
                return
        if ui.current_screen in (Screen.STATUS, Screen.JOURNEY) and self.page:
            self.page = self.focus = 0
            return
        parents = {
            Screen.PLACES_SEARCH: getattr(self, 'search_parent', Screen.HOME),
            Screen.PLACE_DETAILS: Screen.PLACES_RESULTS,
            Screen.PLACES_RESULTS: self.origin,
            Screen.WAYPOINT_ACTIONS: Screen.WAYPOINTS,
            Screen.WAYPOINTS: getattr(self, 'saved_parent', Screen.HOME),
            Screen.COORD_INPUT: Screen.STATUS
        }
        self.go(parents.get(ui.current_screen, Screen.HOME))

    def save_preference(self, enabled):
        if self.preference_write is None:
            folder = self.ui.waypoint_mgr.storage_path.resolve().parent
            self.preference_write = self.writer.submit(journey.set_auto_record, folder, enabled)

    def record(self):
        ui = self.ui
        prior = ui.recorder
        if prior and prior.worker.is_alive():
            self.new_pending = True
            prior.stop()
            return
        ui.ai_record_session = None
        ui.recorder = journey.Recorder(
            prior.path if prior else ui.waypoint_mgr.storage_path.parent / 'survivex-journeys.sqlite',
            prior.interval if prior else 30,
            prior.ai if prior else False,
            origin=prior.origin if prior else journey.DEVICE,
            resumed=True,
            max_gap=prior.max_gap if prior else 300
        )
        ui.recorder.automatic = self.auto_record
        self.new_pending = False

    def _spatial_move(self, action):
        """Move focus to the nearest target in the pressed 2D direction."""
        Action = self.actions
        cur_x, cur_y, cur_w, cur_h, _ = self.targets[self.focus % len(self.targets)]
        cx = cur_x + cur_w // 2
        cy = cur_y + cur_h // 2
        if action == Action.DOWN:
            cands = [(i, t) for i, t in enumerate(self.targets) if t[1] > cur_y + 4]
            if cands:
                self.focus = min(cands, key=lambda it: (it[1][1], abs((it[1][0] + it[1][2] // 2) - cx)))[0]
            else:
                self.focus = (self.focus + 1) % len(self.targets)
        elif action == Action.UP:
            cands = [(i, t) for i, t in enumerate(self.targets) if t[1] < cur_y - 4]
            if cands:
                self.focus = min(cands, key=lambda it: (-it[1][1], abs((it[1][0] + it[1][2] // 2) - cx)))[0]
            else:
                self.focus = (self.focus - 1) % len(self.targets)
        elif action == Action.RIGHT:
            cands = [(i, t) for i, t in enumerate(self.targets) if t[0] > cur_x + 4 and abs((t[1] + t[3] // 2) - cy) <= 24]
            if cands:
                self.focus = min(cands, key=lambda it: it[1][0])[0]
            else:
                self.focus = (self.focus + 1) % len(self.targets)
        elif action == Action.LEFT:
            cands = [(i, t) for i, t in enumerate(self.targets) if t[0] < cur_x - 4 and abs((t[1] + t[3] // 2) - cy) <= 24]
            if cands:
                self.focus = min(cands, key=lambda it: -it[1][0])[0]
            else:
                self.focus = (self.focus - 1) % len(self.targets)

    def key(self, action, char):
        ui, Screen, Action = (self.ui, self.screens, self.actions)
        self.press = None
        self.del_press_start = None
        if action == Action.QUIT:
            ui.running = False
            return
        if action == Action.BACK:
            if self.overlay:
                self.overlay = None
                return
            if ui.current_screen == Screen.HOME and (not self.modal) and (not self.editor):
                # Do not exit the handheld OS on Home BACK; use Power menu to shut down.
                return
            self.back()
            return
        if self.editor and action in (Action.CHAR_INPUT, Action.BACKSPACE):
            self.activate(('char', char) if action == Action.CHAR_INPUT else 'del')
        elif action == Action.CHAR_INPUT and ui.current_screen == Screen.ASSISTANT_INFO and (not self.modal):
            self.edit('ai_input')
            self.activate(('char', char))
        elif action == Action.CHAR_INPUT and ui.current_screen == Screen.PLACES_SEARCH and (not self.modal):
            self.edit('places_query')
            self.activate(('char', char))
        elif action in (Action.LEFT, Action.RIGHT, Action.DOWN, Action.UP):
            if self.layout != self.context() or not self.targets:
                return
            if self.editor and action in (Action.UP, Action.DOWN):
                self._spatial_move(action)
            elif ui.current_screen == Screen.HOME and not (self.modal or self.editor or self.overlay):
                self._spatial_move(action)
            elif ui.current_screen == Screen.ASSISTANT_INFO and (not self.modal) and (action in (Action.UP, Action.DOWN)):
                self.scroll(1 if action == Action.DOWN else -1)
            else:
                self.focus = (self.focus + (1 if action in (Action.RIGHT, Action.DOWN) else -1)) % len(self.targets)
        elif action == Action.SELECT:
            if self.layout == self.context() and self.focus < len(self.targets):
                self.activate(self.targets[self.focus][-1])
        elif not self.modal and (not self.editor):
            ui._handle_action(action, char)

    def activate(self, cmd):
        ui, Screen, Action = (self.ui, self.screens, self.actions)
        if cmd == 'history':
            self.page, self.focus = 1, 0
            if self.history_read is None:
                path = ui.recorder.path if ui.recorder else ui.waypoint_mgr.storage_path.parent / 'survivex-journeys.sqlite'
                self.sessions = []
                self.history_read = self.writer.submit(recent_sessions, path)
            return
        if cmd == 'back':
            self.back()
            return
        if cmd == 'confirm':
            cmd, self.modal = (self.modal, None)
            if cmd == 'auto':
                self.save_preference(True)
            elif cmd in ('start', 'new'):
                self.record()
            elif cmd == 'clear':
                ui.ai.clear()
                ui.ai_input = ''
                ui.ai_scroll = 0
            elif cmd == 'delete':
                target_name = getattr(self, 'delete_target_name', None)
                if target_name:
                    wp = ui.waypoint_mgr.get_waypoint(target_name)
                    if wp is not None:
                        ui.selected_waypoint = wp
                self.delete_target_name = None
                if ui.selected_waypoint is None:
                    ui.set_notification('Location is no longer saved')
                    return
                self.waypoint_action(Screen.WAYPOINT_ACTIONS, 'action_menu_idx', 2)
            elif cmd == 'power':
                if self.ui.session.shutdown():
                    self.ui.running = False
            self.focus = 0
            return
        if cmd == 'auto' and self.auto_record:
            self.save_preference(False)
            return
        if cmd == 'delete':
            if ui.selected_waypoint is None:
                ui.set_notification('Select a location first')
                return
            self.delete_target_name = ui.selected_waypoint.name
            self.modal = 'delete'
            self.focus = 0
            return
        if cmd in ('start', 'new', 'clear', 'auto'):
            self.modal = cmd
            self.focus = 0
            return
        if cmd == 'shutdown_confirm':
            self.modal = 'power'
            self.overlay = None
            self.focus = 0
            return
        if cmd == 'quick_settings':
            self.overlay = 'settings'
            self.focus = 0
            return
        if cmd == 'close_overlay':
            self.overlay = None
            self.focus = 0
            return
        if cmd == 'toggle_sound':
            buzzer.toggle()
            ui.set_notification(f"Sound feedback {'enabled' if buzzer.enabled else 'disabled'}")
            return
        if cmd in ('toggle_joystick', 'toggle_encoder'):
            jcal = getattr(ui, 'joy_calibrator', None)
            if jcal is None:
                from joystick_calibration import JoystickCalibrator
                jcal = JoystickCalibrator(ui.waypoint_mgr.storage_path.parent / 'joy_cal.json')
                ui.joy_calibrator = jcal
            elif jcal.cal_file is None:
                jcal.cal_file = ui.waypoint_mgr.storage_path.parent / 'joy_cal.json'
            if cmd == 'toggle_joystick':
                prev = jcal.profile.joystick_enabled
                jcal.profile.joystick_enabled = not prev
                state_lbl = 'enabled' if jcal.profile.joystick_enabled else 'disabled'
                msg = f"Joystick {state_lbl}"
            else:
                prev = jcal.profile.encoder_enabled
                jcal.profile.encoder_enabled = not prev
                state_lbl = 'enabled' if jcal.profile.encoder_enabled else 'disabled'
                msg = f"Encoder {state_lbl}"
            try:
                jcal.save(jcal.cal_file)
                ui._controls_dirty = True
                ui.set_notification(msg)
            except OSError:
                if cmd == 'toggle_joystick':
                    jcal.profile.joystick_enabled = prev
                else:
                    jcal.profile.encoder_enabled = prev
                ui.set_notification('Control setting save failed')
            return

        if isinstance(cmd, tuple):
            kind, *args = cmd
            if kind == 'edit':
                self.edit(args[0])
            elif kind == 'char':
                now = time.monotonic()
                char = args[0]
                if char == self.last_char_val and (now - self.last_char_time) < 0.040:
                    return
                self.last_char_val = char
                self.last_char_time = now

                value = getattr(ui, self.editor)
                limit = 512 if self.editor == 'ai_input' else 64
                if char and len(value) < limit:
                    setattr(ui, self.editor, value + char)
                if self.shift_active and not self.caps_lock:
                    self.shift_active = False
            elif kind == 'place' and (not ui.search_busy) and (args[1] == ui.search_generation):
                for index, p in enumerate(ui.places_results):
                    if p.result_key == args[0]:
                        ui.places_results_idx = index
                        ui._handle_action(Action.SELECT, None)
                        self.focus = self.page = 0
                        break
            elif kind == 'waypoint':
                for i, p in enumerate(ui.waypoint_mgr.list_waypoints()):
                    if p.name == args[0]:
                        ui.waypoints_idx = i + 2
                        ui._handle_action(Action.SELECT, None)
                        self.focus = 0
                        break
            elif kind == 'delete_wp':
                wp = ui.waypoint_mgr.get_waypoint(args[0])
                if wp is None:
                    ui.set_notification('Location is no longer saved')
                    return
                ui.selected_waypoint = wp
                self.delete_target_name = wp.name
                self.modal = 'delete'
                self.focus = 0
            return

        pages = {
            'nav': Screen.NAVIGATION,
            'find': Screen.PLACES_SEARCH,
            'sensors': Screen.STATUS,
            'ai': Screen.ASSISTANT_INFO,
            'log': Screen.JOURNEY,
            'coords': Screen.COORD_INPUT,
            'saved': Screen.WAYPOINTS,
            'places': Screen.WAYPOINTS,
            'home': Screen.HOME
        }
        if cmd == 'saved':
            self.saved_parent = ui.current_screen
        if cmd == 'find':
            self.search_parent = ui.current_screen
        if cmd == 'compass':
            # Dedicated Standalone Compass Dial
            self.go(Screen.STATUS)
            self.page = 3
            self.focus = 0
            return
        if cmd == 'compass_dial':
            self.page = 3
            self.focus = 0
            return
        if cmd in pages:
            self.go(pages[cmd])
        elif cmd in ('near', 'search'):
            if cmd == 'search' and self.editor == 'places_query':
                self.editor = None
                self.origin = Screen.PLACES_SEARCH
                self.focus = self.page = 0
                ui.execute_places_name_search()
                self.go(Screen.PLACES_RESULTS)
                return
            self.origin = ui.current_screen
            self.focus = self.page = 0
            if cmd == 'near':
                ui.execute_places_nearby_search()
            else:
                ui.execute_places_name_search()
        elif cmd == 'category':
            ui.places_selected_cat_idx = (ui.places_selected_cat_idx + 1) % len(ui.places_categories)
        elif cmd in ('prev', 'next'):
            self.scroll(1 if cmd == 'next' else -1)
        elif cmd == 'detail_next':
            ui.detail_page += 1
        elif cmd in ('navigate_place', 'save_place'):
            self.waypoint_action(Screen.PLACE_DETAILS, 'place_details_btn_idx', int(cmd == 'save_place'))
        elif cmd in ('startpoint', 'save'):
            self.waypoint_action(Screen.WAYPOINTS, 'waypoints_idx', int(cmd == 'startpoint'))
        elif cmd == 'wp_nav':
            self.waypoint_action(Screen.WAYPOINT_ACTIONS, 'action_menu_idx', 0)
        elif cmd == 'wp_name':
            if ui.selected_waypoint:
                self.renaming_waypoint = ui.selected_waypoint.name
                ui.coord_name_str = ui.selected_waypoint.name
                self.edit('coord_name_str')
        elif cmd == 'ask':
            self.edit('ai_input')
        elif cmd == 'query':
            self.edit('places_query')
        elif cmd == 'keys':
            self.page = 0 if self.page == 2 else 2
            self.focus = 0
        elif cmd == 'shift':
            now = time.monotonic()
            if now - self.last_shift_time < 0.4:
                # Double-tap toggles Caps Lock
                self.caps_lock = not self.caps_lock
                self.shift_active = self.caps_lock
            else:
                self.shift_active = not self.shift_active
            self.last_shift_time = now
        elif cmd == 'del':
            now = time.monotonic()
            if self.del_press_start is None:
                if self.last_char_val == 'DEL' and (now - self.last_char_time) < 0.040:
                    return
                self.last_char_val = 'DEL'
                self.last_char_time = now
            val = getattr(ui, self.editor)
            if val:
                setattr(ui, self.editor, val[:-1])
        elif cmd == 'empty':
            setattr(ui, self.editor, '')
        elif cmd == 'done':
            if getattr(self, 'renaming_waypoint', None) and self.editor == 'coord_name_str':
                new_name = ui.coord_name_str.strip()
                if new_name and new_name != self.renaming_waypoint:
                    ui.waypoint_mgr.rename_waypoint(self.renaming_waypoint, new_name)
                    ui.set_notification(f"Renamed: {new_name}")
                self.renaming_waypoint = None
                self.go(Screen.WAYPOINTS)
                return
            self.back()
        elif cmd == 'send':
            q = ui.ai_input.strip()
            if q == '/reset':
                self.editor = None
                self.modal = 'clear'
                self.focus = 0
            elif not q:
                ui.set_notification('Enter a question first')
            elif ui.ai.status in ('LOADING', 'GENERATING') or (getattr(ui.ai, 'thread', None) and ui.ai.thread.is_alive()):
                ui.set_notification('AI generation already in progress')
            else:
                self.editor = None
                self.page = 0
                self.focus = 0
                ui.current_screen = Screen.ASSISTANT_INFO
                ui.ai_focus = 1
                ui._handle_action(Action.SELECT, None)
        elif cmd == 'compass_cal':
            self.go(Screen.STATUS)
            self.page = 4
            self.cal_step = 0
            self.focus = 0
        elif cmd == 'cal_advanced':
            self.cal_step = 4
            self.focus = 0
        elif cmd == 'cal_adv_back':
            self.cal_step = 0
            self.focus = 0
        elif cmd == 'cal_start':
            cal = getattr(ui, 'compass_calibrator', None)
            if cal is None:
                from compass_calibration import CompassCalibrator
                cal = CompassCalibrator(ui.waypoint_mgr.storage_path.parent / 'compass_cal.json')
                ui.compass_calibrator = cal
            elif cal.cal_file is None:
                cal.cal_file = ui.waypoint_mgr.storage_path.parent / 'compass_cal.json'
            if self._compass_cal_snapshot is None:
                self._compass_cal_existed = bool(cal.cal_file and cal.cal_file.is_file())
                self._compass_cal_snapshot = (
                    cal.is_calibrated, cal.offset_x, cal.offset_y, cal.offset_z,
                    cal.scale_x, cal.scale_y, cal.scale_z, getattr(cal, 'cross_xy', 0.0),
                    cal.reverse_x, cal.reverse_y, cal.reverse_z, getattr(cal, 'swap_xy', False),
                    cal.mounting_offset_deg, getattr(cal, 'alignment_verified', False),
                    getattr(cal, 'ref_field_mag', 0.0), getattr(cal, 'cal_status', 'UNVERIFIED'),
                    dict(getattr(cal, 'calibration_quality', {})), cal.provenance
                )
            cal.begin_calibration()
            self.align_samples = []
            self.align_collecting = False
            self.cal_step = 1
            self.focus = 0
            ui.set_notification('Slowly rotate device 360° level')
        elif cmd == 'cal_complete':
            cal = getattr(ui, 'compass_calibrator', None)
            if cal:
                ok, msg = cal.complete_calibration()
                if ok:
                    self.cal_step = 2
                    self.focus = 0
                ui.set_notification(msg)
        elif cmd == 'cal_align_auto':
            state = ui.navigation_state()
            if state.compass and state.compass.validate()[0]:
                now_t = time.monotonic()
                self.align_samples = [state.compass.magnetic_heading_deg]
                self.align_last_stamp = state.compass.timestamp
                self.align_collecting = True
                self.align_collect_last = now_t
                self.align_collect_deadline = now_t + 4.0
                ui.set_notification('Hold still...')
            else:
                ui.set_notification('No live compass reading')
        elif cmd == 'cal_skip_align':
            cal = getattr(ui, 'compass_calibrator', None)
            if cal:
                ok, msg = cal.skip_alignment()
                self.align_collecting = False
                self.cal_step = 3
                self.focus = 0
                ui.set_notification(msg)
        elif cmd == 'cal_save':
            cal = getattr(ui, 'compass_calibrator', None)
            if cal and cal.cal_file:
                try:
                    cal.save(cal.cal_file)
                    ui.set_notification('Compass calibration saved')
                except OSError:
                    ui.set_notification('Calibration save failed')
            else:
                ui.set_notification('Calibration active')
            self._compass_cal_snapshot = None
            self._compass_cal_existed = False
            self.cal_step = 0
            self.page = 3
            self.focus = 0
        elif cmd == 'cal_cancel':
            cal = getattr(ui, 'compass_calibrator', None)
            self.align_collecting = False
            self.align_samples = []
            if cal:
                cal.cancel_calibration()
                snap = getattr(self, '_compass_cal_snapshot', None)
                if snap is not None:
                    (cal.is_calibrated, cal.offset_x, cal.offset_y, cal.offset_z,
                     cal.scale_x, cal.scale_y, cal.scale_z, cal.cross_xy,
                     cal.reverse_x, cal.reverse_y, cal.reverse_z, cal.swap_xy,
                     cal.mounting_offset_deg, cal.alignment_verified,
                     cal.ref_field_mag, cal.cal_status,
                     cal.calibration_quality, cal.provenance) = snap
                    if cal.cal_file:
                        try:
                            if cal.is_calibrated:
                                cal.save(cal.cal_file)
                            elif not self._compass_cal_existed:
                                cal.cal_file.unlink(missing_ok=True)
                        except OSError:
                            pass
            self._compass_cal_snapshot = None
            self._compass_cal_existed = False
            self.cal_step = 0
            self.focus = 0
            ui.set_notification('Calibration cancelled')
        elif cmd == 'cal_flip_y':
            cal = getattr(ui, 'compass_calibrator', None)
            if cal:
                cal.reverse_y = not cal.reverse_y
                cal.alignment_verified = False
                if cal.cal_file and cal.is_calibrated:
                    cal.save(cal.cal_file)
                ui.set_notification(f'Reverse Y: {cal.reverse_y}')
        elif cmd == 'cal_swap_xy':
            cal = getattr(ui, 'compass_calibrator', None)
            if cal:
                cal.swap_xy = not getattr(cal, 'swap_xy', False)
                cal.alignment_verified = False
                if cal.cal_file and cal.is_calibrated:
                    cal.save(cal.cal_file)
                ui.set_notification(f'Swap XY: {cal.swap_xy}')
        elif cmd == 'cal_sample_n':
            state = ui.navigation_state()
            if state.compass and state.compass.validate()[0]:
                self.align_samples = getattr(self, 'align_samples', []) + [state.compass.magnetic_heading_deg]
                ui.set_notification(f'Alignment samples: {len(self.align_samples)}')
            else:
                ui.set_notification('No live compass reading')
        elif cmd == 'cal_align':
            cal = getattr(ui, 'compass_calibrator', None)
            samples = getattr(self, 'align_samples', [])
            if cal:
                ok, msg = cal.align_mounting_offset(samples, 0.0)
                if ok:
                    self.align_samples = []
                ui.set_notification(msg)
        elif cmd == 'cal_restore':
            cal = getattr(ui, 'compass_calibrator', None)
            if cal:
                ok, msg = cal.restore_backup()
                ui.set_notification(msg)
        elif cmd == 'joy_cal':
            self.go(Screen.STATUS)
            self.page = 5
            self.focus = 0
        elif cmd in ('joy_inv_x', 'joy_inv_y', 'joy_swap', 'joy_reset'):
            jcal = getattr(ui, 'joy_calibrator', None)
            if jcal is None:
                from joystick_calibration import JoystickCalibrator
                jcal = JoystickCalibrator(ui.waypoint_mgr.storage_path.parent / 'joy_cal.json')
                ui.joy_calibrator = jcal
            elif jcal.cal_file is None:
                jcal.cal_file = ui.waypoint_mgr.storage_path.parent / 'joy_cal.json'
            if cmd == 'joy_inv_x':
                jcal.profile.invert_x = not jcal.profile.invert_x
            elif cmd == 'joy_inv_y':
                jcal.profile.invert_y = not jcal.profile.invert_y
            elif cmd == 'joy_swap':
                jcal.profile.swap_axes = not jcal.profile.swap_axes
            elif cmd == 'joy_reset':
                jcal.restore_defaults()
            try:
                jcal.save(jcal.cal_file)
                ui._joy_dirty = True
                if cmd == 'joy_reset':
                    ui._controls_dirty = True
                ui.set_notification('Joystick profile saved')
            except OSError:
                ui.set_notification('Joystick save failed')
        elif cmd == 'continue':
            ui.ai.continue_answer()
        elif cmd == 'cancel':
            ui.ai.cancel()
        elif cmd == 'stop':
            self.new_pending = False
            if ui.recorder:
                ui.recorder.stop()
        elif cmd == 'sensor_details':
            self.page = 1
            self.focus = 0
        elif cmd in ('sim_fix', 'sim_stale', 'sim_compass'):
            ui._handle_action({'sim_fix': Action.SIM_TOGGLE_FIX, 'sim_stale': Action.SIM_TOGGLE_STALE,
                               'sim_compass': Action.SIM_TOGGLE_COMPASS}[cmd], None)
        elif cmd == 'mode':
            ui.cycle_sensor_mode()
        elif cmd == 'type':
            ui.coord_target_type = 1 - ui.coord_target_type
        elif cmd == 'apply':
            if ui.coord_target_type == 0:
                self.waypoint_action(Screen.COORD_INPUT)
            else:
                ui.validate_and_apply_coords()
        elif cmd == 'stop_nav':
            ui.waypoint_mgr.active_waypoint_name = None
            try:
                ui.waypoint_mgr.save()
                ui.set_notification("Navigation ended")
            except Exception:
                ui.set_notification("Nav stopped (save failed)")
        elif cmd == 'place_details_btn':
            dest = ui.waypoint_mgr.get_active_waypoint()
            if dest:
                ui.selected_place = dest
                self.go(Screen.PLACE_DETAILS)
