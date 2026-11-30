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
BG = theme.BG
SURFACE = theme.SURFACE
EDGE = theme.EDGE
MUTED = theme.MUTED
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

        # 1. INVALID_SAMPLE: check NaN, bounds, magnetic anomalies
        if state.compass:
            h = state.compass.magnetic_heading_deg
            if not finite_number(h) or not (0.0 <= h < 360.0):
                return ("INVALID_SAMPLE", "Compass heading out of bounds")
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
        raw = state.true_heading if state.has_position else None
        stamp = state.compass.timestamp if raw is not None else None
        gap = self.heading_stamp is not None and stamp is not None and not 0 <= stamp - self.heading_stamp <= 5
        if raw is None or source != self.heading_source or self.display_heading is None or gap:
            self.display_heading = raw
        elif abs(relative_turn_angle_deg(raw, self.display_heading)) >= 1:
            self.display_heading = raw
        self.heading_stamp = stamp
        self.heading_source = source
        return self.display_heading

    def context(self):
        return (self.ui.current_screen, self.modal, self.editor, self.overlay, self.page)

    def go(self, screen):
        self.view_number += 1
        self.ui.current_screen = screen
        self.modal = self.editor = self.press = self.overlay = None
        self.page = 0
        self.focus = self.primary.index(screen) if screen in self.primary else 0

    def hit(self, x, y):
        if self.layout == self.context():
            # 1. Exact hitbox match
            for i, (left, top, w, h, cmd) in enumerate(self.targets):
                if left <= x < left + w and top <= y < top + h:
                    return (i, cmd)
            # 2. Tolerant match (3-pixel margin for button seams and edge touches)
            for i, (left, top, w, h, cmd) in enumerate(self.targets):
                if left - 3 <= x < left + w + 3 and top - 3 <= y < top + h + 3:
                    return (i, cmd)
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
            if self.press is None and now - self.last_up >= 0.03:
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
            if target == 'del' and self.del_press_start is not None:
                if now - self.del_press_start >= 0.4 and now - self.del_last_repeat >= 0.08:
                    self.del_last_repeat = now
                    self.activate('del')
                    buzzer.play(SoundEvent.KEYPRESS)
            return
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
                    self.focus = page
                    self.ui.handle_action(self.actions.SELECT)
                return
            if abs(y - sy) > 28 and abs(y - sy) > abs(x - sx):
                self.scroll(1 if y < sy else -1)
        elif target is not None and target == cmd:
            buzzer.play(SoundEvent.KEYPRESS)
            self.focus = index
            self.ui.handle_action(self.actions.SELECT)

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

        primary = screen in self.primary and not (self.editor or self.modal or self.overlay or self.page)
        tab = self.primary.index(screen) if screen in self.primary else 0
        accent, tint = EMBER, SURFACE

        def line(y, text, size='med', color=None, x=8, width=304):
            display.draw_text(x, y, display.fit_text(str(text), width, size), size=size, color=color or colors.TEXT_WHITE)

        def button(x, y, w, h, label, cmd, detail=None, prominent=False):
            selected = len(self.targets) == self.focus
            pressed = self.press and self.press[0] == self.context() and (self.press[1] == cmd) and (not self.press[-1])
            self.targets.append((x, y, w, h, cmd))
            is_prominent = prominent or (primary and cmd in ('ask', 'find', 'start', 'stop', 'sensor_details'))
            if is_prominent:
                capsule(display, x + 2, y + 2, w - 4, h - 4, CREAM if pressed or selected else accent)
                line(y + (h - 16) // 2, label, 'med', BLACK, x + 10, w - 20)
                return
            display.draw_rect(x, y, w, h, EDGE if pressed or selected else SURFACE,
                              border_color=accent if selected or pressed else None)
            size = 'large' if ((screen == Screen.HOME and detail is not None) or (self.editor and isinstance(cmd, tuple))) and (not self.modal) else 'med'
            top = y + (h - (18 if size == 'large' else 14)) // 2 if detail is None else y + 3
            line(top, label, size, colors.TEXT_WHITE, x + 5, w - 10)
            if detail is not None:
                if screen == Screen.HOME:
                    for i, part in enumerate(display.wrap_text(detail, w - 10, 'small')):
                        line(y + 22 + 12 * i, part, 'small', colors.CYAN, x + 5, w - 10)
                else:
                    line(y + 22, detail, 'small', colors.CYAN, x + 5, w - 10)

        def row(y, items, h=38):
            w = 312 // len(items)
            for i, (label, cmd) in enumerate(items):
                button(4 + i * w, y, w - 3, h, label, cmd)

        def back(title):
            line(9, title, 'large', colors.CYAN, width=236)
            button(250, 2, 66, 33, 'Back', 'back')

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

        # Render Header Tabs on secondary primary screens for horizontal swiping and direct navigation
        if primary and screen != Screen.HOME:
            for i, (label, command) in enumerate(TABS):
                ink = EMBER if tab == i else MUTED
                x = 80 * i
                self.targets.append((x, 0, 80, 35, command))
                pressed = self.press and self.press[1] == command and not self.press[-1]
                if i == tab or pressed or self.focus == i:
                    capsule(display, x + 2, 3, 76, 28, EDGE if pressed or (self.focus == i and i != tab) else SURFACE)
                # Single-stroke symbols survive the receiver's classic font fallback.
                paths = (((0, 0), (12, 0), (12, 8), (5, 8), (1, 12), (1, 8), (0, 8), (0, 0)),
                         ((0, 10), (5, 0), (12, 10), (5, 7), (0, 10)),
                         ((0, 2), (5, 4), (11, 1), (11, 11), (5, 13), (0, 11), (0, 2)),
                         ((0, 4), (4, 4), (6, 0), (8, 11), (10, 6), (13, 6)))
                for (ax, ay), (bx, by) in zip(paths[i], paths[i][1:]):
                    display.draw_line(x + 7 + ax, 10 + ay, x + 7 + bx, 10 + by, ink)
                line(10, label, 'med', ink if i == tab else colors.TEXT_WHITE, x + 25, 54)
                if i == tab:
                    display.draw_line(x + 29, 29, x + 51, 29, ink)

        # ----------------------------------------------------------------------
        # SCREEN RENDERING
        # ----------------------------------------------------------------------
        if self.modal:
            line(14, 'Confirm', 'large', colors.AMBER)
            prompt_map = {
                'auto': 'Record positions, searches and device actions automatically at each startup? AI text requires separate consent.',
                'clear': 'Clear the AI conversation and its constraints?',
                'new': 'End this journey and start another?',
                'start': 'Record positions, destinations, searches and actions on this device?',
                'delete': 'Delete this saved location?',
                'power': 'Power down SURVIVE-X safely? All databases will be flushed.'
            }
            for i, t in enumerate(display.wrap_text(prompt_map.get(self.modal, 'Confirm action?'), 300, 'med')):
                line(54 + i * 20, t)
            if self.modal in ('new', 'start'):
                line(128, 'AI text recording: ' + ('on (configured)' if rec and rec.ai else 'off'), 'small')
            row(167, [('Keep current', 'back'), ('Confirm', 'confirm')], 46)

        elif self.editor:
            # Fullscreen QWERTY Keyboard
            title_map = {'ai_input': 'Ask AI', 'places_query': 'Search place', 'coord_name_str': 'Waypoint name'}
            back(title_map.get(self.editor, 'Edit coordinate'))
            value = getattr(ui, self.editor)
            line(41, value[-34:] + '|')

            # Context-sensitive action button
            if self.editor == 'ai_input':
                submit_lbl, submit_cmd = 'Send', 'send'
            elif self.editor == 'places_query':
                submit_lbl, submit_cmd = 'Search', 'search'
            elif self.editor in ('coord_name_str', 'coord_lat_str', 'coord_lon_str', 'coord_alt_str'):
                submit_lbl, submit_cmd = 'Save', 'apply' if self.editor != 'coord_name_str' else 'done'
            else:
                submit_lbl, submit_cmd = 'Done', 'done'

            # Keyboard layout
            is_sym = self.page == 2
            if not is_sym:
                # QWERTY Letters
                r0 = "QWERTYUIOP"
                r1 = "ASDFGHJKL"
                r2 = "ZXCVBNM"
                # Row 0 (10 keys)
                for i, k in enumerate(r0):
                    char_val = k if (self.shift_active or self.caps_lock) else k.lower()
                    kx = 4 + i * 31
                    button(kx, 57, 29, 28, char_val, ('char', char_val))
                # Row 1 (9 keys)
                for i, k in enumerate(r1):
                    char_val = k if (self.shift_active or self.caps_lock) else k.lower()
                    kx = 19 + i * 31
                    button(kx, 88, 29, 28, char_val, ('char', char_val))
                # Row 2 (Shift, 7 letters, Del)
                shift_lbl = 'CAPS' if self.caps_lock else ('^' if self.shift_active else 'shf')
                button(4, 119, 36, 28, shift_lbl, 'shift')
                for i, k in enumerate(r2):
                    char_val = k if (self.shift_active or self.caps_lock) else k.lower()
                    kx = 43 + i * 33
                    button(kx, 119, 30, 28, char_val, ('char', char_val))
                button(276, 119, 40, 28, 'DEL', 'del')
                # Row 3 (123, Space, ., ,, Action)
                button(4, 150, 44, 28, '123', 'keys')
                button(51, 150, 140, 28, 'Space', ('char', ' '))
                button(194, 150, 28, 28, '.', ('char', '.'))
                button(225, 150, 28, 28, ',', ('char', ','))
                button(256, 150, 60, 28, submit_lbl, submit_cmd)
            else:
                # Numbers and Symbols
                n0 = "1234567890"
                n1 = "-/:;()$&@\""
                for i, k in enumerate(n0):
                    kx = 4 + i * 31
                    button(kx, 57, 29, 28, k, ('char', k))
                for i, k in enumerate(n1):
                    kx = 4 + i * 31
                    button(kx, 88, 29, 28, k, ('char', k))
                # Row 2: ABC, symbols, Del
                button(4, 119, 38, 28, 'ABC', 'keys')
                syms = "+=?!'#%"
                for i, k in enumerate(syms):
                    kx = 45 + i * 32
                    button(kx, 119, 30, 28, k, ('char', k))
                button(276, 119, 40, 28, 'DEL', 'del')
                # Row 3
                button(4, 150, 36, 28, '*', ('char', '*'))
                button(43, 150, 150, 28, 'Space', ('char', ' '))
                button(196, 150, 28, 28, '.', ('char', '.'))
                button(227, 150, 28, 28, ',', ('char', ','))
                button(258, 150, 58, 28, submit_lbl, submit_cmd)

            # Bottom helper row
            row(186, [('A–Z' if is_sym else '123', 'keys'), ('Space', ('char', ' ')),
                      ('DEL', 'del'), ('Clear', 'empty'), ('Done', 'done')], 33)

        elif screen == Screen.HOME:
            # ==================================================================
            # TACTICAL COMMAND CENTRE HOMEPAGE (Stage 6.2.1)
            # ==================================================================
            # 1. Header Bar (y=0..24)
            line(4, 'SURVIVE-X', 'large', TEXT_WHITE, x=8, width=120)

            # GNSS fix indicator badge (Strict Runtime State Fidelity)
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
            theme.draw_badge(display, 130, 4, gnss_badge_text, gnss_badge_color)

            # Compass indicator badge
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
            theme.draw_badge(display, 185, 4, comp_badge_text, comp_badge_color)

            # Recording badge (strict runtime status)
            if recording == 'On':
                theme.draw_badge(display, 260, 4, 'REC', RED)
            elif recording == 'Warning':
                theme.draw_badge(display, 255, 4, 'REC !', AMBER)
            elif recording == 'Starting':
                theme.draw_badge(display, 250, 4, 'REC...', AMBER)

            # 2. Live Info Dashboard / Telemetry Cards (y=26..66, height=38)
            # Left Card: Compass / Heading
            h_pressed = self.press and self.press[1] == 'compass' and not self.press[-1]
            h_sel = len(self.targets) == self.focus
            self.targets.append((4, 26, 152, 38, 'compass'))
            theme.draw_card(display, 4, 26, 152, 38, fill=PANEL if h_sel else SURFACE,
                            border_color=CREAM if h_pressed else (CYAN if h_sel else EDGE),
                            focused=h_sel, pressed=h_pressed)
            theme.draw_icon(display, 'compass', 16, 45, EMBER if h_sel else CYAN)
            heading_val = self.update_heading(state)
            cardinal = cardinal_direction(heading_val)
            h_str = f"{heading_val:03.0f}° {cardinal}" if heading_val is not None else "---° N/A"
            display.draw_text(30, 31, h_str, size='large', color=TEXT_WHITE)
            display.draw_text(30, 49, "Tactical Compass", size='small', color=CYAN if h_sel else MUTED)

            # Right Card: GNSS / Nearest Named Location (Cached 50m / 30s)
            p_pressed = self.press and self.press[1] == 'nav' and not self.press[-1]
            p_sel = len(self.targets) == self.focus
            self.targets.append((164, 26, 152, 38, 'nav'))
            theme.draw_card(display, 164, 26, 152, 38, fill=PANEL if p_sel else SURFACE,
                            border_color=CREAM if p_pressed else (CYAN if p_sel else EDGE),
                            focused=p_sel, pressed=p_pressed)
            theme.draw_icon(display, 'nav', 176, 45, EMBER if p_sel else CYAN)

            loc_name, loc_detail, loc_color = self.get_nearest_location(state)
            display.draw_text(190, 31, display.fit_text(loc_name, 120, 'med'), size='med', color=loc_color)
            display.draw_text(190, 49, display.fit_text(loc_detail, 120, 'small'), size='small', color=CYAN if p_sel else MUTED)

            # 3. 6-Tile Tactical Command Grid (y=68..202)
            ai_subtitle = ui.ai.status
            if ui.ai.status == 'READY':
                model_path = getattr(ui.ai, 'model', '')
                if model_path and not os.path.exists(model_path):
                    ai_subtitle = 'NO MODEL'
                else:
                    ai_subtitle = 'Qwen3.5 Ready'

            tiles = [
                # Row 0
                (4, 68, 100, 64, 'Survival AI', ai_subtitle, 'ai', 'ai'),
                (110, 68, 100, 64, 'Navigation', dest.display_name if dest else 'Free Nav', 'nav', 'nav'),
                (216, 68, 100, 64, 'Compass', f"{heading_val:03.0f}° True" if heading_val is not None else 'Calibrate', 'compass', 'compass'),
                # Row 1
                (4, 136, 100, 64, 'Places', f"{len(ui.waypoint_mgr.list_waypoints())} Saved", 'places', 'places'),
                (110, 136, 100, 64, 'Black Box', 'REC: ON' if recording == 'On' else 'Standby', 'blackbox', 'log'),
                (216, 136, 100, 64, 'System', 'Sensors & Diag', 'system', 'sensors'),
            ]

            for tx, ty, tw, th, title, subtitle, icon_name, cmd in tiles:
                tile_idx = len(self.targets)
                is_focused = tile_idx == self.focus
                is_pressed = self.press and self.press[1] == cmd and not self.press[-1]
                self.targets.append((tx, ty, tw, th, cmd))
                theme.draw_tile(display, tx, ty, tw, th, title=title, subtitle=subtitle,
                                icon_name=icon_name, focused=is_focused, pressed=is_pressed)

            # 4. Bottom Status & Quick-Control Bar (y=204..238)
            display.draw_rect(4, 204, 312, 32, SURFACE, border_color=EDGE)
            display.draw_text(10, 209, "100% OFFLINE", size='small', color=GREEN)
            rec_status = f"REC: {recording.upper()}" + (f" [{rec.id[:6]}]" if rec and not rec.closed and getattr(rec, 'id', None) else "")
            display.draw_text(10, 221, rec_status, size='small', color=EMBER if recording == 'On' else MUTED)

            # Quick Settings Button
            btn_idx = len(self.targets)
            btn_sel = btn_idx == self.focus
            btn_pressed = self.press and self.press[1] == 'quick_settings' and not self.press[-1]
            self.targets.append((206, 207, 106, 26, 'quick_settings'))
            display.draw_rect(206, 207, 106, 26, PANEL if btn_sel else SURFACE,
                              border_color=CREAM if btn_pressed else (CYAN if btn_sel else EDGE))
            theme.draw_icon(display, 'settings', 218, 220, EMBER if btn_sel else CYAN)
            display.draw_text(230, 213, "SETTINGS", size='med', color=CREAM if btn_pressed else TEXT_WHITE)

        elif screen == Screen.NAVIGATION and ghost and ghost.mode.name != 'GNSS_ACTIVE':
            line(39, ghost.mode.value.replace('_', ' '), 'med', colors.CYAN)
            age = 0 if ghost.fix_time is None else max(0, ghost.last_tick - ghost.fix_time)
            warning = ('Checking returning fixes' if ghost.candidate else
                       'GPS LOST — ESTIMATED POSITION' if ghost.estimate else
                       'GPS LOST — NO LIVE POSITION' if ghost.trusted else 'Waiting for trusted GNSS')
            line(57, warning, 'med', colors.AMBER)
            fixed = (ghost.trusted.lat, ghost.trusted.lon) if ghost.trusted else None
            line(78, 'Last GNSS   ' + ('%.5f, %.5f' % fixed if fixed else 'unavailable'), 'small')
            line(92, 'PDR estimate   ' + ('%.5f, %.5f' % ghost.estimate if ghost.estimate else 'unavailable'), 'small')
            motion_seen = ghost.steps or ghost.gait.last is not None and ghost.health != 'Motion unavailable'
            duration = f'{age:.0f} s since fix' if fixed else 'No fix yet'
            progress = f'{ghost.steps} steps / ~{ghost.distance:.1f} m sampled' if fixed and motion_seen else 'Distance unknown'
            line(106, duration + '   ' + progress, 'small')
            line(120, f'Stride {ghost.stride:.2f} m   Model radius ' + (f'{ghost.radius:.1f} m' if fixed else 'unknown'), 'small')
            reliable = ghost.alignment is not None and ghost.gait.heading is not None
            line(134, ('Course aligned' if reliable else 'HEADING UNRELIABLE') + ' | ' + (ghost.health or 'No motion input'), 'small')
            if ghost.radius >= ghost.limit:
                line(148, 'POSITION UNCERTAINTY HIGH', 'small', colors.AMBER)
            bearing = ghost.bearing(dest)
            line(164, 'NAVIGATION GUIDANCE SUSPENDED' if bearing is None else f'Est. direct bearing {bearing:.0f}° true', 'med', colors.AMBER)
            row(184, [('Change' if dest else 'Find dest', 'find'), ('To start', 'startpoint'), ('Nearby', 'near'), ('Save point', 'save')], 34)
            if not (rec and (rec.error or rec.degraded)) and time.time() - ui.notification_time >= 3:
                line(220, 'Direct estimate only. Terrain unknown.', 'small', colors.AMBER)

        elif screen == Screen.NAVIGATION:
            # Fullscreen Navigation Screen (Stage 6.2.3)
            display.draw_line(8, 145, 311, 145, EDGE)
            sol = state.to_destination(dest)
            title = dest.display_name if dest else 'No destination'
            if dest and dest.source == 'GeoNames' and dest.provenance:
                title = ' | '.join(filter(None, (title, dest.provenance.get('region_id'))))
            line(40, ' '.join(title.split()), 'large', colors.TEXT_WHITE)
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

            if angle is not None:
                for x, y, dx, dy in ((259, 56, 0, 5), (303, 100, -5, 0), (259, 144, 0, -5), (215, 100, 5, 0)):
                    display.draw_line(x, y, x + dx, y + dy, CREAM)
            preview = ui.live_sensors.experimental_heading() if gps.sensor_mode.name == 'PHONE' and state.true_heading is None else None
            if preview is not None:
                display.draw_nav_arrow(259, 100, 40, relative_turn_angle_deg(0, preview), 'OK', 'NORTH')
            else:
                display.draw_nav_arrow(259, 100, 40, angle, sol.status.name, arrow_label)

            distance = 'Distance unavailable' if sol.distance_m is None else f'{sol.distance_m / 1000:.2f} km' if sol.distance_m >= 1000 else f'{sol.distance_m:.0f} m'
            line(62, distance, 'huge' if sol.distance_m is not None else 'med', x=12, width=194)
            line(92, 'Bearing ' + ('unavailable' if sol.bearing_deg is None else f'{sol.bearing_deg:.1f}° true'), 'med', x=12, width=200)
            if angle is None:
                line(109, f"[{diag_reason}] {arrow_label.replace('_', ' ')}", 'med', colors.AMBER, 12, 202)
            else:
                line(109, f'North preview  {preview:.0f}°' if preview is not None else arrow_label.replace('_', ' '), 'med', accent, 12, 202)
            line(128, 'Accuracy ' + ('unknown' if gps.accuracy_m is None or not state.has_position else f'±{gps.accuracy_m:g} m'), 'small', x=12, width=200)
            line(149, 'PHONE COMPASS — EXPERIMENTAL' if preview is not None else ('GPS REACQUIRED' if ghost and ghost.last_tick - ghost.corrected < 5 else ghost.mode.value if ghost else gps_status) + (' | PHONE COMPASS ' if gps.sensor_mode.name == 'PHONE' else ' | Compass ') + compass, 'small')
            position = f'{gps.lat:+.5f}, {gps.lon:+.5f}' if state.has_position else 'Acquiring GPS'
            if not state.has_position and ui.last_fix and gps.sensor_mode.name in ('LIVE_GNSS', 'PHONE'):
                position = 'Acquiring GPS | Last: %.4f, %.4f' % ui.last_fix
            if preview is not None:
                position = 'PHONE GPS  ' + position
            line(166, position + (f'  Q {gps.fix_quality}' if state.has_position and gps.fix_quality else ''), 'small')
            guidance = 'Straight-line distance and bearing only.' if dest and dest.source == 'GeoNames' else 'Straight line only. Ignores trails and terrain.'
            if not state.has_position:
                if gps.sensor_mode.name == 'MANUAL':
                    guidance = 'Enter coordinates in Device status or select GPS.'
                elif gps.sensor_mode.name == 'PHONE' and not gps.has_fix:
                    guidance = 'Check sharing, precise location and Wi-Fi.'
                elif gps.sensor_mode.name == 'SIMULATED' and not gps.has_fix:
                    guidance = 'DEMO fix lost. Toggle fix in Device status.'
                elif state.position_status.name == 'POOR_ACCURACY':
                    guidance = 'Poor GPS accuracy. Wait for a better fix.'
                elif ui.last_fix and gps.sensor_mode.name in ('LIVE_GNSS', 'PHONE'):
                    guidance = 'GPS lost. Last coordinates are historical.'
                else:
                    guidance = 'Searching for GPS. Check receiver and sky view.'
            elif sol.status.name == 'POSITION_UNCERTAIN':
                guidance = 'Accuracy insufficient. Wait for a better fix.'
            elif state.true_heading is None:
                guidance = 'Turn guidance paused. Check compass setup.'
            elif sol.distance_m is not None and sol.distance_m >= 1000000:
                guidance = 'Long distance. No walking route calculated.'
            if not (rec and (rec.error or rec.degraded)) and time.time() - ui.notification_time >= 3:
                line(220, guidance, 'small', colors.AMBER)
            row(184, [('Find dest' if not dest else 'Change', 'find'), ('To start', 'startpoint'), ('Nearby', 'near'), ('Save point', 'save')], 34)

        elif screen == Screen.PLACES_SEARCH:
            back('Find a place')
            row(44, [(ui.places_query or 'Enter place name', 'query')], 44)
            row(96, [('Category: ' + (ui.places_categories[ui.places_selected_cat_idx] or 'All'), 'category')], 40)
            row(149, [('Search names', 'search'), ('Search nearby', 'near')], 44)
            line(198, ui.world_status + '  |  Name, region, country', 'small')

        elif screen in (Screen.PLACES_RESULTS, Screen.WAYPOINTS):
            places = screen == Screen.PLACES_RESULTS
            back('Search results' if places else 'Saved locations')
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
                    button(4, 40 + i * 41, 309, 40, label, ('place', p.result_key, ui.search_generation), detail)
                else:
                    row(40 + i * 41, [(p.display_name, ('waypoint', p.name))], 40)
            if not items:
                empty = ui.places_outcome if places else 'No saved locations'
                if places and ui.nearby_radius is not None and ui.places_is_outside_coverage:
                    empty = 'No regional coverage here'
                line(63, 'Searching…' if places and ui.search_busy else empty)
                if places and not ui.search_busy:
                    line(88, 'Go Back. Try another name or a wider category.', 'small')
            if places:
                poi_status = 'Regional POIs: ' + ui.places_coverage
                if ui.nearby_radius is not None and ui.places_is_outside_coverage:
                    poi_status = 'Outside mapped POI coverage'
                global_search = ui.nearby_radius is None and ui.places_categories[ui.places_selected_cat_idx] in (None, 'settlement')
                line(163, ui.world_status if global_search else poi_status, 'small')
            paging = [('Previous', 'prev'), (f'{self.page + 1} / {max(1, (len(items) + 2) // 3)}   Next', 'next')]
            if not places:
                paging.append(('To start', 'startpoint'))
            row(179, paging)

        elif screen == Screen.PLACE_DETAILS:
            back('Place details')
            p = ui.selected_place
            if p:
                lines = display.wrap_text(p.display_name, 300, 'med')
                sol = state.to_destination(p)
                distance = 'Distance unavailable' if sol.distance_m is None else f'{sol.distance_m / 1000:.2f} km direct'
                bearing = '' if sol.bearing_deg is None else f' | {sol.bearing_deg:.1f}° true'
                pages = lines + [distance + bearing, p.category, p.source, f'{p.lat:+.5f}, {p.lon:+.5f}',
                                 p.region_id or p.admin_level or 'Region unknown', p.extracted_at or 'Date unknown',
                                 f'OSM {p.osm_type}/{p.osm_id}' if p.osm_id else 'Fixture use only',
                                 '© OpenStreetMap contributors' if p.osm_id else p.source]
                if p.catalog == 'global':
                    pages = lines + display.wrap_text(p.region_id or 'Country unspecified', 300, 'med') + [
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
                    line(43 + 19 * i, t)
                warning = 'Straight-line distance and bearing only.' if p.catalog == 'global' else 'Access and opening hours unverified.'
                line(112, warning, 'small', colors.AMBER)
                line(129, 'Direct guidance ignores terrain and trails.', 'small', colors.AMBER)
                controls = [('Navigate', 'navigate_place')]
                if p.catalog != 'saved':
                    controls.append(('Save place', 'save_place'))
                row(165, controls + [('Details >', 'detail_next')], 44)

        elif screen == Screen.ASSISTANT_INFO:
            # Survival AI Conversation Screen (Stage 6.2.4)
            line(41, 'Survival AI', 'large', colors.TEXT_WHITE)
            line(45, 'OFFLINE / ' + ui.ai.status, 'small', CREAM, 185, 130)
            welcome = not (ui.ai.messages or ui.ai.error or ui.ai_input) and ui.ai.status == 'READY'
            if not welcome:
                capsule(display, 4, 64, 312, 76, SURFACE)
            lines = []
            for role, message in ui.ai.messages:
                ink = CREAM if role == 'You' else colors.TEXT_WHITE
                lines.extend((role, t, ink) for t in display.wrap_text(role + ': ' + message, 292, 'med'))
            if ui.ai.error:
                lines.extend(('Error', t, colors.AMBER) for t in display.wrap_text(ui.ai.error, 292, 'med'))
            ui.ai_scroll = min(ui.ai_scroll, max(0, len(lines) - 4))
            end = len(lines) - ui.ai_scroll
            visible = lines[max(0, end - 4):end]
            if visible:
                line(64, visible[0][0].upper(), 'small', accent, 14, 292)
            for i, (_, t, ink) in enumerate(visible):
                line(77 + 15 * i, t, color=ink, x=14, width=292)
            if not lines and ui.ai.status in ('GENERATING', 'LOADING'):
                line(90, 'Preparing model...' if ui.ai.status == 'LOADING' else 'Writing reply...', 'large', x=14)
            elif not lines:
                line(76, 'What do you', 'huge', x=12, width=202)
                line(104, 'need to know?', 'huge', x=12, width=202)
                line(141, 'Private, on-device conversation', 'small', MUTED, 12)
                # Static beacon formed with RGB565-safe bands; no blur or timer.
                for width, height, glow in ((31, 54, (42, 17, 9)), (19, 64, (84, 30, 12)), (9, 74, (153, 54, 16)), (3, 80, EMBER)):
                    display.draw_rect(258 - width // 2, 116 - height // 2, width, height, glow)
                for width, height, glow in ((83, 9, (100, 37, 14)), (61, 5, EMBER), (31, 2, CREAM)):
                    display.draw_rect(258 - width // 2, 148 - height // 2, width, height, glow)
            row(165 if welcome else 145, [(ui.ai_input or 'Ask AI', 'ask')], 43 if welcome else 34)
            if not (rec and (rec.error or rec.degraded)) and (time.time() - ui.notification_time >= 3 or 'Simulator Ready' in ui.notification_msg):
                line(222, 'Model replies are unverified.', 'small')
            controls = []
            if ui.ai_input:
                controls.append(('Send', 'send'))
            if ui.ai.status in ('LOADING', 'GENERATING'):
                controls.append(('Cancel', 'cancel'))
            if getattr(ui.ai, 'can_continue', False):
                controls.append(('Continue', 'continue'))
            if ui.ai.messages or ui.ai_input or ui.ai.error:
                controls.append(('Clear', 'clear'))
            if controls:
                row(183, controls, 34)

        elif screen == Screen.JOURNEY:
            # Black Box / Journey Recorder Screen
            if self.page:
                back('Recent journeys')
                line(44, 'Latest four sessions on this device', 'small', accent)
                for i, (identity, count) in enumerate(self.sessions):
                    line(72 + i * 35, f'{identity[:12]}     {count} events')
                if not self.sessions:
                    line(88, 'Reading store...' if self.history_read else 'No sessions available.')
            else:
                line(42, 'Journey recorder', 'large')
                line(75, 'RECORDING', 'small', MUTED)
                line(90, 'Finishing...' if self.new_pending else recording.upper(), 'huge', accent)
                display.draw_line(121, 72, 121, 124, EDGE)
                last = getattr(rec, 'last_committed_at', None)
                line(74, 'LAST EVENT', 'small', MUTED, 134, 173)
                line(89, time.strftime('%H:%M:%S UTC', time.gmtime(last)) if last else 'No events yet',
                     'med', colors.TEXT_WHITE, 134, 176)
                free = getattr(rec, 'storage_free_bytes', None)
                info = f' | {free // 1048576:,} MiB free' if free is not None else ''
                line(117, 'AI text: ' + ('enabled' if rec and rec.ai else 'off') + info, 'small', MUTED, 134, 180)
                row(137, [('Auto-start: ' + ('on' if self.auto_record else 'off'), 'auto'), ('Saved places', 'saved'), ('History', 'history')], 32)
                controls = [('Stop', 'stop'), ('New journey', 'new')] if rec and (not rec.closed) else [('Start recording', 'start')]
                row(174, [('Cancel new journey', 'stop')] if self.new_pending else controls, 42)

        elif screen == Screen.STATUS:
            # System & Sensors Screen
            if self.page == 3:
                # Standalone Tactical Compass Dial (Stage 6.2.2)
                back('Tactical Compass')
                cx, cy, radius = 160, 95, 48
                # Compass Dial Ring
                display.draw_rect(cx - radius - 2, cy - radius - 2, (radius + 2) * 2, (radius + 2) * 2, SURFACE, border_color=CYAN)
                display.draw_rect(cx - radius + 4, cy - radius + 4, (radius - 4) * 2, (radius - 4) * 2, BLACK)

                # Cardinal markings
                display.draw_text(cx - 3, cy - radius + 6, 'N', size='med', color=RED)
                display.draw_text(cx - 3, cy + radius - 15, 'S', size='med', color=MUTED)
                display.draw_text(cx + radius - 14, cy - 6, 'E', size='med', color=MUTED)
                display.draw_text(cx - radius + 7, cy - 6, 'W', size='med', color=MUTED)

                # Needle pointer
                raw_h = self.update_heading(state)
                card = cardinal_direction(raw_h)
                if raw_h is not None:
                    rad = math.radians(raw_h)
                    nx = int(cx + (radius - 16) * math.sin(rad))
                    ny = int(cy - (radius - 16) * math.cos(rad))
                    display.draw_line(cx, cy, nx, ny, EMBER)
                    display.draw_line(cx - 1, cy, nx - 1, ny, EMBER)
                    # South counter-needle
                    sx = int(cx - (radius - 24) * math.sin(rad))
                    sy = int(cy + (radius - 24) * math.cos(rad))
                    display.draw_line(cx, cy, sx, sy, MUTED)

                # Readouts
                h_str = f"{raw_h:05.1f}° True" if raw_h is not None else "COMPASS STALE"
                display.draw_text(16, 150, h_str, size='large', color=CYAN if raw_h is not None else AMBER)
                display.draw_text(16, 170, f"Bearing: {card}", size='med', color=TEXT_WHITE)

                decl = ui.declination_deg if gps.sensor_mode.name == 'SIMULATED' else ui.live_declination
                display.draw_text(160, 152, f"Declination: {decl:+g}°" if decl is not None else "Decl: Auto", size='small', color=MUTED)
                status_txt = "Calibrated (13Hz)" if state.compass and state.compass.is_calibrated else "Uncalibrated"
                display.draw_text(160, 170, f"Health: {status_txt}", size='small', color=GREEN if state.compass and state.compass.is_calibrated else AMBER)

                row(194, [('Sensor details', 'sensor_details'), ('Overview', 'back')], 34)

            elif self.page == 1:
                back('Sensor details')
                line(43, gps_status, 'med', colors.CYAN)
                line(66, 'Altitude: ' + (f'{gps.altitude_m:g} m' if state.has_position and gps.altitude_m is not None else 'unknown'))
                line(87, 'Satellites: ' + str(gps.satellites if gps.satellites is not None else 'unknown') +
                     '   HDOP: ' + str(gps.hdop if state.has_position and gps.hdop is not None else 'unknown'))
                declination = ui.declination_deg if gps.sensor_mode.name == 'SIMULATED' else ui.live_declination
                line(110, 'Declination: ' + (f'{declination:+g}°' if declination is not None else 'unknown'))
                if state.compass and state.compass.validate()[0]:
                    line(132, f'Magnetic heading: {state.compass.magnetic_heading_deg:g}°')
                button(4, 145, 309, 28, 'Hold 2s to close device session', 'power')
                if ghost:
                    line(178, f'Stride {ghost.stride:.2f} m | {len(ghost.history)} accepted windows', 'small')
                    line(196, 'Calibration storage unavailable' if ui.ghost.store.error else
                         f'Model stride spread {ghost.stride_sigma:.2f} m', 'small', MUTED)
                if gps.sensor_mode.name == 'SIMULATED':
                    row(174, [('Toggle fix', 'sim_fix'), ('Stale GPS', 'sim_stale'), ('Compass', 'sim_compass')], 42)
            else:
                line(40, 'Sensor overview', 'large')
                display.draw_line(8, 66, 312, 66, EDGE)
                display.draw_line(176, 74, 176, 127, EDGE)
                line(72, 'POSITION', 'small', accent, 10, 156)
                line(86, gps_status, 'med', x=10, width=157)
                coords = f'{gps.lat:+.5f}, {gps.lon:+.5f}' if state.has_position else 'Awaiting position'
                line(103, coords, 'small', x=10, width=157)
                line(117, 'Accuracy ' + (f'±{gps.accuracy_m:g} m' if state.has_position and gps.accuracy_m is not None else 'unknown'),
                     'small', x=10, width=157)
                line(72, 'COMPASS', 'small', accent, 185, 125)
                line(86, f'{state.true_heading:.0f}° true' if state.true_heading is not None else compass,
                     'large', x=185, width=125)
                source = 'PHONE COMPASS' if gps.sensor_mode.name == 'PHONE' else 'Demo compass' if gps.sensor_mode.name == 'SIMULATED' else ('Magnetic sensor' if state.compass else 'No sensor input')
                line(109, source, 'small', x=185, width=125)
                row(136, [('Recording ' + recording + '  |  Sensor details', 'sensor_details')], 34)
                row(176, [('Mode', 'mode'), ('Coordinates', 'coords'), ('Saved places', 'saved')], 40)

        elif screen == Screen.COORD_INPUT:
            back('Coordinates')
            row(41, [('Set ' + ('destination' if ui.coord_target_type == 0 else 'current position'), 'type')], 32)
            for y, fields in [(78, [('Lat', 'coord_lat_str'), ('Lon', 'coord_lon_str')]), (123, [('Name', 'coord_name_str'), ('Alt', 'coord_alt_str')])]:
                row(y, [(lbl + ' ' + getattr(ui, attr), ('edit', attr)) for lbl, attr in fields], 40)
            row(171, [('Apply', 'apply')])

        elif screen == Screen.WAYPOINT_ACTIONS:
            back('Saved location')
            line(48, ui.selected_waypoint.display_name)
            row(82, [('Navigate', 'wp_nav'), ('Rename', 'wp_name')])
            row(142, [('Delete', 'delete')])

        # ----------------------------------------------------------------------
        # QUICK SETTINGS OVERLAY (Stage 6.2.6)
        # ----------------------------------------------------------------------
        if self.overlay == 'settings':
            # Semi-transparent modal card drawn on top of current view
            # Overlay intercepts all input: isolate targets to overlay controls
            self.targets = []
            display.draw_rect(16, 14, 288, 212, SURFACE, border_color=CYAN)
            display.draw_text(24, 20, "QUICK SETTINGS", size='large', color=CYAN)
            # Close button
            self.targets.append((272, 18, 26, 24, 'close_overlay'))
            display.draw_rect(272, 18, 26, 24, EDGE, border_color=MUTED)
            display.draw_text(280, 22, "X", size='med', color=TEXT_WHITE)

            # Audio toggle
            sound_lbl = "SOUND: ON" if buzzer.enabled else "SOUND: OFF"
            button(24, 52, 272, 34, sound_lbl, 'toggle_sound', prominent=buzzer.enabled)

            # Display brightness notice
            display.draw_rect(24, 94, 272, 34, PANEL, border_color=EDGE)
            display.draw_text(30, 98, "Display Backlight", size='med', color=TEXT_WHITE)
            display.draw_text(30, 114, "Hardware 3.3V Fixed (PWM not wired)", size='small', color=MUTED)

            # Sensor health summary
            display.draw_rect(24, 134, 272, 34, PANEL, border_color=EDGE)
            s_text = f"GNSS: {gps.sensor_mode.value} | Compass: {'13Hz' if state.true_heading else 'OFF'}"
            display.draw_text(30, 138, "Sensor Telemetry", size='med', color=TEXT_WHITE)
            display.draw_text(30, 154, s_text, size='small', color=CYAN)

            # Power off / close
            button(24, 178, 130, 36, "Shutdown", "shutdown_confirm")
            button(166, 178, 130, 36, "Close", "close_overlay")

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
        self.editor = attr
        self.page = 2 if attr in ('coord_lat_str', 'coord_lon_str', 'coord_alt_str') else 0
        self.focus = 0
        self.shift_active = False
        self.caps_lock = False

    def back(self):
        ui, Screen = (self.ui, self.screens)
        if self.overlay:
            self.overlay = None
            self.focus = 0
            return
        if self.modal or self.editor:
            self.modal = self.editor = None
            self.page = self.focus = 0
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

    def key(self, action, char):
        ui, Screen, Action = (self.ui, self.screens, self.actions)
        self.press = None
        if action == Action.QUIT:
            ui.running = False
            return
        if action == Action.BACK:
            if self.overlay:
                self.overlay = None
                return
            if ui.current_screen == Screen.HOME and (not self.modal):
                ui.running = False
            else:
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
                columns = 10
                self.focus = (self.focus + (columns if action == Action.DOWN else -columns)) % len(self.targets)
            elif ui.current_screen == Screen.HOME and action in (Action.UP, Action.DOWN, Action.LEFT, Action.RIGHT):
                # 6-Tile grid navigation (3 cols x 2 rows)
                if action == Action.DOWN:
                    self.focus = min(len(self.targets) - 1, self.focus + 3)
                elif action == Action.UP:
                    self.focus = max(0, self.focus - 3)
                elif action == Action.RIGHT:
                    self.focus = min(len(self.targets) - 1, self.focus + 1)
                elif action == Action.LEFT:
                    self.focus = max(0, self.focus - 1)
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
                self.waypoint_action(Screen.WAYPOINT_ACTIONS, 'action_menu_idx', 2)
            elif cmd == 'power':
                if self.ui.session.shutdown():
                    self.ui.running = False
            self.focus = 0
            return
        if cmd == 'auto' and self.auto_record:
            self.save_preference(False)
            return
        if cmd in ('start', 'new', 'clear', 'delete', 'auto'):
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
            if ui.ai_input.strip() == '/reset':
                self.modal = 'clear'
                self.focus = 0
            else:
                ui.ai_focus = 1
                ui._handle_action(Action.SELECT, None)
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
