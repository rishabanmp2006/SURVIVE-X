# Changelog

All notable changes to the **SURVIVE-X** project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Release versions directly reflect actual project Git tags.

---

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
