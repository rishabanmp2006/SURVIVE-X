# SURVIVE-X — Master Documentation Index

This index categorizes all engineering documents, architectural specifications, independent audit reports, and milestone implementation logs across the project.

---

## 1. System Architecture & Core Subsystems

- [GHOST Mode Implementation Report](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/architecture/GHOST_MODE_IMPLEMENTATION_REPORT.md)
  - Pedestrian Dead Reckoning (PDR), Weinberg adaptive stride estimation, step detection filtering, and multi-source GPS consensus override.
- [Phone Bridge Specification](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/architecture/PHONE_BRIDGE.md)
  - Zero-install browser-based sensor bridge serving NMEA GNSS sentences and device orientation over local Wi-Fi hotspot UDP sockets.
- [World Gazetteer Architecture](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/architecture/WORLD_PLACES.md)
  - 12+ million record global GeoNames SQLite index with cold-start binary search and bounded RAM caching.
- [Hardware Architecture & Wiring Guide](file:///Users/kavya/SURVIVE-X-QWEN-OPT/hardware/README.md)
  - Complete pinout tables, 3.3V electrical requirements, and bus isolation architecture.

---

## 2. Independent Audits & Verification Reports

- [Stage 5.0 Hardware Readiness Audit](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/audits/STAGE_5_0_HARDWARE_READINESS_AUDIT.md)
  - Electrical verification of 3.3V logic, I2C pullups, SPI pin mappings, and power consumption.
- [Stage 5.1 Navigation Integrity Report](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/audits/STAGE_5_1_NAVIGATION_INTEGRITY_REPORT.md)
  - Haversine numerical precision, bearing boundary conditions, and heading normalization audit.
- [Stage 5.4 Independent Compass Audit](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/audits/STAGE_5_4_INDEPENDENT_AUDIT.md)
  - Verification of QMC5883P initialization registers, hard/soft iron calibration, and fail-safe recovery.
- [GHOST Mode Independent Audit](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/audits/GHOST_MODE_INDEPENDENT_AUDIT.md)
  - Comprehensive safety audit of inertial estimation under GPS jamming and spoofing conditions.
- [UNO Q Deployment Readiness Audit](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/audits/SURVIVE_X_UNO_Q_DEPLOYMENT_READINESS.md)
  - Target system validation, Debian 13 environment prerequisites, and asset hash manifests.

---

## 3. Development Staging & Progress Reports

| Milestone | Document | Summary |
|:---|:---|:---|
| **Stage 4** | [STAGE4.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE4.md) | Offline OSM spatial indexing, R-Tree queries, and emergency POI search |
| **Stage 6** | [STAGE6.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE6.md) | Asynchronous dual-core RPC protocol and incremental display streaming |
| **Stage 8** | [STAGE8.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE8.md) | Cryptographic SHA-256 event journaling and incident ledger recovery |
| **Stage 5.1B** | [STAGE_5_1B_COMPLETION_REPORT.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE_5_1B_COMPLETION_REPORT.md) | Phone Wi-Fi GNSS hotspot integration and NMEA sentence parsing |
| **Stage 5.4** | [STAGE_5_4_REPORT.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE_5_4_REPORT.md) | Physical QMC5883P I2C compass integration and hard-iron calibration |
| **Stage 5.4.1** | [STAGE_5_4_1_REPORT.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE_5_4_1_REPORT.md) | Navigation RPC fragment pacing and sensor heartbeat reliability |
| **Stage 5.5.1** | [STAGE_5_5_1_REPORT.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE_5_5_1_REPORT.md) | Zephyr RTOS recursive mutex repair in `unoq_sketch` |
| **Stage 5.5.2** | [STAGE_5_5_2_REPORT.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE_5_5_2_REPORT.md) | Graphical frame transaction reliability and ERR:BUSY recovery |
| **Stage 5.5.3** | [STAGE_5_5_3_REPORT.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE_5_5_3_REPORT.md) | Production display optimization, delta compression, and boot banner fix |
| **Stage 6.1** | [STAGE_6_1_REPORT.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE_6_1_REPORT.md) | High-refresh navigation arrow rendering and shortest-arc dial rotation |
| **Stage 6.1.1** | [STAGE_6_1_1_REPORT.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE_6_1_1_REPORT.md) | Dedicated Software SPI backend for XPT2046 touchscreen controller |
| **Stage 6.1.2** | [STAGE_6_1_2_REPORT.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE_6_1_2_REPORT.md) | 5-point affine touch calibration, debounce tuning, and rendering polish |
| **Stage 12.1** | [STAGE12_1_SAMPLES.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/reports/STAGE12_1_SAMPLES.md) | Qwen 2.5 survival decision-making conversation sample evaluations |

---

## 4. Physical Validation & Field Logs

- [Stage 6.1.2 Physical Results](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/validation/STAGE_6_1_2_PHYSICAL_RESULTS.md)
  - Physical flash size: 161,672 bytes (20% of 1MB flash)
  - Static RAM: 90,732 bytes (31% of 288KB RAM)
  - Measured compass rate: 13.01 Hz
  - Measured delta frame latency: 175.5 ms
