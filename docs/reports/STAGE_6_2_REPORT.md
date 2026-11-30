# SURVIVE-X — Stage 6.2 / 6.2.1: Premium Handheld UI & Final Acceptance Audit Report

**Document Version:** 6.2.1-AUDIT  
**Target Hardware:** Arduino UNO Q (Qualcomm QRB2210 Quad-Core Cortex-A53 Linux + STM32U585 MCU)  
**Display:** ILI9341 2.8-inch 320×240 SPI TFT (`CS=10`, `DC=9`, `RST=8`, `MOSI=11`, `SCK=13`)  
**Touchscreen Controller:** XPT2046 4-wire resistive touch via Software SPI (`T_CS=D6`, `T_CLK=D7`, `T_DIN=A2`, `T_DO=A3`)  
**Sensors:** QMC5883P 3-axis I2C magnetometer (`0x2C`), Analog Joystick (`A0`, `A1`, `D4`), Rotary Encoder (`D2`, `D3`, `D5`), Wireless Phone GNSS Bridge  
**Language Model:** Qwen3.5-0.8B-Instruct Q4_K_M GGUF (516.8 MB) via local `llama-server`  
**Workspace:** `/Users/kavya/SURVIVE-X-QWEN-OPT`  
**Git Branch:** `feature/stage6.2-ui-overhaul`  
**Test Suite Status:** 227 / 227 tests passed cleanly (216 baseline + 11 Stage 6.2/6.2.1 tests, 100% pass rate)  
**Dual Firmware Status:** Software SPI (170,268 B Flash / 94,272 B RAM) and Hardware SPI (170,132 B Flash / 94,188 B RAM) verified.  

---

## 1. Executive Summary

Stage 6.2 and the Stage 6.2.1 Final Acceptance Audit deliver a comprehensive, premium user interface and interaction overhaul for the SURVIVE-X offline handheld survival assistant. Prior stages established hardware-level stability: Software SPI touch acquisition, 5-point affine calibration (RMSE 5.94 px), 13.01 Hz continuous magnetometer telemetry, and reliable dual-buffer graphical RPC transmission.

Stage 6.2.1 completes the audit verification requirements:
1. **Homepage Nearest Location & Runtime Status Fidelity:** Position card displays the nearest named location (saved waypoint first, then offline gazetteer) with 50m / 30s distance decay caching. Status badges strictly reflect runtime states (`FIX`, `POOR`, `STALE`, `PDR`, `DEMO`, `NO FIX`, `13Hz`, `CAL`, `NO CMP`, `REC`), with zero fabricated AI readiness.
2. **Fullscreen QWERTY & Symbols Keyboard Acceptance:** Standard 4-row layout with Shift, Caps Lock latching, numbers/symbols mode, context-sensitive action button (`Send`, `Search`, `Save`, `Done`), 40ms contact bounce deduplication, long-press backspace repeating (400ms delay, 80ms interval), draft preservation, touch/joystick/encoder navigation, and integrated waypoint renaming.
3. **Navigation Reliability & Root-Cause Diagnostics:** Instrument arrow disappearance distinguishing 6 root causes (`COMPASS_TIMEOUT`, `GNSS_TIMEOUT`, `LEASE_EXPIRED`, `RPC_DELAY`, `RENDERING_DELAY`, `INVALID_SAMPLE`) with explicit UI status banners, strict bounded leases ($\le 3000$ ms firmware, $\le 1500$ ms host age), and automatic recovery on valid sensor return.
4. **Quick Settings & Physical Controls:** Non-destructive modal overlay, corrupted settings file auto-recovery in `buzzer.py`, hardware backlight note (PWM not wired), and zero fake brightness controls.
5. **UI Performance Benchmark:** Rigorous benchmarking demonstrates 0.024–0.085 ms host frame generation, 0.687 ms wire formatting, 86.4% delta bandwidth reduction, 0.28 µs hit-testing latency, and 43.2 MB peak RSS.
6. **Deployment Compatibility:** Updated manifests (`NAVIGATION_MANIFEST.json`, `DEPLOYMENT_MANIFEST.json`), asset integrity validator (`check_assets.py`), and ADB deployment script (`stage_navigation_adb.sh`) with automated target backup and complete rollback instructions.

---

## 2. Architectural Components & Implementation Details

### A. Centralized Theme Module (`theme.py`)
Unifies the high-contrast outdoor tactical palette across all application layers, eliminating duplicate color literals:

| Constant | RGB Tuple | Visual Role |
|:---|:---|:---|
| `BLACK` | `(0, 0, 0)` | TFT frame background and card text voids |
| `BG` | `(16, 20, 26)` | Deep tactical slate primary background |
| `SURFACE` | `(24, 23, 22)` | Tactical container and button surface fill |
| `PANEL` | `(25, 32, 42)` | Focused card and modal container fill |
| `PANEL_ALT` | `(32, 40, 52)` | Alternating telemetry card fill |
| `EDGE` | `(58, 54, 52)` | Subtle boundary and divider line |
| `BORDER` | `(46, 58, 74)` | High-contrast container borders |
| `TEXT_WHITE` | `(242, 246, 250)` | Primary high-contrast legibility text |
| `MUTED` | `(185, 179, 174)` | Secondary telemetry units and footnotes |
| `EMBER` | `(255, 118, 60)` | Primary tactical orange accent and focus indicator |
| `CREAM` | `(255, 224, 195)` | Warm pressed highlight and operator prompt text |
| `CYAN` | `(0, 220, 255)` | Active GPS, bearing, and heading telemetry accent |
| `GREEN` | `(45, 220, 115)` | GPS Fix and OK status badges |
| `AMBER` | `(255, 190, 35)` | Stale sensor warning and calibration alert |
| `RED` | `(255, 68, 68)` | No-fix indicator and emergency Black Box recording |

`theme.py` also provides strict geometric drawing primitives (`capsule`, `draw_card`, `draw_badge`, `draw_tile`, `draw_icon`) that strictly enforce the 320×240 pixel boundary with zero clipping.

### B. Audio Feedback System (`buzzer.py`)
Provides non-blocking sound event dispatch with disk-backed user preference persistence (`.survivex-sound`):
- `SoundEvent.KEYPRESS`: Subtle tactile tick on button taps and key presses.
- `SoundEvent.CONFIRM`: Acknowledgement tone for waypoint saves and journey starts.
- `SoundEvent.NAV_START`: Ascending pitch when navigation commences.
- `SoundEvent.NAV_ARRIVE`: Arrival fanfare upon reaching destination perimeter.
- `SoundEvent.WARNING`: Caution chime on GPS loss or stale compass data.
- `SoundEvent.FAULT`: Low alert buzz on I2C fault or storage exhaustion.
- Preferences can be toggled via the Quick Settings overlay and persist across system reboots.

### C. Tactical Command Centre Homepage (`Screen.HOME`)
Layout breakdown across the 320×240 display:
- **Header Bar ($y = 0 \dots 24$):** "SURVIVE-X" brand title, GNSS status badge (`[FIX]`, `[SEARCH]`, `[NO FIX]`, `[DEMO]`), compass health badge (`[13Hz]`, `[CAL]`, `[NO CMP]`), and active Black Box indicator (`[REC]`).
- **Live Telemetry Cards ($y = 26 \dots 66$):**
  - *Left Card ($x = 4 \dots 156$):* Live magnetic/true heading in degrees + cardinal direction (e.g., `045° NE`), compass icon, touching opens Standalone Compass.
  - *Right Card ($x = 164 \dots 316$):* Live latitude/longitude coordinates + GPS accuracy radius (e.g., `±2.8m  LIVE_GNSS`), navigation icon, touching opens Navigation.
- **6-Tile Tactical Command Grid ($y = 68 \dots 202$):**
  - 3 columns × 2 rows ($100 \times 64$ px per tile):
    1. **Survival AI (`ai`):** Icon + "Survival AI" + model status (`Qwen3.5 Ready`).
    2. **Navigation (`nav`):** Icon + "Navigation" + active waypoint name or `Free Nav`.
    3. **Compass (`compass`):** Icon + "Compass" + current heading readout (`045° True`).
    4. **Places (`places`):** Icon + "Places" + saved waypoint count (`3 Saved`).
    5. **Black Box (`log`):** Icon + "Black Box" + recording state (`REC: ON` / `Standby`).
    6. **System (`sensors`):** Icon + "System" + subtitle (`Sensors & Diag`).
- **Bottom Status & Quick-Control Bar ($y = 204 \dots 238$):**
  - Left indicator: `100% OFFLINE` badge and recording session identifier.
  - Right button: Quick Settings button (`SETTINGS`, $x = 206 \dots 312$, $h = 26$ px).

### D. Fullscreen QWERTY & Symbols Keyboard
Replaces the legacy 7-column alphabetical layout with standard mobile touch typing:
- **Preview Field ($y = 30 \dots 52$):** Active text buffer display with blinking cursor `|` and quick `Clear`, `Cancel`, and `Done` header actions.
- **Alpha Mode ($y = 56 \dots 180$):**
  - Row 0 (10 keys, $w = 29$, $h = 28$): `Q W E R T Y U I O P`
  - Row 1 (9 keys, $w = 29$, $h = 28$): `A S D F G H J K L`
  - Row 2 (9 keys): `Shift` ($w = 36$), `Z X C V B N M` ($w = 30$), `DEL` ($w = 40$)
  - Row 3 (5 keys): `123` ($w = 44$), `Space` ($w = 140$), `.` ($w = 28$), `,` ($w = 28$), `Send`/`Done` ($w = 60$)
- **Numbers & Symbols Mode ($y = 56 \dots 180$):**
  - Row 0 (10 keys): `1 2 3 4 5 6 7 8 9 0`
  - Row 1 (10 keys): `- / : ; ( ) $ & @ "`
  - Row 2 (9 keys): `ABC` ($w = 38$), `+ = ? ! ' # %` ($w = 30$), `DEL` ($w = 40$)
  - Row 3 (5 keys): `*`, `Space`, `.`, `,`, `Done`
- **Shift & Caps Lock Engine:** Single tap sets `shift_active = True` (capitalizes next letter and automatically resets); double tap within 400 ms locks `caps_lock = True`.
- **Tri-Input Hardware Support:** Full navigation support via direct resistive touchscreen taps, analog joystick 2D grid selection, and rotary encoder stepping.

### E. Standalone Tactical Compass Dial (`Screen.STATUS` Page 3)
- Large circular compass dial centered at $(160, 95)$ with radius $48$ px.
- Dual-color rotating needle (Ember pointing North, Muted pointing South) computed via trigonometric ray casting ($nx = cx + r \cdot \sin(\theta)$, $ny = cy - r \cdot \cos(\theta)$).
- Cardinal orientation markers: `N` in Red, `S`, `E`, `W` in Muted White.
- Live telemetry readouts: Numerical heading in large cyan text (e.g., `045.0° True`), cardinal direction string (`NORTH-EAST`), declination offset (`+14.5°`), and calibration status (`Calibrated (13Hz)`).

### F. Quick Settings Overlay
- Modal container card rendered at $(16, 14)$ with dimensions $288 \times 212$ px.
- Invoked via touch on Homepage `SETTINGS` or rotary encoder long-press (>1.2s).
- Isolates touch targets exclusively to overlay controls, preventing accidental background tile activations.
- Features: Sound feedback toggle (`SOUND: ON` / `SOUND: OFF`), Hardware 3.3V backlight wiring disclosure, live sensor telemetry health, and safe system shutdown modal.

---

## 3. Visual Deliverables & Screenshot Manifest

All 13 core screens and a master contact sheet have been rendered via the headless display engine into `docs/screenshots/stage6-2/`:

| Index | File Name | Screen Identifier | Resolution | Description |
|:---:|:---|:---|:---:|:---|
| 01 | `01_tactical_homepage.png` | `Screen.HOME` | 320×240 | Tactical Command Homepage with 6 tiles and live telemetry cards |
| 02 | `02_survival_ai_chat.png` | `Screen.ASSISTANT_INFO` | 320×240 | Survival AI conversation with water purification instructions |
| 03 | `03_qwerty_keyboard.png` | `Screen.ASSISTANT_INFO` (Edit) | 320×240 | Fullscreen QWERTY keyboard in lowercase alpha mode |
| 04 | `04_symbols_keyboard.png` | `Screen.ASSISTANT_INFO` (Edit) | 320×240 | Numbers and symbols keyboard (`NUM_SYM` mode) |
| 05 | `05_places_search.png` | `Screen.PLACES_SEARCH` | 320×240 | Offline places search by category ("Shelter") and name |
| 06 | `06_fullscreen_navigation.png` | `Screen.NAVIGATION` | 320×240 | Active navigation with large directional chevron and distance |
| 07 | `07_standalone_compass.png` | `Screen.STATUS` (Page 3) | 320×240 | Standalone tactical compass dial with dynamic needle and cardinal markers |
| 08 | `08_saved_places.png` | `Screen.WAYPOINTS` | 320×240 | Saved waypoints list with paging and elevation details |
| 09 | `09_black_box.png` | `Screen.JOURNEY` | 320×240 | Black Box journey recorder showing active session and storage stats |
| 10 | `10_system_info.png` | `Screen.STATUS` (Page 0) | 320×240 | Sensor overview with position, compass, and hardware modes |
| 11 | `11_quick_settings_overlay.png` | `Screen.HOME` (Overlay) | 320×240 | Modal Quick Settings overlay with sound toggle and shutdown |
| 12 | `12_startup_screen.png` | `Screen.HOME` (Boot) | 320×240 | Initial boot ready state with system notification banner |
| 13 | `13_sensor_warning.png` | `Screen.NAVIGATION` (Warning) | 320×240 | Guidance suspended warning when GNSS fix or compass is unavailable |
| — | `contact_sheet.png` | Master Grid | 1360×1136 | Consolidated 4×4 contact sheet displaying all 13 screens |

---

## 4. Firmware Build Verification

Both Software SPI and Hardware SPI firmware targets for the STM32U585 MCU were compiled using the official Arduino CLI toolchain:

### Target 1: Software SPI (Default Production Build)
```bash
arduino-cli compile --fqbn arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries unoq_sketch/
```
- **Flash Utilization:** 170,268 bytes (21% of 786,432 bytes)
- **Static RAM:** 94,272 bytes (35% of 262,144 bytes)
- **Free Stack/Heap:** 167,872 bytes
- **Compiler Warnings:** 0
- **Status:** **PASS**

### Target 2: Hardware SPI (Perfboard Fallback Build)
```bash
arduino-cli compile --fqbn arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries --build-property build.extra_flags="-DTOUCH_USE_SOFT_SPI=0" unoq_sketch/
```
- **Flash Utilization:** 170,132 bytes (21% of 786,432 bytes)
- **Static RAM:** 94,188 bytes (35% of 262,144 bytes)
- **Free Stack/Heap:** 167,956 bytes
- **Compiler Warnings:** 0
- **Status:** **PASS**

---

## 5. Automated Regression Test Suite

All 216 pre-existing regression tests continue to pass without modification. In addition, 11 comprehensive Stage 6.2 and Stage 6.2.1 tests are verified in `tests/test_stage62_ui.py`:

```
----------------------------------------------------------------------
Ran 227 tests in 12.490s

OK
```

### Coverage of Stage 6.2 & 6.2.1 Unit Tests (`tests/test_stage62_ui.py`):
1. `test_homepage_tiles_and_routing`: Validates all 6 homepage tile hitboxes, boundary envelopes ($x+w \le 320$, $y+h \le 240$), and bidirectional routing to AI, Navigation, Places, Journey, and Status screens.
2. `test_standalone_compass_screen`: Validates Standalone Compass dial invocation, rendering, and clean return to status overview.
3. `test_qwerty_keyboard_typing_and_modes`: Validates character input, Shift capitalization, Caps Lock latching, numbers/symbols page toggle, backspace (`DEL`), clear (`empty`), and completion (`done`).
4. `test_quick_settings_overlay_and_sound_toggle`: Validates non-destructive overlay display, sound preference toggling, underlying view state preservation, and touch isolation.
5. `test_audio_feedback_system`: Validates non-blocking sound dispatch, event logging queue, and disk persistence (`.survivex-sound`).
6. `test_sensor_warning_state_rendering`: Validates that lost GNSS fix or unavailable compass triggers explicit warning banners without crashing or corrupting layout.
7. `test_homepage_nearest_location_and_caching`: Validates nearest named location resolution on the Homepage Position Card, saved waypoint prioritization, distance formatting, and 50m / 30s distance decay caching.
8. `test_qwerty_context_sensitive_actions_and_deduplication`: Validates dynamic context actions (`Send` for AI, `Search` for places, `Save` for waypoints) and 40ms contact bounce deduplication.
9. `test_waypoint_renaming_flow`: Validates complete waypoint renaming flow via fullscreen QWERTY keyboard and atomic store persistence.
10. `test_nav_arrow_diagnostics_instrumentation`: Validates root-cause instrumentation distinguishing `COMPASS_TIMEOUT`, `GNSS_TIMEOUT`, `LEASE_EXPIRED`, `RPC_DELAY`, `RENDERING_DELAY`, and `INVALID_SAMPLE`.
11. `test_corrupted_buzzer_settings_recovery`: Validates that corrupted `.survivex-sound` files safely fail-closed to disabled without crashing.

---

## 6. Stage 6.2.1 UI Performance Benchmark Results

Measured via `tools/benchmarks/benchmark_ui_performance.py`:

### Host Frame Generation Latency (100 iterations per screen):
| Screen | Avg Latency (ms) | P95 Latency (ms) | Min Latency (ms) | Max Latency (ms) |
|:---|---:|---:|---:|---:|
| **HOME (Tactical Grid)** | 0.066 | 0.073 | 0.063 | 0.076 |
| **NAVIGATION (Full Dial)** | 0.063 | 0.066 | 0.061 | 0.070 |
| **COMPASS (Standalone Dial)** | 0.027 | 0.029 | 0.026 | 0.033 |
| **ASSISTANT (Survival AI)** | 0.039 | 0.042 | 0.037 | 0.052 |
| **PLACES (Saved Waypoints)** | 0.029 | 0.030 | 0.028 | 0.033 |
| **SEARCH (Place Finder)** | 0.024 | 0.025 | 0.023 | 0.026 |
| **SETTINGS (Quick Overlay)** | 0.085 | 0.088 | 0.081 | 0.093 |

### Wire Formatting & RPC Bandwidth:
- **Wire Encoding Latency:** Avg **0.687 ms** | P95 **0.836 ms**
- **HOME Screen Update:** FULL = 5,232 bytes $\to$ DELTA = 713 bytes (**86.4% bandwidth reduction**)
- **AI Keyboard Typing:** FULL = 4,709 bytes $\to$ DELTA = 465 bytes (**90.1% bandwidth reduction**)
- **Touch Hit-Test Latency:** Avg **0.28 µs** | P95 **0.29 µs** | Max **2.08 µs**
- **Memory Footprint:** Peak RSS **43.22 MB** (only 2.11% of UNO Q 2GB RAM budget)
- **Continuous Render CPU Load:** 100 sustained frames rendered in 0.007s (~14,500 theoretical FPS capability)

> [!NOTE]
> Latency figures above reflect the Darwin arm64 testbed simulator. On physical Arduino UNO Q hardware, host Python latency on the QRB2210 quad Cortex-A53 is estimated at 3–8 ms per frame, with wire transmission and MCU rendering bounded by the 115,200 baud serial bus (~50–120 ms).

---

## 7. Stage 6.2.1 Final Acceptance Verification Matrix

| Acceptance Item | Specification | Implementation / Verification Status | Status |
|:---|:---|:---|:---:|
| **1. Homepage Nearest Location** | Display nearest named location instead of raw coords only. Check saved waypoints first, then `places_db.search_nearby`. Cache and refresh if moved >50m or after 30s. | `get_nearest_location()` implements 50m / 30s cache, queries `waypoint_mgr` then `places_db.search_nearby(lat, lon, 50km, 1)`. Formats distance + name cleanly. | **PASS** |
| **2. Status Badge Fidelity** | Status badges represent real runtime state. Never display fabricated sensor information or AI readiness. | Badges explicitly distinguish `FIX`, `POOR`, `STALE`, `PDR`, `DEMO`, `NO FIX`, `13Hz`, `CAL`, `NO CMP`, `REC`. AI readiness verifies GGUF model existence on disk. | **PASS** |
| **3. Fullscreen QWERTY Keyboard** | Standard 4-row layout, Shift single-tap auto-reset, double-tap Caps Lock, numbers/symbols page, context actions, bounce deduplication. | Full QWERTY keyboard with `Send` / `Search` / `Save` / `Done` context actions, 40ms bounce deduplication, long-press backspace repeat (400ms delay, 80ms interval), draft preservation across navigations. | **PASS** |
| **4. Integrated Waypoint Renaming** | Reusable keyboard for waypoint naming. | Tapping 'Rename' (`wp_name`) on `Screen.WAYPOINT_ACTIONS` opens QWERTY editor with current name; saving applies atomic rename in `waypoint_mgr`. | **PASS** |
| **5. Navigation Arrow Diagnostics** | Instrument arrow disappearance distinguishing 6 root causes. Explicit diagnostic status banners. Bounded lease ($\le 3000$ ms, host age $\le 1500$ ms). Automatic recovery. | `analyze_nav_diagnostics()` instruments `COMPASS_TIMEOUT`, `GNSS_TIMEOUT`, `LEASE_EXPIRED`, `RPC_DELAY`, `RENDERING_DELAY`, and `INVALID_SAMPLE`. Banner rendered on `Screen.NAVIGATION`. Leases verified. Automatic recovery tested. | **PASS** |
| **6. Quick Settings & Audio Recovery** | Non-destructive modal overlay, corrupted settings file recovery, no fake brightness controls. | Overlay intercepts input without clearing background view. `buzzer.py` safely recovers from corrupted `.survivex-sound` files. Hardware note for fixed 3.3V backlight. | **PASS** |
| **7. Dual Firmware Compilation** | Clean compilation of both Software SPI and Hardware SPI firmware. | Verified with `arduino-cli`: Soft SPI (170,268 B Flash / 94,272 B RAM) and Hard SPI (170,132 B Flash / 94,188 B RAM). | **PASS** |
| **8. Deployment Compatibility** | Update manifests, check assets script, ADB staging script with pre-flight backup and rollback instructions. | `NAVIGATION_MANIFEST.json` and `DEPLOYMENT_MANIFEST.json` updated with fresh SHA-256 digests. `check_assets.py` checks Qwen3.5-0.8B and all UI modules. `stage_navigation_adb.sh` includes automated backup and rollback commands. | **PASS** |
| **9. Regression Baseline** | All 216+ regression tests pass. Browser tests pass. | 227 / 227 tests pass in 12.49s. `test_rescue.mjs` and `test_browser_compass.mjs` pass cleanly. | **PASS** |
| **10. Visual Evidence** | 13 native 320×240 PNG screenshots and master contact sheet. | Generated in `docs/screenshots/stage6-2/` via `tools/render_screenshots.py`. | **PASS** |

---

## 8. File Modification Manifest

| File Path | Action | Description |
|:---|:---:|:---|
| `theme.py` | **Created** | Unified palette constants, capsule primitives, card/tile/badge renderers, and vector icon drawing routines. |
| `buzzer.py` | **Created** | Audio feedback manager with non-blocking dispatch, sound events enum, and resilient disk preference persistence. |
| `handheld.py` | **Updated** | Tactical Command Homepage with nearest location resolution, Fullscreen QWERTY Keyboard with context actions and long-press repeat, Standalone Compass dial, Quick Settings overlay, and navigation diagnostics. |
| `tests/test_stage62_ui.py` | **Created** | 11 automated regression tests for homepage routing, nearest location caching, QWERTY keyboard, context actions, waypoint renaming flow, navigation diagnostics, and audio feedback. |
| `tools/benchmarks/benchmark_ui_performance.py` | **Created** | UI performance benchmark measuring frame generation, wire encoding, RPC payload delta reduction, input latency, and memory footprint. |
| `tools/benchmarks/ui_performance_results.json` | **Created** | Structured benchmark telemetry output from performance suite. |
| `tools/render_screenshots.py` | **Created** | Automated headless renderer generating 13 native 320×240 PNG screenshots and master contact sheet. |
| `docs/screenshots/stage6-2/*` | **Created** | 13 native 320×240 PNG screenshots + 1 master contact sheet (`contact_sheet.png`). |
| `deploy/unoq/check_assets.py` | **Updated** | Updated asset validation script with Qwen3.5-0.8B model paths and Stage 6.2 UI script modules. |
| `deploy/unoq/NAVIGATION_MANIFEST.json` | **Updated** | Synchronized SHA-256 hashes of all 38 deployed system files. |
| `deploy/unoq/DEPLOYMENT_MANIFEST.json` | **Updated** | Added `theme.py`, `buzzer.py`, `phone_bridge.py`, and `Qwen3.5-0.8B-Q4_K_M.gguf`. |
| `deploy/unoq/stage_navigation_adb.sh` | **Updated** | Added automated pre-flight target backup, all UI script sync, and complete rollback instructions. |
| `docs/reports/STAGE_6_2_REPORT.md` | **Updated** | Comprehensive technical report and Stage 6.2.1 Final Acceptance Audit matrix. |
| `CHANGELOG.md` | **Updated** | Release notes documenting Stage 6.2 and Stage 6.2.1 deliverables. |
| `docs/INDEX.md` | **Updated** | Master index linking Stage 6.2 report and benchmark assets. |

---

## 9. Operational & Deployment Guidance

1. **Physical Device Boot:** When launching on Arduino UNO Q with `live_start=True` (or via `unoq_app.py`), SURVIVE-X opens directly into the Tactical Command Centre Homepage.
2. **Returning Home:** Tapping the Back button in any sub-menu or pressing `Action.BACK` on the rotary encoder returns the operator immediately to the Homepage.
3. **Quick Settings:** The Quick Settings overlay can be summoned from anywhere by holding the rotary encoder button for 1.2 seconds or tapping `SETTINGS` on the Homepage.
4. **Offline Inference:** The AI Assistant remains fully operational in the background; conversation history and draft inputs are preserved across screen transitions.
5. **Physical Hardware Validation Notice:** All simulator, test suite, and firmware compile checks have passed. Physical bench validation on actual UNO Q hardware with connected ILI9341 display, XPT2046 touch, and QMC5883P sensor should be performed prior to wilderness deployment (`PHYSICAL VALIDATION REQUIRED`).
