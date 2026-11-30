#!/usr/bin/env python3
"""
SURVIVE-X — Stage 6.2 Native Screenshot & Contact Sheet Generator
Renders native 320x240 PNG screenshots of all 13 core screens and creates
a master contact sheet in docs/screenshots/stage6-2/.
"""

import os
import sys
from pathlib import Path

# Ensure repo root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

# Ensure dummy video driver for headless environment
os.environ["SDL_VIDEODRIVER"] = "dummy"

import pygame
import app
from navigation import SensorMode, GPSReading, CompassReading, NavigationState
import places

OUTPUT_DIR = Path("docs/screenshots/stage6-2")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def create_app_instance():
    """Initializes a clean SURVIVEXApp instance for screenshot generation."""
    ui = app.SURVIVEXApp(storage_path="waypoints.json", handheld=True)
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


def main():
    display = app.PygameDisplayAdapter(scale=1)
    ui = create_app_instance()
    saved_files = []

    # 1. 01_tactical_homepage.png
    ui.handheld.go(app.Screen.HOME)
    saved_files.append((render_and_save(ui, display, "01_tactical_homepage.png", "Tactical Command Homepage"), "Tactical Command Homepage"))

    # 2. 02_survival_ai_chat.png
    ui.handheld.go(app.Screen.ASSISTANT_INFO)
    ui.ai.messages = [
        ("You", "How do I purify river water in emergency?"),
        ("AI", "1. Filter visible sediment through clean cloth.\n2. Boil vigorously for at least 1 full minute (3 mins >2000m).\n3. If boiling impossible, use chlorine or purification tablets.")
    ]
    ui.ai.status = "READY"
    saved_files.append((render_and_save(ui, display, "02_survival_ai_chat.png", "Survival AI Conversation"), "Survival AI Conversation"))

    # 3. 03_qwerty_keyboard.png
    ui.handheld.go(app.Screen.ASSISTANT_INFO)
    ui.handheld.edit('ai_input')
    ui.ai_input = "find water source near"
    ui.handheld.page = 0
    saved_files.append((render_and_save(ui, display, "03_qwerty_keyboard.png", "Fullscreen QWERTY Keyboard"), "Fullscreen QWERTY Keyboard"))

    # 4. 04_symbols_keyboard.png
    ui.handheld.page = 2
    saved_files.append((render_and_save(ui, display, "04_symbols_keyboard.png", "Numbers & Symbols Keyboard"), "Numbers & Symbols Keyboard"))
    ui.handheld.back()

    # 5. 05_places_search.png
    ui.handheld.go(app.Screen.PLACES_SEARCH)
    ui.places_query = "Camp Muir"
    ui.places_selected_cat_idx = 5  # Shelter
    saved_files.append((render_and_save(ui, display, "05_places_search.png", "Places Search"), "Places Search"))

    # 6. 06_fullscreen_navigation.png
    ui.handheld.go(app.Screen.NAVIGATION)
    ui.sim_mag_heading = 330.0
    saved_files.append((render_and_save(ui, display, "06_fullscreen_navigation.png", "Fullscreen Navigation"), "Fullscreen Navigation"))

    # 7. 07_standalone_compass.png
    ui.handheld.go(app.Screen.STATUS)
    ui.handheld.page = 3
    ui.sim_mag_heading = 45.0
    saved_files.append((render_and_save(ui, display, "07_standalone_compass.png", "Standalone Tactical Compass"), "Standalone Tactical Compass"))

    # 8. 08_saved_places.png
    ui.handheld.go(app.Screen.WAYPOINTS)
    ui.handheld.page = 0
    saved_files.append((render_and_save(ui, display, "08_saved_places.png", "Saved Places"), "Saved Places"))

    # 9. 09_black_box.png
    ui.handheld.go(app.Screen.JOURNEY)
    ui.handheld.page = 0
    saved_files.append((render_and_save(ui, display, "09_black_box.png", "Black Box Recorder"), "Black Box Recorder"))

    # 10. 10_system_info.png
    ui.handheld.go(app.Screen.STATUS)
    ui.handheld.page = 0
    saved_files.append((render_and_save(ui, display, "10_system_info.png", "System & Sensors Overview"), "System & Sensors Overview"))

    # 11. 11_quick_settings_overlay.png
    ui.handheld.go(app.Screen.HOME)
    ui.handheld.overlay = 'settings'
    saved_files.append((render_and_save(ui, display, "11_quick_settings_overlay.png", "Quick Settings Overlay"), "Quick Settings Overlay"))
    ui.handheld.overlay = None

    # 12. 12_startup_screen.png
    ui2 = create_app_instance()
    ui2.handheld.go(app.Screen.STARTUP)
    ui2.notification_msg = "SURVIVE-X Tactical Boot Complete"
    saved_files.append((render_and_save(ui2, display, "12_startup_screen.png", "Startup Screen"), "Startup Screen"))

    # 13. 13_sensor_warning.png
    ui3 = create_app_instance()
    ui3.handheld.go(app.Screen.NAVIGATION)
    ui3.sim_has_fix = False
    ui3.sim_compass_available = False
    saved_files.append((render_and_save(ui3, display, "13_sensor_warning.png", "Sensor Warning State"), "Sensor Warning State"))

    # Generate Contact Sheet
    print("\nGenerating Contact Sheet...")
    cols = 4
    rows = (len(saved_files) + cols - 1) // cols
    sw, sh = 320, 240
    padding = 16
    header_space = 24

    sheet_w = cols * (sw + padding) + padding
    sheet_h = rows * (sh + padding + header_space) + padding
    contact_surface = pygame.Surface((sheet_w, sheet_h))
    contact_surface.fill((16, 20, 26))  # Deep tactical slate BG

    font = pygame.font.Font(None, 18)

    for idx, (path, title) in enumerate(saved_files):
        c = idx % cols
        r = idx // cols
        x = padding + c * (sw + padding)
        y = padding + r * (sh + padding + header_space)

        # Draw frame card
        pygame.draw.rect(contact_surface, (46, 58, 74), (x - 2, y - 2, sw + 4, sh + header_space + 4), 1)

        # Title text
        txt_surf = font.render(f"#{idx+1:02d}: {title}", True, (0, 220, 255))
        contact_surface.blit(txt_surf, (x + 4, y + 4))

        # Blit screenshot image
        img = pygame.image.load(str(path))
        contact_surface.blit(img, (x, y + header_space))

    contact_path = OUTPUT_DIR / "contact_sheet.png"
    pygame.image.save(contact_surface, str(contact_path))
    print(f"Master contact sheet saved to {contact_path} ({sheet_w}x{sheet_h})")


if __name__ == "__main__":
    main()
