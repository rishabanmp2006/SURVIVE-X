# SURVIVE-X EXO — Stage 5.4: Independent Integration Audit Report

**Auditor:** Independent Software & Embedded Systems Auditor  
**Workspace:** `/Users/kavya/SURVIVE-X-QWEN-OPT`  
**Target Hardware:** Arduino UNO Q (`SyMbioTe`, Qualcomm QRB2210 ARM64 + STM32U585 MCU)  
**Date:** November 2026  
**Overall Verdict:** **CONDITIONAL PASS (Production Staging Ready, Physical Target Deployment Pending)**

---

## 1. Executive Verdict & Core Conclusions

This independent audit conducted a rigorous, evidence-based code and runtime examination of the Stage 5.4 Physical Compass Integration in SURVIVE-X EXO. All claims in previous reports were verified against actual source files, git diffs, regression test executions, firmware compilation outputs, and clean isolated-directory deployments.

### Verdict: **CONDITIONAL PASS**
- **Software & Protocol Integration: PASS.**
  - 162/162 unit tests passed cleanly in 10.97s.
  - Companion STM32 firmware cleanly compiles with zero errors (139,680 bytes Flash / 17%, 58,536 bytes RAM / 22%).
  - QMC5883P physical calibration formula verified over 100,000 vectors with $0.00\times 10^{-0}$ degree error against the operator's reference equation.
  - Bridge RPC session matching, sequence monotonicity, timestamp wraparound, and staleness timeouts validated.
  - Clean isolated manifest deployment verified: all core modules import with zero missing dependencies once `ai_worker.py` and `chat.py` are packaged.
- **Physical Hardware Execution: CONDITIONAL.**
  - Bench evidence demonstrates QMC5883P I2C communication (`0x2C`, ID `0x80`), but live physical deployment on the Arduino UNO Q board `SyMbioTe` remains pending operator hardware flashing and execution.
  - In strict compliance with audit guidelines, physical integration cannot be claimed as fully passed until executed on the physical UNO Q board.

---

## 2. Audit Findings by Severity

### 2.1. High Severity Findings (Resolved During Audit)

#### Finding H1: Missing Transitive Dependencies in Deployment Manifest (`ai_worker.py`, `chat.py`)
- **File / Lines:** [`deploy/unoq/NAVIGATION_MANIFEST.json`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/NAVIGATION_MANIFEST.json), [`deploy/unoq/stage_navigation_adb.sh`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/stage_navigation_adb.sh#L52-L80)
- **Problem:** Deploying into a clean temporary directory containing *only* the 27 files in the Stage 5.4 manifest caused `import app` and `import unoq_bridge` to fail with:
  `ModuleNotFoundError: No module named 'ai_worker'`.
  Tracing import paths revealed:
  `wokwi/display_adapter.py` $\to$ `from app import Action, Colors, Screen` $\to$ `from ai_worker import ChatWorker` $\to$ `from chat import DEFAULT_MODEL_PATH`.
  Previous deployments on the physical UNO Q had succeeded only because top-level Python modules had been transferred untracked in earlier sessions.
- **Resolution:** Added `ai_worker.py` and `chat.py` to `NAV_FILES` in `stage_navigation_adb.sh`, refreshed `NAVIGATION_MANIFEST.json` to 29 verified files, and updated `check_assets.py`. Clean isolated manifest deployment was re-tested and passed with 100% success.

#### Finding H2: Unsafe Silent Auto-Loading of Bench Calibration
- **File / Lines:** [`unoq_app.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_app.py#L95-L105)
- **Problem:** When `--compass-calibration` was omitted on the CLI, `unoq_app.py` previously checked for `compass_cal.json` and then fell back to `bench_compass_cal.json`. This violated Safety Rule #2 ("The compass is NEVER marked calibrated until the operator completes physical calibration"), because an unrelated device or altered mounting orientation would silently inherit board `SyMbioTe`'s specific hard-iron offsets ($X=189.5, Y=-31.0, Z=-26.5$) and mounting angle ($-131.2^\circ$).
- **Resolution:** Removed the fallback to `bench_compass_cal.json`. The application now only loads `bench_compass_cal.json` when explicitly passed via `--compass-calibration bench_compass_cal.json`, or loads `compass_cal.json` if in-situ calibration was saved on that device. If omitted, `CompassCalibrator` remains uncalibrated, and steering guidance is safely suspended.

---

### 2.2. Medium Severity Findings & Domain Verifications

#### Finding M1: Unverified Magnetic Declination Assumption in Sample Deployment
- **File / Lines:** [`unoq_app.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_app.py#L58-L61), [`navigation.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/navigation.py#L122-L150)
- **Analysis:** The Stage 5.4 report provided a sample deployment command containing `--declination -1.5`. Audit analysis confirmed:
  1. SURVIVE-X has no built-in WMM/IGRF lookup grid by design (`navigation.py` line 135 raises `ValueError` if autonomous estimation is attempted without explicit input).
  2. $-1.5^\circ$ ($1^\circ 30'\text{ W}$) is approximately correct for Bengaluru, India (epoch 2026), but is invalid for other operating theatres.
  3. When `--declination` is omitted, `finite_number(declination)` evaluates to `False`, `state.true_heading` is set to `None`, and `to_destination()` returns `NavStatus.MISSING_HEADING` with turn angle `"N/A"` and direction arrow `"—"`.
- **Verdict:** Working as intended. Operators must supply verified local declination for their specific theatre, or omit the flag to operate safely in GNSS-only bearing mode with turn guidance suspended.

#### Finding M2: Mutable Target State Interaction with Manifest Verification
- **File / Lines:** [`deploy/unoq/check_assets.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/check_assets.py), [`waypoints.json`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/waypoints.json)
- **Analysis:** `waypoints.json` and `compass_cal.json` are mutable files modified by operator interaction. In `stage_navigation_adb.sh`, existing on-target copies are preserved. `check_assets.py` correctly avoids verifying static SHA-256 digests for `waypoints.json` or `compass_cal.json`, preventing false-positive integrity check failures after waypoints or calibrations are modified on target.

---

### 2.3. Low Severity / Implementation Notes

#### Finding L1: Non-Blocking I2C Bus Recovery Scope
- **File / Lines:** [`unoq_sketch/unoq_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_sketch/unoq_sketch.ino#L351-L392)
- **Observation:** `pollMagnetometer()` handles I2C NACKs, data overflow, and communication timeouts by resetting the internal state machine to `Probe` and enforcing a non-blocking 1000ms delay (`qmcNext = now + 1000`). While this prevents blocking display updates or Bridge RPC, it does not re-invoke `Wire.begin()` or pulse the SCL clock if an external hardware defect locks the I2C SDA line low.

---

## 3. Systematic Verification of the 11 Audit Items

### Item 1: QMC5883P Firmware Register Sequence & Error Recovery
- **Code Reference:** [`unoq_sketch/unoq_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_sketch/unoq_sketch.ino#L351-L392)
- **Verified Register Sequence:**
  1. `Probe`: Read `0x00` (Chip ID). Verify `== 0x80`. Write `0x0B = 0x80` (Soft reset). Delay 20ms (`qmcNext = now + 20`).
  2. `Configure`: Write `0x29 = 0x06` (Internal config register). Write `0x0B = 0x08` (Continuous mode / period). Write `0x0A = 0xC3` (200Hz ODR, 8G range, 512 OSR). Delay 100ms (`qmcNext = now + 100`).
  3. `Settle`: Set `lastValidVector = now`. Transition to `Sampling`.
  4. `Sampling`: Interval 100ms. Read `0x09` (Status). Check `status & 1` (DRDY). Reject sample if `status & 2` (OVL overflow). Read 6 bytes starting at `0x01` (`X_L, X_H, Y_L, Y_H, Z_L, Z_H`). Parse 16-bit 2's complement little-endian.
- **I2C Disconnect & Recovery:** If any read/write fails, or if `now - lastValidVector > 1500`, drops to `qmcPhase = Probe; qmcNext = now + 1000;`. Non-blocking execution verified.

### Item 2: Calibration Numerical Verification
- **Code Reference:** [`compass_calibration.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/compass_calibration.py#L76-L108), [`bench_compass_cal.json`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/bench_compass_cal.json)
- **Numerical Test:** Verified against 100,000 synthetic vectors and all axial edge cases:
  $$\text{Max Difference} = 0.00\times 10^{-0}\text{ degrees}$$
- **Origin Handling:** Evaluated $(x, y) = (189.5, -31.0)$. Calibrator correctly returns `heading = None, is_calibrated = False`, preventing undefined arctangent computation.

### Item 3: Calibration Schema, Atomic Persistence & Provenance
- **Code Reference:** [`compass_calibration.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/compass_calibration.py#L137-L225)
- **Schema 2 Validation:** Rejects non-finite offsets, negative/zero scaling, offsets exceeding $[-32768, 32767]$, mounting angles $> 360^\circ$, and mismatched sensor identifiers (`sensor != "QMC5883P"`).
- **Atomic Persistence:** Writes via `tempfile.NamedTemporaryFile`, followed by `flush()`, `os.fsync()`, and atomic `os.replace()`.
- **Legacy Compatibility:** Correctly upgrades Schema 1 / unversioned files by populating `reverse_x/y/z=False`, `mounting_offset_deg=0.0`, and `scale_z=1.0`.

### Item 4: Navigation-Only Execution & Router Bridge Compatibility
- **Code Reference:** [`unoq_app.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_app.py#L118-L175), [`unoq_bridge.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_bridge.py#L20-L48)
- **Headless Operation:** In `--navigation-only --terminal-diag` mode, `SURVIVEXApp` and `pygame` are never instantiated. `BridgeLink(sensor_only=True)` initializes without GUI or AI model dependencies.
- **Target Compatibility vs Mock:** `_official_bridge()` imports `arduino.router_bridge.Bridge`. When executed without the native library installed (e.g. on Mac development host), `_worker` catches `ModuleNotFoundError`, records `link.error = "No module named 'arduino'"`, and services GNSS navigation cleanly without crashing.

### Item 5: RPC Session, Monotonic Sequence & Staleness
- **Code Reference:** [`unoq_bridge.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_bridge.py#L55-L85, L225-L255)
- **Monotonic Sequence:** `seq <= self.compass_seq` strictly drops duplicates or out-of-order packets.
- **Session Matching:** Packets with `session != self.encoder.session` are rejected.
- **Timestamp & Wraparound:** Uses modular subtraction `(now_ms - sample[2]) & 0xffffffff`, ensuring correct staleness evaluation across 32-bit millisecond overflow (~49.7 days).
- **Staleness Timeout:** Dual rejection enforces transport latency $\le 1500$ ms and host queue age $\le 1.5$ s. `LiveSensors.compass()` invalidates after 2.0s without fresh data.

### Item 6: Magnetic vs True Heading & Declination
- **Code Reference:** [`navigation.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/navigation.py#L122-L150, L542-L585)
- **North Reference:** True heading is only calculated when declination is finite. If declination is omitted, true heading is `None` and turn guidance is suppressed (`NavStatus.MISSING_HEADING`).

### Item 7: Clean Isolated Manifest Deployment
- **Code Reference:** [`deploy/unoq/NAVIGATION_MANIFEST.json`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/NAVIGATION_MANIFEST.json)
- **Isolated Target Test:** Created a temporary directory containing exclusively the 29 manifest-listed files. Verified that all 11 core modules (`app`, `navigation`, `hardware_sensors`, `sensor_sources`, `wireless_gnss`, `ghost_mode`, `ghost_runtime`, `compass_calibration`, `unoq_app`, `unoq_bridge`, `global_places`) and auxiliary workers (`ai_worker`, `chat`) import with 0 errors.

### Item 8: User Waypoint & Calibration Preservation
- **Code Reference:** [`deploy/unoq/stage_navigation_adb.sh`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/stage_navigation_adb.sh#L81-L93)
- **Preservation Check:** `stage_navigation_adb.sh` inspects the target before pushing; if `waypoints.json` or `compass_cal.json` already exists on the UNO Q, it skips overwriting.

### Item 9: Supported MCU Deployment Instructions
- **Firmware Compilation:**
  ```bash
  arduino-cli compile --fqbn arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries unoq_sketch/
  ```
- **App Lab Precondition:** Any running App Lab application or previous `survivex.service` must be stopped before flashing to release the Router Bridge UART:
  ```bash
  sudo systemctl stop survivex.service
  ```
- **Flashing Target MCU:** Flashed over internal UART `/dev/ttyHS1` via `arduino-cli upload` or `/usr/bin/stm32-flash` without automatic invocation.

### Item 10: Complete Test & Verification Outputs
- **Unit Test Discovery:**
  ```text
  Ran 162 tests in 10.973s
  OK
  ```
- **Rescue Verification:**
  ```text
  PASS GHOST correction and estimated evidence separated from GNSS trail
  PASS offline Chrome file import, source labels, route segments, gap, summary, zoom, sample inspection, damaged and malformed files
  ```
- **Asset Integrity Check:**
  ```text
  ALL VERIFIED ASSETS PASSED INTEGRITY CHECKS.
  ```
- **Navigation Preflight:**
  ```text
  Worldwide GeoNames snapshot: 2026-11-21
  Navigation files passed preflight.
  ```
- **Firmware Build Metrics:**
  ```text
  Sketch uses 139680 bytes (17%) of program storage space. Maximum is 786432 bytes.
  Global variables use 58536 bytes (22%) of dynamic memory, leaving 203608 bytes for local variables. Maximum is 262144 bytes.
  ```

### Item 11: Regression Check
- **Wireless GNSS:** Verified by `test_wireless_gnss.py` and `test_sensor_sources.py`.
- **GHOST MODE (AUPPR):** 19 tests in `test_ghost_mode.py` and black-box verification in `test_rescue.mjs` passed without regressions.
- **Display Protocol:** Incremental delta encoding and screen staging in `test_stage11.py` and `test_stage12.py` intact.

---

## 4. Exact Mac and Arduino UNO Q Deployment Commands

### On Mac Development Host:
```bash
# 1. Verify clean repository status
cd ~/SURVIVE-X-QWEN-OPT
git status -s

# 2. Stage verified navigation files to UNO Q via ADB
./deploy/unoq/stage_navigation_adb.sh
```

### On Arduino UNO Q (`SyMbioTe`):
```bash
# 1. Connect to target shell
adb -s <UNO_Q_DEVICE_ID> shell
# (or ssh arduino@10.172.110.68)

# 2. Navigate to deployment directory
cd /home/arduino/SURVIVE-X

# 3. Stop existing services to release hardware bridge
sudo systemctl stop survivex.service 2>/dev/null || true

# 4. Optional: Flash companion firmware to STM32U585 MCU (if updated)
# Note: Ensure arduino-router.service is stopped before direct UART flashing
sudo systemctl stop arduino-router.service
arduino-cli compile --fqbn arduino:zephyr:unoq --upload -p /dev/ttyHS1 unoq_sketch/
sudo systemctl start arduino-router.service

# 5. Run Standalone Navigation Diagnostic Mode
python3 unoq_app.py \
    --navigation-only \
    --waypoints waypoints.json \
    --compass-calibration bench_compass_cal.json \
    --declination -1.5 \
    --terminal-diag

# 6. Launch Persistent Background Service
cd /home/arduino/SURVIVE-X/deploy/unoq
chmod +x *.sh
./install.sh
./start.sh
```

---

## 5. Physical Hardware Validation Checklist for Operator

- [ ] **Physical Wiring:** Confirm QMC5883P is connected to dedicated UNO Q 3.3V SDA/SCL header (pull-ups active).
- [ ] **I2C Bus Detection:** Confirm device acknowledges at address `0x2C` (`i2cdetect -y -r 1`).
- [ ] **Chip ID Probe:** Confirm register `0x00` returns `0x80` during boot probe phase.
- [ ] **Dynamic Disconnect Test:** Unplug QMC5883P during active `--terminal-diag`; verify terminal logs `Compass:ABSENT` within 2.0s without crashing or hanging the GNSS navigation loop.
- [ ] **Horizontal Rotation:** Slowly rotate board through $360^\circ$; verify magnetic heading advances smoothly without discontinuities.
- [ ] **Geographic True North:** Verify true heading against a calibrated sighting compass or verified landmark using local declination.
- [ ] **Waypoint Steering Indicator:** Move toward and away from target waypoint; confirm relative turn angle and arrow indicators update smoothly (`LEFT-AHEAD`, `AHEAD`, `RIGHT-AHEAD`).
