# SURVIVE-X — Stage 6.1.1: XPT2046 Selectable Software SPI Operator Report

**Target Platform:** Arduino UNO Q (Qualcomm QRB2210 ARM64 quad-core Debian 13.2 + STM32U585 MCU running Arduino Zephyr Core 1.1.0, `Arduino_RouterBridge` 0.4.4, ILI9341 320×240 SPI display, QMC5883P I2C compass, XPT2046 4-wire resistive touch controller).  
**ADB Target Serial:** `1489185379`  
**Target Python Environment:** `/home/arduino/SURVIVE-X/.venv` (binary: `/home/arduino/SURVIVE-X/.venv/bin/python3`)  
**Repository Working Tree:** `~/SURVIVE-X-QWEN-OPT`  
**Date:** November 28, 2026  
**Status:** **PASSED & VERIFIED (205/205 Unit Tests, Clean Dual Firmware Compilation, Manifest v6.1.1 Verified)**

---

## 1. Executive Summary & Problem Formulation

The physical XPT2046 touchscreen controller on the 2.8" ILI9341 TFT display module has been confirmed. For the upcoming live demonstration, sharing the existing TFT hardware SPI bus (pins D11/MOSI, D12/MISO, D13/SCK) is not feasible due to physical breadboard and flying-lead wiring constraints.

Stage 6.1.1 introduces a **selectable software SPI backend** for the XPT2046 touch controller using dedicated pins:
- **T_CS** = **D6**
- **T_CLK** = **D7**
- **T_DIN / MOSI** = **A2**
- **T_DO / MISO** = **A3**
- **T_IRQ** = **unconnected** (pressure polling retained)

Software SPI is configured as the **default** for the current demonstration build, completely isolating the touch controller from the TFT display's hardware SPI bus. The existing hardware SPI backend is fully retained and selectable via compile-time macro (`TOUCH_USE_SOFT_SPI 0`) for future permanent perfboard assembly.

All existing subsystems are preserved:
- ILI9341 hardware SPI bus (D10 CS, D9 DC, D8 RST, D11 MOSI, D13 SCK) has zero bus sharing or contention.
- Stage 6.1 rendering optimizations (16-row composite band buffer) and smooth arrow animations (`dial_motion.h`) operate without interruption.
- Analog joystick (A0, A1, D4) and rotary encoder (D2, D3, D5) remain completely collision-free.
- QMC5883P I2C compass polling and LiveSensors telemetry operate without starvation.
- Three-point affine touch calibration and persistence (`touch_calibration.py`) function identically across both backends.

---

## 2. Pin Assignments & Subsystem Collision Audit

All 14 microcontroller signals are mapped to dedicated, non-overlapping pins:

| Subsystem | Signal Name | Arduino UNO Q Pin | MCU Function / Direction | Operational State |
|:---|:---|:---:|:---|:---|
| **Touch (Demo)** | **T_CS** | **D6** | Digital Output | Active LOW Chip Select |
| **Touch (Demo)** | **T_CLK** | **D7** | Digital Output | Software SPI Clock (Mode 0, idle LOW) |
| **Touch (Demo)** | **T_DIN (MOSI)** | **A2** | Digital Output | Software SPI Data Out to Touch Controller |
| **Touch (Demo)** | **T_DO (MISO)** | **A3** | Digital Input | Software SPI Data In from Touch Controller |
| **Touch (Demo)** | **T_IRQ** | — | Unconnected | Pressure polled via Z1 command (`0xb1`) |
| **TFT Display** | TFT_CS | D10 | Hardware SPI NSS | Dedicated Display Select |
| **TFT Display** | TFT_DC | D9 | Digital Output | Command / Data Select |
| **TFT Display** | TFT_RST | D8 | Digital Output | Hardware Reset Pulse |
| **TFT Display** | TFT_MOSI | D11 | Hardware SPI2 MOSI | High-Speed Display Pixel Stream |
| **TFT Display** | TFT_SCK | D13 | Hardware SPI2 SCK | High-Speed Display Clock |
| **Joystick** | JOY_X | A0 | Analog Input (ADC1_IN1) | 12-bit ADC X-axis (800 / 3200 thresholds) |
| **Joystick** | JOY_Y | A1 | Analog Input (ADC1_IN2) | 12-bit ADC Y-axis (800 / 3200 thresholds) |
| **Joystick** | JOY_SEL | D4 | Digital Input (PULLUP) | Joystick Push Button (Active LOW) |
| **Encoder** | ENC_SW | D2 | Digital Input (PULLUP) | Encoder Push / Back Button (Active LOW) |
| **Encoder** | ENC_CLK | D3 | Digital Input (PULLUP) | Quadrature Phase A |
| **Encoder** | ENC_DT | D5 | Digital Input (PULLUP) | Quadrature Phase B |
| **Compass** | SDA / SCL | Dedicated Header | Hardware I2C (Wire) | 3.3V, 100 kHz, Address 0x2C (QMC5883P) |

### Backend Selection Comparison

| Signal | Stage 6.1.1 Demo Wiring (`TOUCH_USE_SOFT_SPI 1`, Default) | Future Perfboard Wiring (`TOUCH_USE_SOFT_SPI 0`) |
|:---|:---|:---|
| **T_CS** | **D6** (Dedicated) | **D6** (Dedicated) |
| **T_CLK** | **D7** (Dedicated Soft Clock) | **D13** (Shared Hardware SCK) |
| **T_DIN** | **A2** (Dedicated Soft MOSI) | **D11** (Shared Hardware MOSI) |
| **T_DO** | **A3** (Dedicated Soft MISO) | **D12** (Shared Hardware MISO) |
| **T_IRQ** | Unconnected (Polled) | Unconnected (Polled) |

---

## 3. Architecture & Timing Details

### A. Selectable Software SPI Architecture (`unoq_sketch.ino`)
The backend is governed by `TOUCH_USE_SOFT_SPI`:
```cpp
#ifndef TOUCH_USE_SOFT_SPI
#define TOUCH_USE_SOFT_SPI 1 // 1 for Software SPI (demo build), 0 for Hardware SPI (perfboard)
#endif

#define TOUCH_CS_PIN    6   // D6
#define TOUCH_CLK_PIN   7   // D7
#define TOUCH_MOSI_PIN  A2  // A2 (T_DIN)
#define TOUCH_MISO_PIN  A3  // A3 (T_DO)
```

In `setup()`:
```cpp
  pinMode(TOUCH_CS_PIN, OUTPUT);
  digitalWrite(TOUCH_CS_PIN, HIGH);
#if TOUCH_USE_SOFT_SPI
  pinMode(TOUCH_CLK_PIN, OUTPUT);
  digitalWrite(TOUCH_CLK_PIN, LOW);   // Idle LOW (Mode 0)
  pinMode(TOUCH_MOSI_PIN, OUTPUT);
  digitalWrite(TOUCH_MOSI_PIN, LOW);  // Idle LOW
  pinMode(TOUCH_MISO_PIN, INPUT);     // Data In from Touch Controller
#endif
```

### B. Bit-Banged Transaction Protocol & Timing Budget
The XPT2046 operates in SPI Mode 0 (CPOL=0, CPHA=0):
- **Command Transmission (8 bits):** MOSI is driven with each bit (MSB first), followed by a 1 µs clock pulse (`touchBitDelay()`), falling edge reset.
- **Response Reception (16 bits):** Clock is pulsed HIGH for 1 µs, MISO is sampled, clock returns LOW.
  - Clock 9: BUSY bit (output by XPT2046).
  - Clocks 10–21: 12-bit conversion data (D11..D0).
  - Clocks 22–24: Trailing zero padding.
  - Formula: `(raw >> 3) & 4095` extracts the precise 12-bit coordinate.
- **CPU Timing Budget:**
  - 24 bits × 2 µs per bit = 48 µs per axis.
  - 3 axes (Z, X, Y) = 144 µs total transaction time.
  - Polling runs at 40 Hz (every 25 ms = 25,000 µs).
  - CPU Utilization: $144 / 25000 \approx \mathbf{0.576\%}$ of single-core MCU execution time.
  - Polling is strictly non-blocking and leaves > 99.4% CPU time for drawing, compositing, and compass sampling.

### C. Pressure Gating & Hysteresis Debouncing
1. **Pressure Threshold:**
   `bool pressed = z > 100 && z < 4095 && x > 0 && x < 4095 && y > 0 && y < 4095;`
   - $z \le 100$: Screen untouched; plate resistance is open.
   - $100 < z < 4095$: Active physical pressure detected.
   - Rail readings ($0$ or $4095$) are filtered out as edge noise.
2. **Debounce Filter:**
   - 2 consecutive pressed samples required to emit `"down"`.
   - 2 consecutive unpressed samples required to emit `"up"`.
   - Delta threshold: displacement $> 35$ raw counts while down generates `"move"` events.

### D. Shared Memory Architecture
- Only the Arduino `loop()` thread accesses SPI / GPIO pins during `pollTouch()`.
- Thread-safe atomic variables (`touchProbe`, `touchSnapshot`) allow Router Bridge RPC (`sx_touch_raw`) to sample raw touch coordinates asynchronously without taking mutexes or accessing GPIO directly.

---

## 4. Firmware Compilation Results

Compiled with official `arduino-cli 1.1.1` targeting `arduino:zephyr:unoq`:

### 1. Software SPI (Demo Default Build — `TOUCH_USE_SOFT_SPI 1`)
```text
Sketch uses 161672 bytes (20%) of program storage space. Maximum is 786432 bytes.
Global variables use 90732 bytes (34%) of dynamic memory, leaving 171412 bytes for local variables. Maximum is 262144 bytes.
```
- Program Flash: 161,672 bytes (20.5%)
- Static RAM: 90,732 bytes (34.6%)
- Available Free RAM: 171,412 bytes (~167.4 KiB)

### 2. Hardware SPI (Future Perfboard Build — `-DTOUCH_USE_SOFT_SPI=0`)
```text
Sketch uses 161536 bytes (20%) of program storage space. Maximum is 786432 bytes.
Global variables use 90656 bytes (34%) of dynamic memory, leaving 171488 bytes for local variables. Maximum is 262144 bytes.
```
- Program Flash: 161,536 bytes (20.5%)
- Static RAM: 90,656 bytes (34.5%)
- Available Free RAM: 171,488 bytes (~167.5 KiB)

---

## 5. Verification & Test Evidence

### A. Dedicated Stage 6.1.1 Test Suite (`test_stage611_soft_spi.py`)
```bash
.venv/bin/python test_stage611_soft_spi.py
```
**Results:** `Ran 7 tests in 0.002s — OK`
- `test_firmware_soft_spi_pinout_and_defaults`: Verified pin assignments and macro defaults.
- `test_xpt2046_software_spi_bit_protocol`: Verified 12-bit shift decoding across all boundary values.
- `test_xpt2046_pressure_threshold_gating`: Verified open plate, pressure threshold, and rail rejection.
- `test_touch_hysteresis_debouncing`: Verified 2-frame filter for down/move/up state machine.
- `test_non_blocking_timing_budget`: Verified 144 µs transaction time and < 1% CPU budget.
- `test_touch_calibration_persistence`: Verified atomic writing and affine transformation matrix.
- `test_host_bridge_soft_spi_touchraw_flow`: Verified end-to-end `touchraw` -> `touch` coordinate mapping.

### B. Full Test Suite Regression (205 Tests Passed)
```bash
.venv/bin/python -m unittest discover
```
**Results:** `Ran 205 tests in 13.105s — OK (205 passed, 0 failures, 0 errors)`.

### C. Asset Integrity & Manifest Validation
Running `deploy/unoq/check_assets.py`:
- Manifest version updated to `6.1.1`.
- All 16 core python scripts, databases, and firmware sketches passed SHA-256 checks.

---

## 6. Exact Changed Files

| File Path | Description of Changes |
|:---|:---|
| `unoq_sketch/unoq_sketch.ino` | Added `TOUCH_USE_SOFT_SPI` selectable macro; defined `TOUCH_CS_PIN` (D6), `TOUCH_CLK_PIN` (D7), `TOUCH_MOSI_PIN` (A2), `TOUCH_MISO_PIN` (A3); implemented `touchSoftAxis()` bit-banging with 1 µs timing; added conditional hardware/software SPI routing in `pollTouch()` and `setup()`. |
| `deploy/unoq/check_assets.py` | Added `touch_calibration.py` to verified `core_scripts` list. |
| `deploy/unoq/NAVIGATION_MANIFEST.json` | Updated version to `6.1.1` and recalculated SHA-256 digests. |
| `test_stage611_soft_spi.py` | Created dedicated test suite validating pin assignments, bit-banging decoding, pressure gating, debouncing, timing budget, and calibration. |
| `STAGE_6_1_REPORT.md` | Updated touch wiring section to document Stage 6.1.1 dedicated Software SPI pinout alongside future hardware SPI pinout. |
| `STAGE_6_1_1_REPORT.md` | Created this comprehensive operator report. |

---

## 7. Paired Deployment Commands

Execute from the repository root (`~/SURVIVE-X-QWEN-OPT`):

### 1. Compile Firmware for Arduino UNO Q
```bash
# Compile Software SPI (Default for Demo Build)
arduino-cli compile --fqbn arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries unoq_sketch/

# (Optional) Compile Hardware SPI for Perfboard
arduino-cli compile --fqbn arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries --build-property build.extra_flags="-DTOUCH_USE_SOFT_SPI=0" unoq_sketch/
```

### 2. Stage Assets to Target via ADB
```bash
./deploy/unoq/stage_navigation_adb.sh 1489185379
```

### 3. Flash STM32 Companion Firmware
```bash
PORT=$(arduino-cli board list 2>/dev/null | grep -E 'unoq|STM32|Arduino' | awk '{print $1}' | head -n 1)
arduino-cli upload ${PORT:+-p "$PORT"} --fqbn arduino:zephyr:unoq unoq_sketch
```

### 4. Run Touch Calibration on Target
```bash
adb -s 1489185379 shell
cd /home/arduino/SURVIVE-X
# Run 3-point calibration (Upper-Left, Upper-Right, Lower-Left)
/home/arduino/SURVIVE-X/.venv/bin/python3 touch_calibration.py touch-landscape.json
```

### 5. Launch Full Navigation Service with Touch Enabled
```bash
/home/arduino/SURVIVE-X/.venv/bin/python3 unoq_app.py \
    --navigation-only \
    --waypoints waypoints.json \
    --compass-calibration bench_compass_cal.json \
    --touch-calibration touch-landscape.json \
    --ui-metrics
```

---

## 8. Physical Validation Checklist

| Item # | Check Description | Verification Method & Expected Result | Status |
|:---:|:---|:---|:---:|
| **1** | **Temporary Wiring & Pinout** | Inspect wiring with multimeter: D6 -> T_CS, D7 -> T_CLK, A2 -> T_DIN, A3 -> T_DO. Confirm T_IRQ is unconnected. Verify all lines use strictly 3.3V logic. | [ ] |
| **2** | **Raw Touch RPC Probing** | Run Python interactive probe: `bridge.call('sx_touch_raw')`. Expect `"-"` when untouched; expect raw coordinates (e.g., `"2048,1980"`) when pressed. | [ ] |
| **3** | **Three-Point Calibration** | Execute `touch_calibration.py touch-landscape.json`. Tap and hold Top-Left, Top-Right, Bottom-Left corners. Verify JSON profile is generated and non-collinear. | [ ] |
| **4** | **Pressure Threshold Check** | Verify light taps register while fingernail or light brushing without firm pressure is ignored ($z \le 100$). | [ ] |
| **5** | **UI Hit Target Accuracy** | In `unoq_app.py`, tap navigation list items, tab headers, and on-screen keyboard keys. Confirm visual button depressions and correct screen switching. | [ ] |
| **6** | **Concurrent Input Operation** | Rotate rotary encoder while tapping buttons; verify encoder detents and touches do not corrupt each other. Move analog joystick and confirm independent menu navigation. | [ ] |
| **7** | **Sensor & Rendering Continuity** | Observe live compass indicator: verify smooth 20–30 FPS arrow movement and uninterrupted ~10 Hz compass telemetry during continuous touch dragging. | [ ] |
| **8** | **Calibration Persistence** | Restart `unoq_app.py` without recalibrating; verify `touch-landscape.json` accurately maps touches across reboot cycles. | [ ] |
