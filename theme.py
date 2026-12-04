"""
SURVIVE-X — Neon Horizon Theme & UI Styling
Vibrant Midnight Purple, Neon Lime, Cyan, and Sunset Pink palette
with rounded glassmorphic cards and modern vector icons for 320x240 TFT.
"""

from enum import Enum, auto
from typing import Optional, Tuple

# ==============================================================================
# Palette Constants (Stage 6.6.4 — SURVIVE-X NEON HORIZON)
# ==============================================================================

BLACK = (0, 0, 0)                # Preserved pure black (required by legacy canvas assertions)
MIDNIGHT = (16, 9, 31)           # #10091F Neon Horizon midnight background
BG = (16, 9, 31)                 # #10091F Primary background
PURPLE = (112, 36, 184)          # #7024B8 Electric purple primary accent
PURPLE_DARK = (32, 18, 60)       # #20123C Deep violet surface
SURFACE = (28, 17, 50)           # #1C1132 Dark translucent-look container card
PANEL = (44, 24, 78)             # #2C184E Focused container / card surface
PANEL_ALT = (54, 30, 96)         # #361E60 Elevated secondary panel
EDGE = (82, 46, 134)             # #522E86 Subtle card border / divider
BORDER = (112, 36, 184)          # #7024B8 Electric purple border
HEADER_BG = (20, 11, 39)         # #140B27 Top status bar background
FOOTER_BG = (18, 10, 34)         # #120A22 Bottom action bar background
DIVIDER = (82, 46, 134)          # #522E86 Header/footer divider line

TEXT_WHITE = (245, 243, 255)     # #F5F3FF Soft white primary text
MUTED = (186, 172, 214)          # #BAACD6 Soft lilac secondary text
TEXT_MUTED = (186, 172, 214)     # #BAACD6 Alias for app.py compatibility
TEXT_DARK = (128, 112, 162)      # #8070A2 Dim footnote text

NEON_LIME = (198, 255, 0)        # #C6FF00 Primary Neon Lime highlight
PINK = (243, 138, 205)           # #F38ACD Sunset Pink highlight
EMBER = (243, 138, 205)          # #F38ACD Warm accent alias
CREAM = (245, 243, 255)          # #F5F3FF Soft white press highlight
CYAN = (48, 228, 255)            # #30E4FF Neon cyan telemetry / focus accent
CYAN_DIM = (22, 104, 140)        # #16688C Subtle cyan fill

GREEN = (198, 255, 0)            # #C6FF00 Active / OK / Lock / Primary neon accent
GREEN_DIM = (42, 62, 18)         # Dark lime badge background
AMBER = (255, 196, 64)           # Warning / Stale GPS / Calibrate
AMBER_DIM = (68, 46, 20)         # Dark amber badge background
RED = (255, 78, 108)             # Danger / No Fix / Critical
RED_DIM = (70, 20, 38)           # Dark crimson badge background

SEL_BG = (64, 30, 112)           # Selected item background
SEL_BORDER = (48, 228, 255)      # Selected item highlight border


class UIState(Enum):
    NORMAL = auto()
    FOCUSED = auto()
    PRESSED = auto()
    DISABLED = auto()
    WARNING = auto()


# ==============================================================================
# Geometric Primitives & Drawing Helpers
# ==============================================================================

def capsule(display, x: int, y: int, w: int, h: int, fill: Tuple[int, int, int],
            border_color: Optional[Tuple[int, int, int]] = None):
    """Draws a smooth pill/capsule button using native rounded rectangles."""
    r = max(2, min(h // 2, 12))
    display.draw_rect(x, y, w, h, fill, border_color=border_color, border_radius=r)


def draw_card(display, x: int, y: int, w: int, h: int,
              fill: Tuple[int, int, int] = SURFACE,
              border_color: Optional[Tuple[int, int, int]] = EDGE,
              focused: bool = False,
              pressed: bool = False,
              radius: int = 8):
    """Draws a rounded Neon Horizon container card with focus/press states."""
    color = PANEL_ALT if pressed else (PANEL if focused else fill)
    b_color = NEON_LIME if pressed else (CYAN if focused else border_color)
    display.draw_rect(x, y, w, h, color, border_color=b_color, border_radius=radius)


def draw_badge(display, x: int, y: int, text: str,
               bg_color: Tuple[int, int, int],
               text_color: Tuple[int, int, int] = TEXT_WHITE,
               size: str = 'small'):
    """Draws a compact pill status badge with centered text."""
    tw = display.measure_text(text, size)
    bw = tw + 10
    bh = 13 if size == 'small' else 16
    display.draw_rect(x, y, bw, bh, bg_color, border_radius=min(bh // 2, 6))
    display.draw_text(x + 5, y + 2, text, size=size, color=text_color)
    return bw


def draw_icon(display, icon: str, cx: int, cy: int, color: Tuple[int, int, int],
              bg_color: Tuple[int, int, int] = SURFACE, large: bool = False):
    """Draws sleek Neon Horizon vector icons (~16px default, ~24px when large=True)."""
    if large:
        if icon == 'ai':
            # Large rounded chat bubble + twin neon spark dots
            display.draw_rect(cx - 12, cy - 10, 24, 17, color, border_radius=6)
            display.draw_rect(cx - 9, cy - 7, 18, 11, bg_color, border_radius=4)
            display.draw_line(cx - 7, cy + 6, cx - 3, cy + 11, color)
            display.draw_line(cx - 3, cy + 11, cx - 1, cy + 6, color)
            display.draw_rect(cx - 5, cy - 3, 3, 3, NEON_LIME, border_radius=1)
            display.draw_rect(cx + 2, cy - 3, 3, 3, CYAN, border_radius=1)
        elif icon == 'nav':
            # Large crisp navigation chevron arrow
            display.draw_line(cx, cy - 12, cx + 10, cy + 10, color)
            display.draw_line(cx, cy - 12, cx - 10, cy + 10, color)
            display.draw_line(cx - 1, cy - 10, cx + 9, cy + 10, color)
            display.draw_line(cx + 1, cy - 10, cx - 9, cy + 10, color)
            display.draw_line(cx - 10, cy + 10, cx, cy + 4, color)
            display.draw_line(cx + 10, cy + 10, cx, cy + 4, color)
            display.draw_line(cx, cy - 7, cx, cy + 2, NEON_LIME)
        elif icon == 'compass':
            # Large compass dial with two-tone needle
            display.draw_rect(cx - 11, cy - 11, 22, 22, color, border_radius=11)
            display.draw_rect(cx - 8, cy - 8, 16, 16, bg_color, border_radius=8)
            display.draw_line(cx, cy - 7, cx - 4, cy, PINK)
            display.draw_line(cx, cy - 7, cx + 4, cy, PINK)
            display.draw_line(cx, cy + 7, cx - 4, cy, CYAN)
            display.draw_line(cx, cy + 7, cx + 4, cy, CYAN)
            display.draw_rect(cx - 1, cy - 1, 3, 3, TEXT_WHITE, border_radius=1)
        elif icon == 'places':
            # Large map pin
            display.draw_rect(cx - 9, cy - 11, 18, 15, color, border_radius=8)
            display.draw_rect(cx - 4, cy - 7, 8, 7, bg_color, border_radius=3)
            display.draw_line(cx - 6, cy + 3, cx, cy + 12, color)
            display.draw_line(cx + 6, cy + 3, cx, cy + 12, color)
            display.draw_line(cx - 5, cy + 3, cx, cy + 11, color)
            display.draw_line(cx + 5, cy + 3, cx, cy + 11, color)
        elif icon == 'blackbox':
            # Large waveform / tape recorder module
            display.draw_rect(cx - 12, cy - 9, 24, 18, color, border_radius=5)
            display.draw_rect(cx - 9, cy - 6, 18, 12, bg_color, border_radius=3)
            display.draw_rect(cx - 6, cy - 3, 4, 4, PINK, border_radius=2)
            display.draw_rect(cx + 2, cy - 3, 4, 4, NEON_LIME, border_radius=2)
            display.draw_line(cx - 5, cy + 3, cx + 5, cy + 3, color)
        elif icon == 'system':
            # Large processor / system gear badge
            display.draw_rect(cx - 8, cy - 8, 16, 16, color, border_radius=4)
            display.draw_rect(cx - 4, cy - 4, 8, 8, bg_color, border_radius=2)
            for offset in (-5, 0, 5):
                display.draw_line(cx + offset, cy - 11, cx + offset, cy - 8, CYAN)
                display.draw_line(cx + offset, cy + 8, cx + offset, cy + 11, CYAN)
                display.draw_line(cx - 11, cy + offset, cx - 8, cy + offset, CYAN)
                display.draw_line(cx + 8, cy + offset, cx + 11, cy + offset, CYAN)
        else:
            draw_icon(display, icon, cx, cy, color, bg_color=bg_color, large=False)
        return

    if icon == 'ai':
        # Modern rounded speech bubble + twin neon spark dots
        display.draw_rect(cx - 8, cy - 7, 16, 12, color, border_radius=4)
        display.draw_rect(cx - 6, cy - 5, 12, 8, bg_color, border_radius=2)
        display.draw_line(cx - 5, cy + 4, cx - 2, cy + 7, color)
        display.draw_line(cx - 2, cy + 7, cx - 1, cy + 4, color)
        display.draw_rect(cx - 4, cy - 2, 2, 2, NEON_LIME)
        display.draw_rect(cx + 2, cy - 2, 2, 2, CYAN)
    elif icon == 'nav':
        # Clean chevron navigation arrow
        display.draw_line(cx, cy - 8, cx + 7, cy + 7, color)
        display.draw_line(cx, cy - 8, cx - 7, cy + 7, color)
        display.draw_line(cx - 7, cy + 7, cx, cy + 2, color)
        display.draw_line(cx + 7, cy + 7, cx, cy + 2, color)
        display.draw_line(cx, cy - 5, cx, cy + 1, NEON_LIME)
    elif icon == 'compass':
        # Compass ring with neon north/south diamond needle
        display.draw_rect(cx - 8, cy - 8, 16, 16, color, border_radius=8)
        display.draw_rect(cx - 6, cy - 6, 12, 12, bg_color, border_radius=6)
        display.draw_line(cx, cy - 5, cx - 3, cy, PINK)
        display.draw_line(cx, cy - 5, cx + 3, cy, PINK)
        display.draw_line(cx, cy + 5, cx - 3, cy, CYAN)
        display.draw_line(cx, cy + 5, cx + 3, cy, CYAN)
        display.draw_rect(cx - 1, cy - 1, 2, 2, TEXT_WHITE)
    elif icon == 'places':
        # Modern map pin with inner beacon
        display.draw_rect(cx - 6, cy - 8, 12, 11, color, border_radius=5)
        display.draw_rect(cx - 2, cy - 5, 4, 4, bg_color, border_radius=2)
        display.draw_line(cx - 4, cy + 2, cx, cy + 8, color)
        display.draw_line(cx + 4, cy + 2, cx, cy + 8, color)
    elif icon == 'blackbox':
        # Flight / journey waveform recorder module
        display.draw_rect(cx - 8, cy - 6, 16, 12, color, border_radius=3)
        display.draw_rect(cx - 6, cy - 4, 12, 8, bg_color, border_radius=2)
        display.draw_rect(cx - 4, cy - 2, 3, 3, PINK)
        display.draw_rect(cx + 1, cy - 2, 3, 3, NEON_LIME)
        display.draw_line(cx - 4, cy + 2, cx + 4, cy + 2, color)
    elif icon == 'system':
        # Hexagon / hardware core processor badge
        display.draw_rect(cx - 6, cy - 6, 12, 12, color, border_radius=3)
        display.draw_rect(cx - 3, cy - 3, 6, 6, bg_color, border_radius=2)
        for offset in (-3, 3):
            display.draw_line(cx + offset, cy - 8, cx + offset, cy - 6, CYAN)
            display.draw_line(cx + offset, cy + 6, cx + offset, cy + 8, CYAN)
            display.draw_line(cx - 8, cy + offset, cx - 6, cy + offset, CYAN)
            display.draw_line(cx + 6, cy + offset, cx + 8, cy + offset, CYAN)
    elif icon == 'settings':
        # Quick slider bars
        display.draw_rect(cx - 7, cy - 6, 14, 12, color, border_radius=3)
        display.draw_rect(cx - 5, cy - 4, 10, 8, bg_color, border_radius=2)
        display.draw_line(cx - 4, cy - 1, cx + 4, cy - 1, MUTED)
        display.draw_rect(cx - 1, cy - 3, 3, 5, NEON_LIME)
    elif icon == 'back':
        display.draw_line(cx + 4, cy - 5, cx - 3, cy, color)
        display.draw_line(cx - 3, cy, cx + 4, cy + 5, color)
    elif icon == 'trash':
        # Clean delete / trash icon
        display.draw_line(cx - 5, cy - 4, cx + 5, cy - 4, color)
        display.draw_rect(cx - 2, cy - 6, 4, 2, color)
        display.draw_rect(cx - 4, cy - 3, 8, 8, color, border_radius=1)
        display.draw_rect(cx - 2, cy - 1, 4, 5, bg_color)
    else:
        display.draw_rect(cx - 3, cy - 3, 6, 6, color, border_radius=2)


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
              badge_color: Tuple[int, int, int] = GREEN,
              accent_color: Optional[Tuple[int, int, int]] = None):
    """
    Renders a sleek Neon Horizon app launcher tile with enlarged vector icon,
    crisp title, optional compact subtitle, and soft pill geometry.
    """
    bg = PANEL_ALT if pressed else (PANEL if focused else SURFACE)
    accent = accent_color or CYAN
    border = NEON_LIME if pressed else (CYAN if focused else None)
    display.draw_rect(x, y, w, h, bg, border_color=border, border_radius=11)

    if focused or pressed:
        display.draw_rect(x + 16, y + 2, max(10, w - 32), 2, NEON_LIME if pressed else accent)

    icon_color = TEXT_WHITE if pressed else (NEON_LIME if focused else accent)
    cx = x + w // 2
    if icon_name:
        draw_icon(display, icon_name, cx, y + 20, icon_color, bg_color=bg, large=True)

    t_color = NEON_LIME if focused else TEXT_WHITE
    title_size = 'med' if _measure(display, title, 'med') <= w - 8 else 'small'
    tw = _measure(display, title, title_size)
    tx = x + max(3, (w - tw) // 2)
    display.draw_text(tx, y + 38, display.fit_text(title, w - 6, title_size),
                      size=title_size, color=t_color)

    if subtitle:
        s_color = CYAN if focused else MUTED
        sw = _measure(display, subtitle, 'small')
        sx = x + max(3, (w - sw) // 2)
        display.draw_text(sx, y + 53, display.fit_text(subtitle, w - 6, 'small'),
                          size='small', color=s_color)

    if badge:
        bw = _measure(display, badge, 'small') + 6
        bx = x + w - bw - 5
        display.draw_rect(bx, y + 5, bw, 11, badge_color, border_radius=4)
        btxt = MIDNIGHT if badge_color in (NEON_LIME, GREEN) else TEXT_WHITE
        display.draw_text(bx + 3, y + 6, badge, size='small', color=btxt)
