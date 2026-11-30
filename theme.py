"""
SURVIVE-X — Tactical Theme & UI Styling
High-contrast outdoor palette and geometric drawing helpers for 320x240 TFT.
Strictly conforms to native 320x240 display boundaries.
"""

from enum import Enum, auto
from typing import Optional, Tuple

# ==============================================================================
# Palette Constants (Tactical Outdoor Dark Theme)
# ==============================================================================

BLACK = (0, 0, 0)
BG = (16, 20, 26)                # Deep tactical slate background
SURFACE = (24, 23, 22)           # Container card / surface background
PANEL = (25, 32, 42)             # Alternative container card background
PANEL_ALT = (32, 40, 52)         # Alternative panel background
EDGE = (58, 54, 52)              # Subtle panel border / divider
BORDER = (46, 58, 74)            # Container border
HEADER_BG = (22, 28, 36)         # Top header bar background
FOOTER_BG = (18, 24, 32)         # Bottom footer bar background
DIVIDER = (40, 50, 65)           # Header/footer divider line

TEXT_WHITE = (242, 246, 250)     # Crisp primary text
MUTED = (185, 179, 174)          # Secondary / label text (handheld original)
TEXT_MUTED = (140, 152, 170)     # Secondary / label text (app.py original)
TEXT_DARK = (90, 100, 115)       # Dim footnote text

EMBER = (255, 118, 60)           # Primary tactical orange accent
CREAM = (255, 224, 195)          # Warm cream highlight
CYAN = (0, 220, 255)             # Secondary telemetry / GPS accent
CYAN_DIM = (0, 140, 170)         # Subtle cyan

GREEN = (45, 220, 115)           # Status OK / Fix / Active
GREEN_DIM = (20, 55, 32)         # Dark green badge background
AMBER = (255, 190, 35)           # Warning / Stale GPS / Calibrate
AMBER_DIM = (60, 45, 12)         # Dark amber badge background
RED = (255, 68, 68)              # Danger / No Fix / Critical
RED_DIM = (60, 18, 18)           # Dark red badge background

SEL_BG = (35, 75, 125)           # Selected menu item background
SEL_BORDER = (0, 210, 255)       # Selected menu item highlight border


class UIState(Enum):
    NORMAL = auto()
    FOCUSED = auto()
    PRESSED = auto()
    DISABLED = auto()
    WARNING = auto()


# ==============================================================================
# Geometric Primitives & Drawing Helpers
# ==============================================================================

def capsule(display, x: int, y: int, w: int, h: int, fill: Tuple[int, int, int]):
    """Three nested rectangular spans matching the TFT & simulator silhouette."""
    if w < 10 or h < 10:
        display.draw_rect(x, y, w, h, fill)
        return
    display.draw_rect(x + 4, y, w - 8, h, fill)
    display.draw_rect(x + 1, y + 2, w - 2, h - 4, fill)
    display.draw_rect(x, y + 5, w, h - 10, fill)


def draw_card(display, x: int, y: int, w: int, h: int,
              fill: Tuple[int, int, int] = SURFACE,
              border_color: Optional[Tuple[int, int, int]] = EDGE,
              focused: bool = False,
              pressed: bool = False):
    """Draws a rounded or bordered container card with focus/press states."""
    color = EDGE if pressed else (PANEL if focused else fill)
    b_color = CREAM if pressed else (CYAN if focused else border_color)
    display.draw_rect(x, y, w, h, color, border_color=b_color)


def draw_badge(display, x: int, y: int, text: str,
               bg_color: Tuple[int, int, int],
               text_color: Tuple[int, int, int] = TEXT_WHITE,
               size: str = 'small'):
    """Draws a compact status badge capsule with centered text."""
    tw = display.measure_text(text, size)
    bw = tw + 8
    bh = 13 if size == 'small' else 16
    display.draw_rect(x, y, bw, bh, bg_color)
    display.draw_text(x + 4, y + 1, text, size=size, color=text_color)
    return bw


def draw_icon(display, icon: str, cx: int, cy: int, color: Tuple[int, int, int]):
    """Draws procedural vector icons scaled to roughly 16x16 pixels centered at cx, cy."""
    if icon == 'ai':
        # Chat bubble with spark
        display.draw_rect(cx - 8, cy - 7, 16, 11, color, border_color=None)
        display.draw_rect(cx - 6, cy - 5, 12, 7, BLACK)
        # Tail
        display.draw_line(cx - 6, cy + 4, cx - 3, cy + 7, color)
        display.draw_line(cx - 3, cy + 7, cx - 3, cy + 4, color)
        # Eye dots
        display.draw_rect(cx - 4, cy - 3, 2, 2, color)
        display.draw_rect(cx + 2, cy - 3, 2, 2, color)
    elif icon == 'nav':
        # Navigation arrow pointing North-East
        display.draw_line(cx - 7, cy + 7, cx, cy - 7, color)
        display.draw_line(cx, cy - 7, cx + 7, cy + 7, color)
        display.draw_line(cx + 7, cy + 7, cx, cy + 3, color)
        display.draw_line(cx, cy + 3, cx - 7, cy + 7, color)
    elif icon == 'compass':
        # Compass ring & needle
        display.draw_rect(cx - 8, cy - 8, 16, 16, color, border_color=None)
        display.draw_rect(cx - 6, cy - 6, 12, 12, BLACK)
        display.draw_line(cx, cy - 6, cx, cy + 6, color)
        display.draw_line(cx - 6, cy, cx + 6, cy, color)
        display.draw_line(cx, cy - 6, cx - 3, cy, EMBER)
        display.draw_line(cx, cy - 6, cx + 3, cy, EMBER)
    elif icon == 'places':
        # Map location pin
        display.draw_rect(cx - 5, cy - 8, 10, 9, color)
        display.draw_rect(cx - 2, cy - 6, 4, 4, BLACK)
        display.draw_line(cx - 5, cy + 1, cx, cy + 8, color)
        display.draw_line(cx + 5, cy + 1, cx, cy + 8, color)
    elif icon == 'blackbox':
        # Tactical recorder / cassette / tape box
        display.draw_rect(cx - 8, cy - 6, 16, 12, color)
        display.draw_rect(cx - 6, cy - 4, 12, 8, BLACK)
        display.draw_rect(cx - 5, cy - 2, 3, 3, EMBER)
        display.draw_rect(cx + 2, cy - 2, 3, 3, EMBER)
        display.draw_line(cx - 2, cy - 1, cx + 2, cy - 1, color)
    elif icon == 'system':
        # Gear / Processor chip
        display.draw_rect(cx - 6, cy - 6, 12, 12, color)
        display.draw_rect(cx - 4, cy - 4, 8, 8, BLACK)
        # Pins
        for offset in (-4, 0, 4):
            display.draw_line(cx + offset, cy - 8, cx + offset, cy - 6, color)
            display.draw_line(cx + offset, cy + 6, cx + offset, cy + 8, color)
            display.draw_line(cx - 8, cy + offset, cx - 6, cy + offset, color)
            display.draw_line(cx + 6, cy + offset, cx + 8, cy + offset, color)
    elif icon == 'settings':
        # Slider / Dial
        display.draw_rect(cx - 7, cy - 6, 14, 12, color)
        display.draw_rect(cx - 5, cy - 4, 10, 8, BLACK)
        display.draw_line(cx - 4, cy - 1, cx + 4, cy - 1, color)
        display.draw_rect(cx - 1, cy - 3, 3, 5, EMBER)
    elif icon == 'back':
        # Left chevron
        display.draw_line(cx + 4, cy - 6, cx - 4, cy, color)
        display.draw_line(cx - 4, cy, cx + 4, cy + 6, color)
    else:
        # Fallback bullet
        display.draw_rect(cx - 3, cy - 3, 6, 6, color)


def _measure(display, text, size='med'):
    m = None
    if hasattr(display, 'measure_text'):
        try:
            m = display.measure_text(text, size)
        except Exception:
            m = None
    if isinstance(m, (int, float)):
        return int(m)
    return int(len(str(text)) * (5.5 if size == 'small' else 9.5 if size in ('large', 'huge') else 7))


def draw_tile(display, x: int, y: int, w: int, h: int,
              title: str, subtitle: Optional[str] = None,
              icon_name: Optional[str] = None,
              focused: bool = False, pressed: bool = False,
              badge: Optional[str] = None,
              badge_color: Tuple[int, int, int] = GREEN):
    """
    Renders a Tactical Command Centre tile with vector icon, title, subtitle,
    and optional status badge.
    """
    # Background and border
    bg = EDGE if pressed else (PANEL if focused else SURFACE)
    border = CREAM if pressed else (CYAN if focused else EDGE)
    display.draw_rect(x, y, w, h, bg, border_color=border)

    # Icon placement (centered horizontally above label)
    icon_color = CREAM if pressed else (EMBER if focused else CYAN)
    cx = x + w // 2
    if icon_name:
        draw_icon(display, icon_name, cx, y + 16, icon_color)

    # Title (centered horizontally, no truncation)
    t_color = CREAM if pressed else (TEXT_WHITE if focused else TEXT_WHITE)
    title_size = 'med' if _measure(display, title, 'med') <= w - 6 else 'small'
    tw = _measure(display, title, title_size)
    tx = x + max(2, (w - tw) // 2)
    display.draw_text(tx, y + 29, display.fit_text(title, w - 4, title_size),
                      size=title_size, color=t_color)

    # Subtitle (centered horizontally)
    if subtitle:
        s_color = CYAN if focused else MUTED
        sw = _measure(display, subtitle, 'small')
        sx = x + max(2, (w - sw) // 2)
        display.draw_text(sx, y + 46, display.fit_text(subtitle, w - 4, 'small'),
                          size='small', color=s_color)

    # Status badge (if present, top-right)
    if badge:
        bw = _measure(display, badge, 'small') + 6
        bx = x + w - bw - 4
        display.draw_rect(bx, y + 4, bw, 11, badge_color)
        display.draw_text(bx + 3, y + 5, badge, size='small', color=TEXT_WHITE)
