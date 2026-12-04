#!/usr/bin/env python3
"""
SURVIVE-X — Stage 6.6.4 Neon Horizon Native Screenshot & Contact Sheet Generator
Renders native 320x240 PNG screenshots of all redesigned screens and creates
a master contact sheet in docs/screenshots/stage6-6-4/.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

# Ensure repo root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

# Ensure dummy video driver for headless environment
os.environ["SDL_VIDEODRIVER"] = "dummy"

import pygame
import app
import theme
from navigation import SensorMode, GPSReading, CompassReading, NavigationState
import places

OUTPUT_DIR = Path("docs/screenshots/stage6-6-4")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def create_app_instance(tmp_dir: Path):
    """Initializes a clean SURVIVEXApp instance for screenshot generation."""
    wp_src = REPO_ROOT / "waypoints.json"
    wp_dst = tmp_dir / "waypoints.json"
    if wp_src.exists():
        shutil.copy2(wp_src, wp_dst)
    ui = app.SURVIVEXApp(storage_path=str(wp_dst), handheld=True)
    if not ui.waypoint_mgr.list_waypoints():
        ui.waypoint_mgr.add_waypoint("Camp Muir", 46.8354, -121.7327, 3070.0, "High camp", activate=True)
        ui.waypoint_mgr.add_waypoint("Paradise Base", 46.7865, -121.7350, 1650.0, "Trailhead")
    ui.sim_lat = 46.786500
    ui.sim_lon = -121.735000
    ui.sim_alt = 1600.0
    ui.sim_has_fix = True
    ui.sim_mag_heading = 45.0
    ui.declination_deg = 14.5
    ui.ai.status = "READY"
    return ui


def render_and_save(ui, display, filename, description=""):
    """Renders the current app screen and saves to PNG."""
    ui.render(display)
    out_path = OUTPUT_DIR / filename
    pygame.image.save(display.surface, str(out_path))
    print(f"Saved: {out_path} ({description})")
    return out_path


def render_mcu_boot_preview(display, filename):
    """Render an authentic 320x240 representation of MCU drawBootScreen()."""
    display.draw_wallpaper()
    # Mountain crest emblem matching drawBootMountain() in unoq_sketch.ino
    def thick(x0, y0, x1, y1, col):
        display.draw_line(x0, y0, x1, y1, col)
        display.draw_line(x0, y0 + 1, x1, y1 + 1, col)
    thick(122, 50, 146, 20, theme.NEON_LIME)
    thick(146, 20, 162, 42, theme.NEON_LIME)
    thick(162, 42, 178, 26, theme.CYAN)
    thick(178, 26, 198, 50, theme.CYAN)
    thick(120, 50, 200, 50, theme.PURPLE)
    display.draw_line(146, 20, 143, 35, theme.TEXT_WHITE)
    display.draw_line(178, 26, 175, 39, theme.PINK)
    # Floating Midnight card matching unoq_sketch.ino (36, 126, 248, 86, r=10)
    display.draw_rect(36, 126, 248, 86, theme.MIDNIGHT, border_color=theme.PURPLE, border_radius=10)
    w1 = display.measure_text("SURVIVE", "huge")
    w2 = display.measure_text("-X", "huge")
    sx = (320 - (w1 + w2)) // 2
    display.draw_text(sx, 134, "SURVIVE", size="huge", color=theme.TEXT_WHITE)
    display.draw_text(sx + w1, 134, "-X", size="huge", color=theme.NEON_LIME)
    tag = "INTELLIGENCE. ANYWHERE."
    tw = display.measure_text(tag, "small")
    display.draw_text((320 - tw) // 2, 165, tag, size="small", color=theme.CYAN)
    display.draw_rect(68, 181, 184, 4, (32, 18, 60), border_radius=2)
    display.draw_rect(108, 181, 48, 4, theme.NEON_LIME, border_radius=2)
    st = "INITIALIZING SYSTEM..."
    stw = display.measure_text(st, "small")
    display.draw_text((320 - stw) // 2, 194, st, size="small", color=theme.MUTED)
    ft = "DEVELOPED BY SYMBIOTE"
    ftw = display.measure_text(ft, "small")
    display.draw_text((320 - ftw) // 2, 222, ft, size="small", color=theme.TEXT_DARK)
    out_path = OUTPUT_DIR / filename
    pygame.image.save(display.surface, str(out_path))
    print(f"Saved: {out_path} (MCU Boot Screen Preview)")
    return out_path


def main():
    display = app.PygameDisplayAdapter(scale=1)
    tmp_dir = Path(tempfile.mkdtemp(prefix="survivex_shots_"))
    try:
        ui = create_app_instance(tmp_dir)
        saved_files = []

        # 1. Boot & Home
        saved_files.append((render_mcu_boot_preview(display, "01_boot_screen.png"), "Boot Screen (MCU)"))
        ui.handheld.go(app.Screen.HOME)
        saved_files.append((render_and_save(ui, display, "02_home_dashboard.png", "Neon Horizon Home"), "Home Dashboard"))

        # 2. Survival AI Chat
        ui.handheld.go(app.Screen.ASSISTANT_INFO)
        ui.ai.messages = [
            ("You", "How do I purify river water?"),
            ("AI", "1. Filter sediment via clean cloth.\n2. Boil vigorously for 1 full minute.\n3. Or use chlorine dioxide tablets.")
        ]
        ui.ai.status = "READY"
        saved_files.append((render_and_save(ui, display, "03_ai_chat.png", "Survival AI Chat"), "Survival AI Chat"))

        # 3-4. Keyboards
        ui.handheld.edit('ai_input')
        ui.ai_input = "find water source near"
        ui.handheld.page = 0
        saved_files.append((render_and_save(ui, display, "04_qwerty_keyboard.png", "QWERTY Keyboard"), "QWERTY Keyboard"))
        ui.handheld.page = 2
        saved_files.append((render_and_save(ui, display, "05_symbols_keyboard.png", "Symbols Keyboard"), "Symbols Keyboard"))
        ui.handheld.back()

        # 5. Places Search
        ui.handheld.go(app.Screen.PLACES_SEARCH)
        ui.places_query = "Camp Muir"
        ui.places_selected_cat_idx = 5
        saved_files.append((render_and_save(ui, display, "06_places_search.png", "Places Search"), "Places Search"))

        # 6-7. Navigation & Compass
        ui.handheld.go(app.Screen.NAVIGATION)
        ui.sim_mag_heading = 330.0
        saved_files.append((render_and_save(ui, display, "07_fullscreen_navigation.png", "Navigation"), "Navigation"))

        ui.handheld.go(app.Screen.STATUS)
        ui.handheld.page = 3
        ui.sim_mag_heading = 45.0
        saved_files.append((render_and_save(ui, display, "08_standalone_compass.png", "Compass Dial"), "Compass Dial"))

        # 8-9. Saved Places & Delete Confirmation Modal
        ui.handheld.go(app.Screen.WAYPOINTS)
        ui.handheld.page = 0
        saved_files.append((render_and_save(ui, display, "09_saved_places.png", "Saved Places"), "Saved Places"))

        first_wp = ui.waypoint_mgr.list_waypoints()[0]
        ui.handheld.activate(('delete_wp', first_wp.name))
        saved_files.append((render_and_save(ui, display, "10_delete_confirmation.png", "Delete Location Modal"), "Delete Confirm Modal"))
        ui.handheld.back()

        # 10-12. Black Box, System Overview, Quick Settings
        ui.handheld.go(app.Screen.JOURNEY)
        ui.handheld.page = 0
        saved_files.append((render_and_save(ui, display, "11_black_box.png", "Black Box"), "Black Box Recorder"))

        ui.handheld.go(app.Screen.STATUS)
        ui.handheld.page = 0
        saved_files.append((render_and_save(ui, display, "12_system_info.png", "System Info"), "System Overview"))

        ui.handheld.go(app.Screen.HOME)
        ui.handheld.overlay = 'settings'
        saved_files.append((render_and_save(ui, display, "13_quick_settings.png", "Quick Settings"), "Quick Settings"))
        ui.handheld.overlay = None

        # 14-16. Startup Readiness, Sensor Warning, Empty Saved Locations
        ui2 = create_app_instance(tmp_dir)
        ui2.handheld.go(app.Screen.STARTUP)
        saved_files.append((render_and_save(ui2, display, "14_startup_readiness.png", "Startup Readiness"), "Startup Readiness"))

        ui3 = create_app_instance(tmp_dir)
        ui3.handheld.go(app.Screen.NAVIGATION)
        ui3.sim_has_fix = False
        ui3.sim_compass_available = False
        saved_files.append((render_and_save(ui3, display, "15_sensor_warning.png", "Sensor Warning"), "Sensor Warning"))

        for wp in list(ui3.waypoint_mgr.list_waypoints()):
            ui3.waypoint_mgr.delete_waypoint(wp.name)
        ui3.handheld.go(app.Screen.WAYPOINTS)
        saved_files.append((render_and_save(ui3, display, "16_saved_places_empty.png", "Empty Saved Places"), "Saved Places (Empty)"))

        # Generate Neon Horizon Contact Sheet
        print("\nGenerating Contact Sheet...")
        cols = 4
        rows = (len(saved_files) + cols - 1) // cols
        sw, sh = 320, 240
        padding = 16
        header_space = 24

        sheet_w = cols * (sw + padding) + padding
        sheet_h = rows * (sh + padding + header_space) + padding
        contact_surface = pygame.Surface((sheet_w, sheet_h))
        contact_surface.fill(theme.MIDNIGHT)

        font = pygame.font.Font(None, 18)

        for idx, (path, title) in enumerate(saved_files):
            c = idx % cols
            r = idx // cols
            x = padding + c * (sw + padding)
            y = padding + r * (sh + padding + header_space)

            pygame.draw.rect(contact_surface, theme.PURPLE, (x - 2, y - 2, sw + 4, sh + header_space + 4), 1, border_radius=6)
            txt_surf = font.render(f"#{idx+1:02d}: {title}", True, theme.CYAN)
            contact_surface.blit(txt_surf, (x + 4, y + 4))
            img = pygame.image.load(str(path))
            contact_surface.blit(img, (x, y + header_space))

        contact_path = OUTPUT_DIR / "contact_sheet.png"
        pygame.image.save(contact_surface, str(contact_path))
        print(f"Master contact sheet saved to {contact_path} ({sheet_w}x{sheet_h})")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
