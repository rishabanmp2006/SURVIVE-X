# SURVIVE-X — Engineering Documentation

Welcome to the **SURVIVE-X** technical documentation library. This directory contains detailed architecture specifications, hardware schematics, milestone reports, independent audits, and physical validation results.

---

## 1. Documentation Map

```
docs/
├── INDEX.md                 # Complete categorized document index
├── architecture/            # Core system designs & technical specifications
│   ├── GHOST_MODE_IMPLEMENTATION_REPORT.md  # Inertial dead reckoning & gait model
│   ├── PHONE_BRIDGE.md                      # Zero-install wireless phone sensor bridge
│   └── WORLD_PLACES.md                      # 12M+ record offline GeoNames spatial engine
├── audits/                  # Independent safety & integration audit reports
│   ├── GHOST_MODE_INDEPENDENT_AUDIT.md      # Mathematical & safety audit of PDR
│   ├── STAGE_5_0_HARDWARE_READINESS_AUDIT.md# Pinout & peripheral electrical audit
│   ├── STAGE_5_1_NAVIGATION_INTEGRITY_REPORT.md # Bearing & distance invariant audit
│   ├── STAGE_5_4_INDEPENDENT_AUDIT.md       # QMC5883P physical compass audit
│   └── SURVIVE_X_UNO_Q_DEPLOYMENT_READINESS.md # Production staging readiness
├── reports/                 # Milestone engineering progress reports
│   ├── STAGE4.md            # Offline spatial search & database architecture
│   ├── STAGE6.md            # Dual-core RPC protocol & streaming frame rendering
│   ├── STAGE8.md            # Cryptographic journey logging & forensic export
│   ├── STAGE_5_1B_COMPLETION_REPORT.md  # Wireless phone GNSS integration
│   ├── STAGE_5_4_REPORT.md              # Physical QMC5883P compass bring-up
│   ├── STAGE_5_4_1_REPORT.md            # Navigation RPC reliability repair
│   ├── STAGE_5_5_1_REPORT.md            # Graphical RPC mutex recursive fix
│   ├── STAGE_5_5_2_REPORT.md            # Reliable frame transaction protocol
│   ├── STAGE_5_5_3_REPORT.md            # Production display performance tuning
│   ├── STAGE_6_1_REPORT.md              # Smooth navigation rotation & dial rendering
│   ├── STAGE_6_1_1_REPORT.md            # Software SPI touchscreen driver
│   ├── STAGE_6_1_2_REPORT.md            # Touch responsiveness & 5-point calibration
│   └── STAGE12_1_SAMPLES.md             # LLM survival conversation evaluation
└── validation/              # Physical hardware testing logs & photographic evidence
    └── STAGE_6_1_2_PHYSICAL_RESULTS.md  # Physical bench verification logs
```

For quick access to individual documents, see the [Master Documentation Index](file:///Users/kavya/SURVIVE-X-QWEN-OPT/docs/INDEX.md).
