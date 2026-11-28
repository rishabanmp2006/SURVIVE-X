# SURVIVE-X

<div align="center">

![Platform](https://img.shields.io/badge/Platform-Arduino%20UNO%20Q%204GB%20%7C%2032GB%20eMMC-blue?style=flat-square)
![Processor](https://img.shields.io/badge/SoC-Qualcomm%20QRB2210%20%2B%20STM32U585-blueviolet?style=flat-square)
![OS](https://img.shields.io/badge/OS-Debian%2013%20%7C%20Zephyr%20RTOS%201.1.0-green?style=flat-square)
![Tests](https://img.shields.io/badge/Tests-216%20Passing%20(100%25)-brightgreen?style=flat-square)
![Firmware](https://img.shields.io/badge/Firmware-170%20kB%20Flash%20%7C%2094%20kB%20RAM-orange?style=flat-square)
![Release](https://img.shields.io/badge/Release-v6.1.2-purple?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-lightgrey?style=flat-square)

**Rugged, Fully Offline Wilderness Navigation & Survival Computer**  
*Built for extreme environments, disaster resilience, and zero-infrastructure conditions.*

[Features](#-key-features) • [Hardware Architecture](#-hardware-architecture) • [Performance](#-physical-benchmarks--stage-metrics) • [Quick Start](#-quick-start) • [Documentation](#-documentation)

</div>

---

## 🧭 Project Overview

**SURVIVE-X** is an open-source, self-contained wilderness survival and tactical navigation computer designed to operate indefinitely without internet connectivity, cellular networks, or cloud APIs. Running on the **Arduino UNO Q (4GB RAM / 32GB Storage)** dual-core architecture, it combines high-performance Linux application services with deterministic, hard-real-time microcontroller hardware management.

### Operational Principles
- **100% Offline by Design**: All spatial indices, survival databases, dead-reckoning models, and neural inference run entirely on local silicon.
- **Dual-Core Heterogeneous Processing**: Real-time sensor sampling, resistive touch polling, and TFT graphics are offloaded to the STM32U585 MCU, preserving Qualcomm QRB2210 ARM64 Linux CPU capacity for navigation and AI triage.
- **Fail-Safe Sensor Fusion**: Blends live GNSS, physical 3-axis electronic compass heading, and step-based inertial dead reckoning (GHOST mode) with automatic fallback and tamper-evident cryptographic event logging.

---

## ⚡ Key Features

- **Multi-Sensor Navigation Engine**:
  - Live wireless GNSS fix ingestion via NMEA 0183 sentences.
  - Dedicated **QMC5883P** 3-axis I2C electronic compass operating at ~13 Hz with hard/soft-iron calibration.
  - Shortest-arc circular dial animation and 360° heading normalization with magnetic declination correction.
- **GHOST Mode (Inertial Pedestrian Dead Reckoning)**:
  - Continues navigation inside canyons, dense tree canopy, or under active GPS jamming/spoofing.
  - Continuous step detection, Weinberg adaptive stride estimation, and multi-fix consensus recovery.
- **Offline Spatial Gazetteer**:
  - Local SQLite R-Tree spatial index and FTS5 full-text search covering hospitals, water sources, shelters, and emergency assets.
  - Optional global GeoNames index containing **12+ million populated places** queryable in under 15 ms.
- **Local Language Model (LLM) Emergency Triage**:
  - Embedded **Qwen3.5-0.8B Q4_K_M** (516.8 MB GGUF, hybrid recurrent/linear attention) for conversational first aid and wilderness troubleshooting.
  - Fits comfortably within the 4GB RAM budget with over 2.9 GB free headroom, backed by deterministic rule-based safety fallbacks.
- **Cryptographic Journey Ledger**:
  - Continuous SHA-256 hash-chained event journaling for forensic incident analysis and search-and-rescue verification.
  - Standalone, zero-dependency offline web inspector ([tools/web/rescue.html](tools/web/rescue.html)) for field incident review.

---

## 🛠 Hardware Architecture

```mermaid
flowchart TD
    subgraph Host ["Linux Application Processor (Qualcomm QRB2210 Quad Cortex-A53 @ up to 2.0 GHz)"]
        APP["Survival Core Engine (app.py)"]
        NAV["Navigation & Haversine Engine (navigation.py)"]
        GHOST["GHOST PDR Inertial Model (ghost_mode.py)"]
        SPATIAL["Spatial Search & R-Tree (places.db)"]
        JOURNEY["Cryptographic Event Journal (journey.py)"]
        LLM["Qwen3.5-0.8B Q4_K_M (llama-server)"]
        BRIDGE["UnoQ BridgeLink (unoq_bridge.py)"]
        
        APP --> NAV
        APP --> GHOST
        APP --> SPATIAL
        APP --> JOURNEY
        APP --> LLM
        APP --> BRIDGE
    end

    subgraph MCU ["Real-Time Microcontroller (STM32U585 ARM Cortex-M33 @ Zephyr RTOS 1.1.0)"]
        ROUTER["Arduino Router Bridge (RPMSG RPC)"]
        SKETCH["Firmware Engine (unoq_sketch.ino)"]
        TFT["ILI9341 320x240 Display (Hardware SPI)"]
        TOUCH["XPT2046 Controller (Dedicated Software SPI)"]
        COMPASS["QMC5883P Magnetometer (I2C 0x2C @ 100Hz ODR)"]
        INPUTS["Analog Joystick & Rotary Encoder (ADC / GPIO)"]
        
        ROUTER <--> SKETCH
        SKETCH --> TFT
        SKETCH <--> TOUCH
        SKETCH <--> COMPASS
        SKETCH <--> INPUTS
    end

    BRIDGE <== "Shared Memory IPC / ttyRPMSG (sx_part / sx_event)" ==> ROUTER
```

### Hardware Pinout Summary (3.3V Logic)

| Peripheral | Signal | UNO Q Pin | Interface | Description |
|:---|:---|:---:|:---:|:---|
| **ILI9341 TFT** (320×240) | `CS`, `DC`, `RST` | **D10**, **D9**, **D8** | Hardware SPI | High-speed display pipeline |
| | `MOSI`, `SCK` | **D11**, **D13** | Hardware SPI | 16-bit 565 RGB streaming |
| **XPT2046 Touch** | `T_CS`, `T_CLK` | **D6**, **D7** | Software SPI | Dedicated touch bus (no bus contention) |
| | `T_DIN`, `T_DO` | **A2**, **A3** | Software SPI | Bit-banged SPI command/data |
| **QMC5883P Compass** | `SDA`, `SCL` | **D18**, **D19** | Hardware I2C | Address `0x2C`, 100 Hz ODR |
| **Analog Joystick** | `VRx`, `VRy`, `SW` | **A0**, **A1**, **D4** | ADC / GPIO | Navigation panning & selection |
| **Rotary Encoder** | `CLK`, `DT`, `SW` | **D2**, **D3**, **D5** | GPIO Interrupt | Menu cycling & scroll adjustment |

*For complete wiring diagrams and electrical characteristics, see [Hardware Architecture & Wiring Guide](hardware/README.md).*

---

## 📊 Physical Benchmarks & Stage Metrics

Measurements below are physically collected on production hardware (Arduino UNO Q 4GB + ILI9341 320×240 + QMC5883P + XPT2046) and labelled with their corresponding developmental stage:

| Metric | Target Specification | Physically Measured | Stage / Provenance | Status |
|:---|:---:|:---:|:---:|:---:|
| **Compass Acquisition Rate** | ≥ 10.0 Hz | **13.01 Hz** (782 samples / 60.09 s) | Stage 5.4.1 / 5.5.3 Diagnostic | **PASS** |
| **Compass I2C Communication** | 0 errors | **0 errors / 0 reconnects** | Stage 5.4.1 / 5.5.3 Diagnostic | **PASS** |
| **Touchscreen Sampling Rate** | 100 Hz | **Configured Target: 100 Hz** (pressure polling; host delay ≤ 21 ms) | Stage 6.1.1 / 6.1.2 Telemetry | **CONFIGURED** |
| **Touchscreen Calibration Error** | RMSE < 8.0 px | **RMSE = 5.94 px** (Center: 11.2 px; Corners: 3.0–3.6 px) | Stage 6.1.2 5-Point Affine | **PASS** |
| **Delta Frame Render Latency** | < 250 ms | **175.5 ms** (5 records, 14 fragments) | Stage 5.5.3 Diagnostic | **PASS** |
| **Full Frame Render Latency** | < 3,000 ms | **2,471.4 ms** (15 records, 44 fragments) | Stage 5.5.3 Diagnostic | **PASS** |
| **STM32 Firmware Flash Memory** | < 800 kB (100%) | **170,268 bytes (21.3%)** [Soft SPI] / **170,132 bytes** [Hard SPI] | Stage 6.1.2 Compilation | **PASS** |
| **STM32 Firmware Static RAM** | < 288 kB (100%) | **94,272 bytes (32.7%)** [Soft SPI] / **94,188 bytes** [Hard SPI] | Stage 6.1.2 Compilation | **PASS** |
| **Host Linux Memory Budget (4GB)** | < 2,500 MB | **~1,043.8 MB active (~2,956 MB / ~72% free headroom)** | Stage 6.1.2 / Benchmark | **PASS** |
| **Automated Regression Suite** | 100% Passing | **216 / 216 tests passing** | Automated Test Suite | **PASS** |

---

## 🔍 Physically Demonstrated Features vs. Future Plans

To maintain rigorous engineering honesty, demonstrated capabilities are strictly distinguished from ongoing and planned developments:

### Physically Demonstrated on Target (v6.1.2)
- **QMC5883P Physical Compass**: I2C acquisition (0x2C), hard/soft-iron calibration, and heading derivation.
- **Wireless Phone GNSS Bridge**: Browser-based NMEA 0183 GPS streaming, mobile orientation ingestion, and location-off detection.
- **Graphical Display Pipeline**: Dual-core RPC framed transmission, delta-compressed streaming, and ILI9341 320×240 rendering.
- **Dual SPI Touch Backends**: Default bit-banged Software SPI (D6, D7, A2, A3) and selectable Hardware SPI firmware variants.
- **5-Point Affine Calibration**: Interactive calibration tool with 5.94 px RMSE residual validation.
- **Offline Language Model**: Qwen3.5-0.8B Q4_K_M running via `llama-server` on quad Cortex-A53 cores (17/18 survival scenarios passing).
- **Offline Geographic Search**: Sub-millisecond SQLite R-Tree spatial indexing and 12M+ record global GeoNames search.
- **Cryptographic Journey Ledger**: SHA-256 hash-chained event journaling and offline browser forensic inspector ([tools/web/rescue.html](tools/web/rescue.html)).

### Remaining Physical Observations & Known Disclosures
- **Magnetic Sample Gaps**: Telemetry in Stage 6.1.1/6.1.2 recorded occasional magnetic sample gaps up to **121 ms**. Potential causes include breadboard jumper sensitivity or solder joint resistance; root cause remains under active investigation.
- **Navigation Arrow Behavior**: Operator observation assessed arrow responsiveness at ~70% satisfaction during bench movement. Visual lease extension (up to 1.5 s) was introduced in Stage 6.1.2 to prevent the arrow from momentarily vanishing during brief magnetic sample pauses. Arrow animation FPS has not yet been instrumented on target.

### Planned Future Developments
- **Automatic Startup on External Power**: A systemd service file is provisioned in `deploy/unoq/survivex.service`, but the application is currently started manually via `python unoq_app.py`.
- **Automatic Black Box Recording from Boot**: Automatic boot-time recording is planned; journeys are currently recorded on demand via UI or test scripts.
- **Soldered 5×7 cm Perfboard Assembly**: Migrating from the current breadboard/jumper-wire prototype to a compact soldered carrier board.
- **3 mm Acrylic Handheld Enclosure**: Custom laser-cut enclosure for field deployment.
- **Final Power & Battery Management**: Dynamic CPU governor tuning and display backlight sleep modes.

---

## 🚀 Quick Start

### 1. Workstation Simulation Mode (macOS / Linux)
Develop, test, and preview SURVIVE-X entirely on your local machine using the built-in Pygame graphical simulator:

```bash
# Clone the repository
git clone https://github.com/survive-x/survive-x.git
cd survive-x

# Create virtual environment and install dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run the 320x240 Handheld Simulator
python app.py --handheld --simulate
```

### 2. Running Regression Tests
```bash
# Execute the complete 216-test suite
.venv/bin/python -m unittest discover -s tests

# Run offline browser inspection tests
node tests/test_browser_compass.mjs
node tests/test_rescue.mjs
```

### 3. Compiling MCU Firmware (Arduino UNO Q)
```bash
# Compile Default Software SPI Firmware:
arduino-cli compile \
  --fqbn arduino:zephyr:unoq \
  --libraries /home/arduino/Arduino/libraries \
  unoq_sketch/

# Or Compile Hardware SPI Firmware Variant:
arduino-cli compile \
  --fqbn arduino:zephyr:unoq \
  --libraries /home/arduino/Arduino/libraries \
  --build-property "compiler.cpp.extra_flags=-DTOUCH_USE_SOFT_SPI=0" \
  unoq_sketch/
```

### 4. Running Hardware Diagnostics on Target
```bash
# 60-Second live compass frequency and error audit
python diag_compass_60s.py

# Graphical RPC round-trip and frame transaction audit
python diag_graphical_frame.py

# Interactive 5-point touchscreen calibration
python touch_calibration.py
```

---

## 📁 Repository Organization

```
SURVIVE-X/
├── hardware/                # Hardware architecture, schematics & pinout specifications
│   └── README.md
├── data/                    # Spatial databases, GeoNames gazetteer & waypoint stores
│   └── README.md
├── models/                  # Offline LLM weights setup & memory budgets
│   └── README.md
├── docs/                    # Master documentation library & reports
│   ├── INDEX.md             # Complete categorized document index
│   ├── architecture/        # GHOST dead-reckoning, phone bridge & gazetteer design
│   ├── audits/              # Independent safety, navigation & deployment audits
│   ├── reports/             # Milestone engineering reports (Stages 4 through 6.1.2)
│   └── validation/          # Physical hardware test logs & metrics
├── tools/                   # Standalone diagnostics, benchmarks & web utilities
│   ├── benchmarks/          # LLM, PDR, and SQLite benchmark suites
│   ├── data/                # Bounded OSM data extraction tools
│   └── web/                 # Offline Chrome rescue inspector & phone sensor bridge
├── tests/                   # Complete automated test suite (216 unit/integration tests)
├── unoq_sketch/             # Production STM32 companion firmware (Software & Hardware SPI)
├── diag_tft_sketch/         # Standalone TFT test firmware
├── app.py                   # Main handheld application entrypoint
├── unoq_app.py              # Physical UNO Q production launcher
├── unoq_bridge.py           # Asynchronous Arduino Router Bridge RPC client
├── navigation.py            # Haversine, bearing, and waypoint calculation
├── ghost_mode.py            # Pedestrian dead reckoning & stride estimation
├── journey.py               # Cryptographic SHA-256 event ledger
└── touch_calibration.py     # 5-point affine touchscreen calibration tool
```

---

## 📚 Documentation Links

- [Master Documentation Index](docs/INDEX.md)
- [Hardware Architecture & Wiring Guide](hardware/README.md)
- [Spatial Data & Gazetteer Store](data/README.md)
- [Offline Language Model Integration](models/README.md)
- [Tools, Benchmarks & Utilities Guide](tools/README.md)
- [GHOST Mode Architecture](docs/architecture/GHOST_MODE_IMPLEMENTATION_REPORT.md)
- [Zero-Install Phone Bridge](docs/architecture/PHONE_BRIDGE.md)

---

## 📄 License

This project is licensed under the **MIT License**.
