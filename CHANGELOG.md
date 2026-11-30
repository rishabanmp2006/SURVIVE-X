# Changelog

All notable changes to the **SURVIVE-X** project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Release versions directly reflect actual project Git tags.

---

## [Unreleased] / [Stage 6.2 & 6.2.1] - 2026-11-30

**Premium Handheld UI & Final Acceptance Audit**: Tactical Command Centre Homepage, Nearest Location Resolution with 50m / 30s Caching, Fullscreen QWERTY Keyboard with Context-Sensitive Actions, Long-Press Repeat & Bounce Deduplication, Standalone Tactical Compass Dial, Navigation Arrow Root-Cause Diagnostics, Non-Destructive Quick Settings Overlay, Unified Theme Engine, and Audio Feedback System.

### Milestone Stages Added in Stage 6.2 & 6.2.1
- **Tactical Command Centre Homepage (`Screen.HOME`)**:
  - Implemented 6-tile tactical grid layout (Survival AI, Navigation, Compass, Places, Black Box, System) with procedural vector iconography.
  - Added live dual telemetry cards: Heading card (degree + cardinal) and Position card with nearest named location resolution (prioritizing saved waypoints, then offline gazetteer) and distance decay caching (refreshed when moved > 50m or after 30s).
  - Enforced strict runtime status badge fidelity: `FIX`, `POOR`, `STALE`, `PDR`, `DEMO`, `NO FIX`, `13Hz`, `CAL`, `NO CMP`, and real `REC` state; zero fabricated AI readiness (checks GGUF model existence).
  - Added bottom status & quick control bar with offline indicator, Black Box state, and Quick Settings launcher.
- **Fullscreen QWERTY & Symbols Keyboard**:
  - Integrated 4-row QWERTY keyboard layout with dynamic Shift single-tap auto-reset, double-tap Caps Lock latching, and dedicated numbers/symbols mode (`1234567890`, `-/:;()$&@"`, etc.).
  - Added context-sensitive submit action button: `Send` (`send`) for AI assistant, `Search` (`search`) for place queries, `Save` (`done`/`apply`) for waypoints/coordinates, and `Done` (`done`).
  - Added 40ms contact bounce deduplication filter to eliminate phantom keystrokes on resistive touchscreens.
  - Added long-press backspace repeat: latches after 400ms hold, repeating deletion every 80ms without blocking UI thread.
  - Integrated waypoint renaming: tapping 'Rename' on `Screen.WAYPOINT_ACTIONS` opens QWERTY editor and applies atomic rename on save.
  - Preserved draft text across screen navigations.
- **Standalone Tactical Compass Dial (`Screen.STATUS` Page 3)**:
  - Added 96px diameter circular compass dial with dynamic dual-color needle, cardinal markers (N in Red, S/E/W in Muted), declination telemetry, and calibration status.
- **Navigation Reliability & Root-Cause Diagnostics (`Screen.NAVIGATION`)**:
  - Instrumented arrow suspension distinguishing 6 root causes: `COMPASS_TIMEOUT`, `GNSS_TIMEOUT`, `LEASE_EXPIRED`, `RPC_DELAY`, `RENDERING_DELAY`, and `INVALID_SAMPLE`.
  - Added explicit diagnostic status banner on navigation screen when directional chevron is paused.
  - Audited bounded lease durations: strictly $\le 3000$ ms in firmware, host age $\le 1500$ ms. Verified automatic recovery when trusted sensors return.
- **Non-Destructive Quick Settings Overlay**:
  - Added modal overlay invoked via Homepage `SETTINGS` or rotary encoder long press (>1.2s), providing sound feedback toggling, hardware backlight notes (fixed 3.3V), telemetry status, and safe system shutdown.
- **Unified Theme & Audio Feedback**:
  - Consolidated palette into `theme.py` with strict 320×240 bounds checking.
  - Added `buzzer.py` supporting non-blocking sound event dispatch with `.survivex-sound` disk preference persistence and resilient corrupted file recovery.
- **Performance Benchmarks & Target Deployment**:
  - Added `tools/benchmarks/benchmark_ui_performance.py`: measures host frame generation (0.024–0.085 ms), wire encoding (0.687 ms), RPC delta bandwidth reduction (86.4% on Home, 90.1% in keyboard), hit-testing latency (0.28 µs), and memory consumption (43.2 MB RSS, 2.1% of UNO Q 2GB RAM budget).
  - Updated asset manifests (`NAVIGATION_MANIFEST.json`, `DEPLOYMENT_MANIFEST.json`) and validation tool (`check_assets.py`) for Qwen3.5-0.8B and UI modules.
  - Updated ADB staging script (`stage_navigation_adb.sh`) with automated target backup, dual firmware compilation instructions (Soft SPI default / Hard SPI), and rollback commands.
- **Verification & Documentation**:
  - Added 11 automated unit tests in `tests/test_stage62_ui.py` (total 227 passing tests, 100% pass rate).
  - Generated 13 native 320×240 PNG screenshots and master contact sheet in `docs/screenshots/stage6-2/`.
  - Verified clean dual firmware compilation with `arduino-cli`: Software SPI (170,268 B Flash / 94,272 B RAM) and Hardware SPI (170,132 B Flash / 94,188 B RAM).

## [v6.1.2] - 2026-11-28

**Physical UNO Q Integration Checkpoint**: 216 passing automated tests, touchscreen responsiveness, 5-point affine calibration, Software SPI isolation, and physical navigation validation on Qualcomm QRB2210 ARM64 + STM32U585 MCU.

### Milestone Stages Consolidated in v6.1.2

#### Stage 6.1.2 — Touch Responsiveness & Navigation Rendering Polish
- **5-Point Affine Touchscreen Calibration**:
  - Implemented least-squares 6-parameter affine transformation solver ($x = A \cdot u + B \cdot v + C$, $y = D \cdot u + E \cdot v + F$) with Root Mean Square Error (RMSE) validation.
  - Physically measured residual error on hardware: **RMSE = 5.94 pixels** (Corners: 3.0–3.6 px, Center: 11.2 px).
  - Maintained backward compatibility for legacy 3-point calibration format.
- **Tolerant Hit Testing**:
  - Added 3-pixel boundary margin expansion to touch targets, eliminating unresponsive edge taps.
- **Continuous Touch Debounce & Queue Drain**:
  - Added non-blocking touch event processing in `BridgeLink` during pending frame transmission, preventing dropped taps.
- **Shortest-Arc Dial Rotation**:
  - Implemented circular modulo angular difference in `unoq_sketch` dial motion, ensuring directional arrow turns along the minimal rotational arc without 360° visual snap-back.
- **Visual Navigation Lease Extension**:
  - Extended visual arrow persistence up to 1.5 seconds during brief magnetic sample pauses (up to 121 ms observed on bench setup).

#### Stage 6.1.1 — Dedicated Software SPI Touch Backend
- **Software SPI Driver**:
  - Implemented selectable bit-banged Software SPI driver for XPT2046 resistive touch controller (`T_CS` = D6, `T_CLK` = D7, `T_DIN` = A2, `T_DO` = A3).
  - Configurable compile-time macro `#define TOUCH_USE_SOFT_SPI 1` defaulting to Software SPI for demonstration builds.
  - Successfully eliminated SPI bus contention between high-rate ILI9341 display updates and touch sampling.

#### Stage 6.1.0 — High-Refresh Navigation Arrow Rendering
- Real-time navigation arrow rendering with anti-aliased edge smoothing.
- Dynamic bearing and compass heading interpolation.

#### Stage 5.5.3 — Production Graphical Reliability & Optimization
- Tuned fragment pacing (15ms) and retry parameters for transient `ERR:BUSY` responses.
- Fixed persistent STM32 Hardware Bridge Ready boot banner overlap on top navigation header.
- Verified delta-compression frame streaming with 175.5 ms latency.

#### Stage 5.5.2 — Reliable Graphical Frame Transactions
- Paced RPC transactions with 80-byte fragment boundaries.
- Incremental encoder synchronization and sequence verification.

#### Stage 5.5.1 — Recursive Mutex Deadlock Fix
- Resolved Zephyr RTOS recursive mutex acquisition in `unoq_sketch.ino` (`acceptPart()`), eliminating unmatched lock retention and main loop starvation.

#### Stage 5.4.1 — Navigation RPC Reliability Repair
- Bounded sensor heartbeat verification and stale reading rejection.
- Paced fragment transmission to prevent MCU serial buffer overflow.

#### Stage 5.4.0 — Physical QMC5883P Compass Integration
- Direct I2C interface on dedicated SDA/SCL header (address `0x2C`, chip ID `0x80`).
- Continuous 100 Hz ODR initialization sequence.
- Hard-iron and soft-iron calibration pipeline (`bench_compass_cal.json`).

#### Stage 5.1B — Wireless Phone GNSS Bridge
- Browser-based GNSS and device orientation streaming over local Wi-Fi hotspot.
- NMEA 0183 GGA/RMC sentence ingestion and checksum validation.

#### Stage 5.0 — Initial Arduino UNO Q Hardware Bring-Up
- Dual-core Qualcomm QRB2210 ARM64 Linux + STM32U585 Zephyr RTOS deployment architecture.
- Arduino Router Bridge RPMSG communication scaffolding.

---

## [v1.0.0-rc1] - 2026-11-21

**Release Candidate: Software Verified**
- Complete terrestrial survival stack verified in simulation.
- Offline OpenStreetMap SQLite R-Tree spatial engine covering regional emergency points of interest.
- Global GeoNames spatial database integration (12M+ records, < 15 ms cold-start search).
- GHOST pedestrian dead reckoning (PDR) with Weinberg adaptive stride estimation and GPS consensus override.
- Offline Qwen3.5-0.8B Q4_K_M conversational assistant integration (17/18 survival scenarios passing).

---

## [v0.9.0] - 2026-11-20

**Black Box Reliability Baseline**
- End-to-end stress testing of the cryptographic journey recorder under process crash and memory pressure.
- WAL journal integrity verification and recovery upon abrupt termination.

---

## [v0.8.0] - 2026-11-20

**Offline Journey Black Box and Rescue Forensics**
- Tamper-evident SHA-256 event chaining for search-and-rescue forensic verification.
- Offline single-file HTML/JS review dashboard (`rescue.html`).

---

## [v0.6.0] - 2026-11-20

**Stage 6 Software Baseline**
- Profile 3 asynchronous incremental display protocol and mock display adapter.
- Two-way input event streaming (touch, joystick, rotary encoder).
