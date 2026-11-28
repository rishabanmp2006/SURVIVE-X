# Changelog

All notable changes to the **SURVIVE-X** project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [v6.1.2] - 2026-11-28

### Added
- **5-Point Affine Touch Calibration**:
  - Implemented least-squares 6-parameter affine transformation solver ($x = A \cdot u + B \cdot v + C$, $y = D \cdot u + E \cdot v + F$) with Root Mean Square Error (RMSE) validation.
  - Rejection filters for collinear, distorted, or high-residual touch samples (RMSE > 8.0 px).
  - Backward compatibility for legacy 3-point calibration lists and dictionaries.
- **Tolerant Hit Testing**:
  - Added 3-pixel boundary margin expansion to touch targets, eliminating unresponsive edge and seam taps.
- **Continuous Touch Debounce & Queue Drain**:
  - Added non-blocking touch event processing in `BridgeLink` during pending frame transmission, eliminating dropped taps.
- **Shortest-Arc Dial Rotation**:
  - Implemented circular modulo angular difference in `unoq_sketch` dial motion, ensuring directional arrow turns along the minimal rotational arc without 360° visual snap-back.
- **Visual Navigation Lease Extension**:
  - Maintained smooth arrow animation up to 1.5 seconds during brief magnetic sample pauses.
- **Repository Reorganization**:
  - Relocated 22 documentation files into categorized `docs/` directories (`architecture/`, `audits/`, `reports/`, `validation/`).
  - Organized test suite into `tests/` with 216 passing regression tests.
  - Relocated benchmarks and tools into `tools/benchmarks/`, `tools/data/`, and `tools/web/`.
  - Added supporting architecture guides (`hardware/README.md`, `data/README.md`, `models/README.md`, `tools/README.md`, `docs/INDEX.md`).

---

## [v6.1.1] - 2026-11-28

### Added
- **Dedicated Software SPI Touch Backend**:
  - Implemented selectable bit-banged Software SPI driver for XPT2046 resistive touch controller (`T_CS` = D6, `T_CLK` = D7, `T_DIN` = A2, `T_DO` = A3).
  - Configurable compile-time macro `#define TOUCH_USE_SOFT_SPI 1` defaulting to Software SPI for demonstration builds.
  - Completely resolved physical SPI bus contention between high-rate ILI9341 display updates and touch sampling.

---

## [v6.1.0] - 2026-11-28

### Added
- **High-Refresh Smooth Navigation Arrow**:
  - Real-time navigation arrow rendering with anti-aliased edge smoothing.
  - Dynamic bearing and compass heading interpolation.

---

## [v5.5.3] - 2026-11-28

### Fixed
- **Production Graphical Transaction Reliability**:
  - Tuned fragment pacing (15ms) and retry parameters for transient `ERR:BUSY` responses.
  - Fixed persistent STM32 Hardware Bridge Ready boot banner overlap on top navigation header.
  - Verified delta-compression frame streaming with 175.5 ms latency.

---

## [v5.5.2] - 2026-11-28

### Added
- **Bidirectional Graphical Frame Protocol**:
  - Paced RPC transactions with 80-byte fragment boundaries.
  - Incremental encoder synchronization and sequence verification.

---

## [v5.5.1] - 2026-11-28

### Fixed
- **Recursive Mutex Deadlock**:
  - Resolved Zephyr RTOS recursive mutex acquisition in `unoq_sketch.ino` (`acceptPart()`), eliminating unmatched lock retention and main loop starvation.

---

## [v5.4.1] - 2026-11-28

### Fixed
- **Navigation RPC Fragment Pacing**:
  - Bounded sensor heartbeat verification and stale reading rejection.
  - Paced fragment transmission to prevent MCU serial buffer overflow.

---

## [v5.4.0] - 2026-11-27

### Added
- **Physical QMC5883P Compass Integration**:
  - Direct I2C interface on dedicated SDA/SCL header (address `0x2C`, chip ID `0x80`).
  - Continuous 100 Hz ODR initialization sequence.
  - Hard-iron and soft-iron calibration pipeline (`bench_compass_cal.json`).

---

## [v5.1.0] - 2026-11-27

### Added
- **Zero-Install Wireless Phone Bridge**:
  - Browser-based GNSS and device orientation streaming over local Wi-Fi hotspot.
  - NMEA 0183 GGA/RMC sentence ingestion and checksum validation.

---

## [v5.0.0] - 2026-11-27

### Added
- **Initial Arduino UNO Q Hardware Bring-Up**:
  - Dual-core ARM64 Linux + STM32 Zephyr RTOS deployment architecture.
  - Arduino Router Bridge RPMSG communication scaffolding.

---

## [v1.0.0] - 2026-11-20

### Added
- **Core Survival System**:
  - Offline OpenStreetMap SQLite R-Tree spatial engine.
  - GHOST pedestrian dead reckoning (PDR).
  - Cryptographic SHA-256 event ledger and rescue review web interface.
  - Offline Qwen 2.5 0.5B Instruct LLM emergency triage integration.
