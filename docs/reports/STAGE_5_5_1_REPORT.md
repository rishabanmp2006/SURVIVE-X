# SURVIVE-X Stage 5.5.1 — Graphical RPC Mutex Repair Report

**Target Platform:** Arduino UNO Q (Qualcomm QRB2210 ARM64 Quad-Core 2.016 GHz + STM32U585 MCU)  
**Operating Environment:** Debian 13.2 ARM64, Linux Kernel 6.16.7, Python 3.12 / 3.13.5, Arduino Zephyr Core 1.1.0, `Arduino_RouterBridge` 0.4.4  
**Hardware Target:** QMC5883P 3-Axis Magnetometer (I2C `0x2C`), ILI9341 2.8" SPI TFT (320x240 landscape), ADB Serial `1489185379`.

---

## 1. Executive Summary & Root Cause Analysis

### Physical Hardware Evidence Observed Prior to Repair
- **Compass Diagnostic Baseline:** Passed with 782 samples received in 60.09s (13.01 Hz steady-state, 0 I2C errors).
- **Sensor-Only Operation:** Simultaneous wireless GNSS and physical compass navigation functioned normally.
- **Physical TFT Display:** Backlight powered, but LCD panel remained unpainted white.
- **Graphical Bridge Starvation:** `unoq_app.py` repeatedly reported `"MCU rejected fragment: returned false"`. Direct `hello` transmission failed on fragment 0, and isolated fragment tests of lengths 8, 16, 32, 40, 60, 79, and 80 bytes all returned `False`.

### Confirmed Source Bug
In [`unoq_sketch/unoq_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_sketch/unoq_sketch.ino), `acceptPart()` contained a recursive mutex ownership bug:
```cpp
// --- DEFECTIVE CODE PRIOR TO STAGE 5.5.1 ---
while (millis() - t0 < 60) {
  if (k_mutex_lock(&recordMutex, K_MSEC(10)) == 0) {
    if (!recordReady) {
      break; // BROKE WHILE HOLDING LOCK (Lock Count = 1)
    }
    k_mutex_unlock(&recordMutex);
  }
  k_yield();
}

if (k_mutex_lock(&recordMutex, K_NO_WAIT) != 0) { // SECOND LOCK (Lock Count = 2)
  return false;
}
...
k_mutex_unlock(&recordMutex); // ONLY ONE UNLOCK (Lock Count = 1, LEAKED!)
return true;
```
Because Zephyr kernel mutexes (`k_mutex`) are recursive, the second lock succeeded on the Zephyr RPC worker thread, elevating the lock count to 2. However, upon exit, `k_mutex_unlock(&recordMutex)` was called only once. Consequently:
1. `recordMutex` was left permanently held by the Zephyr RPC thread.
2. In `loop()`, the main Arduino thread attempted `k_mutex_lock(&recordMutex, K_MSEC(20))` to process the record. This failed every loop iteration due to mutex starvation.
3. `recordReady` remained stuck at `true`, `processProtocolRecord()` was never called, and `hello` was never deserialized.
4. Because `hello` never completed, `guiActive` remained `false`, no ACK was transmitted to the host, and the screen stayed white.
5. All subsequent fragment arrivals timed out waiting for `!recordReady` and returned `false`, triggering `"MCU rejected fragment"`.

---

## 2. Technical Resolutions Implemented

### 2.1 Single Mutex Acquisition & Release Invariant
Rewrote `acceptPart()` in [`unoq_sketch/unoq_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_sketch/unoq_sketch.ino#L104-L185):
- Bounded wait loop acquires `recordMutex` when `!recordReady` and sets `acquired = true`.
- If `recordReady` is `true`, it immediately releases `recordMutex` and yields before retrying.
- The second redundant lock (`k_mutex_lock(&recordMutex, K_NO_WAIT)`) was completely eliminated.
- Every return path (`return true` on success, `return true` on duplicate retry, `return false` on mismatch/overflow/invalid chars/timeout) unlocks `recordMutex` exactly once.

### 2.2 Decoupled Main Loop & Receiver Backpressure Elimination
Previously, `loop()` executed `processProtocolRecord()` while holding `recordMutex`. Because TFT SPI drawing operations and `Bridge.notify()` RPCs take multiple milliseconds, the receiver was locked out during rendering.
- Added `char dispatchBuffer[MaxRecord + 1];`.
- In `loop()`, `recordMutex` is locked solely to copy the completed record into `dispatchBuffer` via `memcpy` (< 1 microsecond), clear `recordReady = false`, and reset counters.
- `k_mutex_unlock(&recordMutex)` is called immediately.
- `processProtocolRecord(dispatchBuffer)` runs entirely outside of `recordMutex`, allowing incoming fragments for subsequent records to be received concurrently into `recordBuffer` without contention or delay.

### 2.3 Content-Aware Fragment Deduplication
Added `lastPartLen` tracking alongside `recordLength`, `nextPart`, and `partCount`:
```cpp
if (index == int(nextPart) - 1 && unsigned(count) == partCount) {
  if (fragment.length() == lastPartLen && lastPartLen <= recordLength &&
      memcmp(&recordBuffer[recordLength - lastPartLen], fragment.c_str(), lastPartLen) == 0) {
    lastPartMillis = now;
    k_mutex_unlock(&recordMutex);
    return true; // Content-matched idempotent acknowledgment
  }
  // Mismatched content for the same index - reject retry and reset assembly
  recordLength = nextPart = partCount = lastPartLen = 0;
  k_mutex_unlock(&recordMutex);
  return false;
}
```
A retry is only acknowledged if its payload matches the accepted data byte-for-byte. A corrupted or conflicting fragment with the same index returns `false` and resets the receiver state machine.

### 2.4 TFT Hardware Pinout & Initialization Hardening
Verified the hardware SPI pin mapping on STM32U585 for Arduino UNO Q:
- **`TFT_CS`:** Pin 10 (`PB9`, `SPI2_NSS`)
- **`TFT_DC`:** Pin 9 (`PB8`, Data/Command control)
- **`TFT_RST`:** Pin 8 (`PB4`, Hardware Reset, Active LOW)
- **`SCK`:** Pin 13 (`PB13`, `SPI2_SCK`)
- **`MOSI`:** Pin 11 (`PB15`, `SPI2_MOSI`)
- **`MISO`:** Pin 12 (`PB14`, `SPI2_MISO`)
- **`SPI Interface`:** `&spi2` (Default Hardware SPI on UNO Q)

In `setup()` of [`unoq_sketch/unoq_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_sketch/unoq_sketch.ino#L615-L645):
- Explicit pin mode configuration with an active-low hardware reset pulse: `digitalWrite(TFT_RST, LOW); delay(20); digitalWrite(TFT_RST, HIGH); delay(120);`.
- `SPI.begin()` called explicitly to remux PB13/PB15 to alternate function before `tft.begin()`.
- Initial boot banner drawn to TFT on startup (`"SURVIVE-X / STM32 Companion Booted / Awaiting Host Link..."`) so the screen is visibly initialized before Linux bridge connection.

### 2.5 Standalone Isolated TFT Diagnostic Sketch
Created [`diag_tft_sketch/diag_tft_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/diag_tft_sketch/diag_tft_sketch.ino):
- Self-contained sketch independent of Router Bridge, Linux, or Python.
- Tests primary color cycle: Full screen RED (1s), GREEN (1s), BLUE (1s).
- Tests text rendering: Title header, pin assignment readout card, color swatches (Red, Green, Blue, Yellow, Cyan, Magenta, White), and a live heartbeat uptime counter in `loop()`.

---

## 3. Firmware Memory & Resource Metrics

Compiled with `arduino-cli compile --fqbn arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries`:

| Target Sketch | Program Flash (Limit: 786,432 B) | SRAM / Globals (Limit: 262,144 B) | Free Stack/Heap Room | Warnings / Errors |
| :--- | :--- | :--- | :--- | :--- |
| **`unoq_sketch.ino`** (Production) | **144,112 bytes (18.3%)** | **60,780 bytes (23.2%)** | **201,364 bytes (76.8% Free)** | **0 warnings, 0 errors** |
| **`diag_tft_sketch.ino`** (Diagnostic) | **96,076 bytes (12.2%)** | **39,804 bytes (15.2%)** | **222,340 bytes (84.8% Free)** | **0 warnings, 0 errors** |

---

## 4. Verification Evidence & Test Results

### 4.1 Stage 5.5.1 Mutex Repair Test Suite (`test_stage551_mutex_repair.py`)
Ran all 8 unit tests under `.venv/bin/python`:
- `test_single_lock_unlock_invariant_on_all_paths`: **PASSED** (verifies single lock and clean unlock across valid, retry, invalid index, non-printable character, and overflow paths).
- `test_content_aware_fragment_deduplication`: **PASSED** (identical retry returns `True`; modified payload with same index returns `False` and resets state).
- `test_receiver_backpressure_and_consecutive_records`: **PASSED** (concurrent fragment reception while main loop simulates 10ms rendering delay).
- `test_partial_record_recovery_on_timeout`: **PASSED** (>1000ms idle resets stale partial fragments).
- `test_partial_record_reset_on_zero_index`: **PASSED** (index=0 immediately aborts previous incomplete record).
- `test_graphical_bridge_link_end_to_end`: **PASSED** (verifies `BridgeLink` sending `hello`, `ping`, and full/delta frame records with ACK synchronization).
- `test_tft_hardware_pinout_invariants`: **PASSED** (validates pin definitions and SPI initialization sequence across both sketches).
- `test_sensor_only_gnss_and_compass_preservation`: **PASSED** (verifies GNSS NMEA ingestion and calibrated compass heading calculations).

### 4.2 Full Regression Test Suite
Executed the entire project regression suite:
- **Unit Test Discovery:** **179/179 passed in 18.000s with 0 failures.**
- **Stage 5.4.1 Reliability Suite:** **9/9 passed in 0.681s.**
- **Offline Browser & Rescue Suites:**
  - `node test_rescue.mjs`: **PASSED**
  - `node test_browser_compass.mjs`: **PASSED**
- **Asset Integrity Check:**
  - `python3 deploy/unoq/check_assets.py`: **ALL 32 VERIFIED ASSETS PASSED INTEGRITY CHECKS.**

---

## 5. Artifact & Deployment Manifest Updates

| File | Status | Description |
| :--- | :--- | :--- |
| [`unoq_sketch/unoq_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_sketch/unoq_sketch.ino) | Modified | Fixed double mutex acquisition, decoupled rendering via `dispatchBuffer`, added content-aware deduplication, hardened TFT reset and SPI init. |
| [`diag_tft_sketch/diag_tft_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/diag_tft_sketch/diag_tft_sketch.ino) | Added | Isolated TFT hardware test sketch (RGB color fills, pinout table, live heartbeat counter). |
| [`test_stage551_mutex_repair.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/test_stage551_mutex_repair.py) | Added | Comprehensive regression suite for mutex invariants, backpressure, deduplication, and graphical RPC flow. |
| [`deploy/unoq/stage_navigation_adb.sh`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/stage_navigation_adb.sh) | Modified | Added `diag_tft_sketch` directory staging and operator instructions. |
| [`deploy/unoq/NAVIGATION_MANIFEST.json`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/NAVIGATION_MANIFEST.json) | Modified | Updated version to 5.5.1 and recomputed SHA-256 digests for all 32 deployment assets. |

---

## 6. Physical Deployment & Hardware Verification Protocol

> [!NOTE]
> Firmware has NOT been automatically flashed to the MCU, and services have NOT been automatically started. Physical TFT display rendering is pending operator bench verification.

### Step 1: Stage Software & Sketches to Target via ADB
From the host workstation:
```bash
bash deploy/unoq/stage_navigation_adb.sh 1489185379
```

### Step 2: Open Target Shell
```bash
adb -s 1489185379 shell
```

### Step 3: (Optional) Verify Physical TFT Display Independently
To visually confirm wiring (red, green, blue color fills and readable text) without running any Python bridge:
```bash
cd /home/arduino/SURVIVE-X

# Autodetect port dynamically
PORT=$(arduino-cli board list 2>/dev/null | grep -E 'unoq|STM32|Arduino' | awk '{print $1}' | head -n 1)
PORT=${PORT:-/dev/ttyACM0}

# Compile and flash isolated diagnostic sketch
arduino-cli compile --fqbn arduino:zephyr:unoq diag_tft_sketch
arduino-cli upload -p "$PORT" --fqbn arduino:zephyr:unoq diag_tft_sketch
```
*Expected Physical Result:* Screen cycles RED (1s) -> GREEN (1s) -> BLUE (1s), then displays charcoal diagnostic screen with color swatches and live heartbeat counter.

### Step 4: Compile & Upload Repaired Production Companion Firmware
```bash
cd /home/arduino/SURVIVE-X

# Compile production firmware (without sudo)
arduino-cli compile --fqbn arduino:zephyr:unoq unoq_sketch

# Upload to detected port
arduino-cli upload -p "$PORT" --fqbn arduino:zephyr:unoq unoq_sketch
```
*Expected Physical Result:* Screen clears from white to charcoal background with text `"SURVIVE-X / STM32 Companion Booted / Awaiting Host Link..."`.

### Step 5: Run Graphical Navigation & Bridge Runtime
Launch `unoq_app.py` in navigation mode:
```bash
sg arduino-router -c "/home/arduino/venv/bin/python3 /home/arduino/SURVIVE-X/unoq_app.py \
  --navigation-only \
  --waypoints /home/arduino/SURVIVE-X/waypoints.json \
  --compass-calibration /home/arduino/SURVIVE-X/bench_compass_cal.json"
```
*Expected Physical Result:* Graphical bridge negotiates Profile 3 `hello`, clears the boot screen, and renders the live SURVIVE-X navigation UI with rotating heading arrow, waypoints, and GNSS metrics without fragment rejection errors.

---

## 7. Sign-Off Matrix

| Requirement | Implementation | Validation Method | Result |
| :--- | :--- | :--- | :--- |
| **1. Double Mutex Fix** | Single acquisition loop in `acceptPart()`, 1:1 unlock on all paths | `test_single_lock_unlock_invariant_on_all_paths` | **PASS** |
| **2. Mutex Audit** | All acquisitions and releases of `recordMutex` and `telemetryMutex` verified | Code review & RTOS static analysis | **PASS** |
| **3. Decoupled Rendering** | `dispatchBuffer` copy under mutex (<1µs); rendering runs outside mutex | `test_receiver_backpressure_and_consecutive_records` | **PASS** |
| **4. Content-Aware Deduplication** | Monotonic payload byte-for-byte verification via `lastPartLen` & `memcmp` | `test_content_aware_fragment_deduplication` | **PASS** |
| **5. Graphical Protocol Flow** | `hello`, `ping`, full/delta frames, timeout recovery verified | `test_graphical_bridge_link_end_to_end` | **PASS** |
| **6. Regression Testing** | 8 new unit tests covering mutex invariants, backpressure, recovery | `test_stage551_mutex_repair.py` (8/8) | **PASS** |
| **7. TFT SPI Configuration** | Verified CS=D10, DC=D9, RST=D8, SCK=D13, MOSI=D11 | Hardware mapping & DTS analysis | **PASS** |
| **8. Isolated TFT Diagnostic** | `diag_tft_sketch` created & compiled (RGB cycle + live heartbeat) | `arduino-cli compile` (96,076 B Flash, 39,804 B RAM) | **PASS** |
| **9. Sensor-Only Preservation** | Compass RPCs, calibration, staleness, and telemetry preserved | `test_stage541_reliability.py` (9/9) | **PASS** |
| **10. Full Regression Suite** | 179 total tests passing across entire repository | `unittest discover` (179/179 in 18.0s) | **PASS** |
| **11. Asset Manifest** | All 32 deployment assets hashed & verified | `check_assets.py` | **PASS** |

**Status:** STAGE 5.5.1 COMPLETE — READY FOR BENCH HARDWARE VERIFICATION.
