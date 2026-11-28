# SURVIVE-X EXO — Stage 5.4: Physical Compass Integration Report

**Target Board:** Arduino UNO Q (`SyMbioTe`, Qualcomm QRB2210 ARM64 + STM32U585 MCU)  
**Host Environment:** Debian 13.2 ARM64 Linux (Kernel 6.16.7)  
**Companion MCU:** STM32U585 running Arduino Zephyr Core 1.1.0  
**Sensor Subsystem:** QMC5883P 3-Axis Magnetometer (I2C `0x2C`, Chip ID `0x80`)  
**Deployment Path:** `/home/arduino/SURVIVE-X` (18.2 GiB partition)  
**Date:** November 2026  
**Status:** Verification Completed (162/162 Unit Tests Passed, Firmware Cleanly Compiled)

---

## 1. Executive Summary

Stage 5.4 integrates the physically verified QMC5883P 3-axis magnetometer into the SURVIVE-X EXO navigation pipeline on the Arduino UNO Q platform. 

Based on bench testing evidence provided by the operator (I2C address `0x2C`, Chip ID `0x80`, dedicated 3.3V SDA/SCL header), this stage delivers:
1. **Physical Calibration Profile:** Operator-importable bench profile `bench_compass_cal.json` incorporating exact hard-iron offsets, 3-axis soft-iron scale factors, axis reversal (`reverse_y = true`), and mounting angle offset (`-131.2°`).
2. **Mathematical Equivalence:** Verified 100% exact numerical match ($< 10^{-8}$ degree error) between the operator's physical equation and `CompassCalibrator.measure()`.
3. **Firmware State Machine:** Non-blocking I2C initialization (`0x0B->0x80` reset, `0x29->0x06` QMC config, `0x0B->0x08` mode, `0x0A->0xC3` continuous 200Hz/8G/512 OSR) with automatic 1000ms backoff on error without blocking the display or Router Bridge.
4. **Bridge RPC Hardening:** Enforced monotonic sequence validation, session matching, receive-age staleness rejection ($<1.5$s), bounded $O(1)$ memory buffers, and automatic compass heading invalidation on disconnect or resync.
5. **Terminal Diagnostics:** Standalone `--terminal-diag` loop reporting GNSS status, connection state, `Acc:N/A` when horizontal accuracy is unavailable, raw XYZ magnetometer counts, calibration provenance, magnetic heading, declination-compensated true heading, and relative steering guidance.
6. **Deployment Packaging:** Repaired `NAVIGATION_MANIFEST.json` and `stage_navigation_adb.sh` to stage all 27 deployment assets including `global_places.py` and `bench_compass_cal.json`, while preserving existing target calibration and waypoint files.

---

## 2. Changed & Created Files

| File | Type | Changes Made |
| :--- | :--- | :--- |
| [`bench_compass_cal.json`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/bench_compass_cal.json) | Created | Standalone Schema 2 calibration profile containing physically measured bench parameters. |
| [`compass_calibration.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/compass_calibration.py) | Modified | Added 3-axis scale factors, axis reversal, mounting angle offset, atomic tempfile persistence, and legacy Schema 1 upgrade support. |
| [`unoq_bridge.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_bridge.py) | Modified | Hardened `sx_event` RPC handler with monotonic sequence enforcement, active session matching, dual host/MCU staleness timeout, and clean invalidation. |
| [`sensor_sources.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/sensor_sources.py) | Modified | Added compass diagnostics summary (`present`, `calibrated`, `heading_deg`) to `diagnostics()`. |
| [`unoq_app.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_app.py) | Modified | Automatic calibration file resolution (`compass_cal.json` / `bench_compass_cal.json`), enhanced `--terminal-diag` output with `Acc:N/A`, raw XYZ, declination, and turn angles. |
| [`unoq_sketch/unoq_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_sketch/unoq_sketch.ino) | Modified | Updated pin header comments to reflect dedicated SDA/SCL header; verified non-blocking QMC5883P state machine. |
| [`deploy/unoq/check_assets.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/check_assets.py) | Modified | Expanded `core_scripts` list to verify integrity of all 11 core navigation modules. |
| [`deploy/unoq/stage_navigation_adb.sh`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/stage_navigation_adb.sh) | Modified | Included `global_places.py` and `bench_compass_cal.json`; preserved target user state (`compass_cal.json`, `waypoints.json`); added 11-module target import preflight check. |
| [`deploy/unoq/NAVIGATION_MANIFEST.json`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/NAVIGATION_MANIFEST.json) | Modified | Updated version to `5.4`, added `global_places.py` and `bench_compass_cal.json`, and refreshed SHA-256 hashes and file sizes for all 27 files. |
| [`test_compass_stage54.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/test_compass_stage54.py) | Created | 11 unit tests verifying formula accuracy, 3-axis vectors, wraparound, persistence, schema validation, bridge sequence checks, and staleness invalidation. |

---

## 3. Bugs Fixed & Hardening

1. **Physical Axis Reversal & Mounting Offset:**
   - *Issue:* Standard 2D arctangent assumes standard Cartesian alignment. The physical bench mount on the UNO Q chassis requires $Y$-axis inversion and a $-131.2^\circ$ azimuth mounting rotation.
   - *Fix:* Integrated `reverse_y = True` and `mounting_offset_deg = -131.2` into `CompassCalibrator.measure()`. Verified exact match with operator equation:
     $$\text{heading} = \left(\text{atan2}(-y_c, x_c) - 131.2^\circ\right) \pmod{360^\circ}$$
2. **Missing `global_places.py` in Deployment:**
   - *Issue:* In Stage 5.2 deployment, the target board reported import errors because `global_places.py` was omitted from `NAV_FILES` and `NAVIGATION_MANIFEST.json`.
   - *Fix:* Added `global_places.py` and `bench_compass_cal.json` to `NAVIGATION_MANIFEST.json`, `stage_navigation_adb.sh`, and `check_assets.py`. Preflight checks now verify all 11 core modules (`app`, `navigation`, `hardware_sensors`, `sensor_sources`, `wireless_gnss`, `ghost_mode`, `ghost_runtime`, `compass_calibration`, `unoq_app`, `unoq_bridge`, `global_places`).
3. **Target User State Preservation:**
   - *Issue:* Re-running `stage_navigation_adb.sh` risked overwriting live on-device user waypoints (`waypoints.json`) or in-situ field calibrations (`compass_cal.json`).
   - *Fix:* Added existence check in `stage_navigation_adb.sh`:
     ```bash
     if [[ "$rel" == "waypoints.json" || "$rel" == "compass_cal.json" ]]; then
         if adb -s "$SELECTED_DEVICE" shell "[ -f '$DST' ]" 2>/dev/null; then
             echo "  Preserving existing target $rel (not overwriting)..."
             continue
         fi
     fi
     ```
4. **Accuracy Formatting in Diagnostics:**
   - *Issue:* When GNSS fixes originate from NMEA GGA without auxiliary PUBX00 sentences, horizontal accuracy is unknown, causing misleading `±0.0m` formatting.
   - *Fix:* Updated `unoq_app.py` terminal diagnostics to display `Acc:N/A` whenever `gps.accuracy_m` is `None` or $\le 0.0$.
5. **Bridge Monotonic Sequence & Session Isolation:**
   - *Issue:* Out-of-order or duplicate RPC messages from older sessions could corrupt compass heading.
   - *Fix:* `BridgeLink._event()` strictly drops any packet where `seq <= self.compass_seq` or where `session != self.encoder.session`. Dual staleness checks enforce transport tick age $\le 1500$ ms and host queue latency $\le 1.5$ s.

---

## 4. Test & Verification Results

### 4.1. Unit Test Suite (Python)
- **Discovery Result:** `Ran 162 tests in 10.550s, OK`.
- **Baseline Tests:** 151 existing tests passed without regressions.
- **Stage 5.4 Tests:** 11 dedicated tests in [`test_compass_stage54.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/test_compass_stage54.py):
  1. `test_bench_profile_file_exists_and_loads`: Schema 2 loading, offsets, scales, mounting angle.
  2. `test_operator_physical_formula_exact_match`: Multi-point mathematical equivalence with operator equation.
  3. `test_calibrated_vector_3axis`: Hard/soft iron scaling across all 3 axes including Z.
  4. `test_heading_bounds_and_wraparound`: Strict $[0.0, 360.0)$ bounding across negative/positive rotations.
  5. `test_atomic_persistence_and_reload`: Atomic file replacement via `NamedTemporaryFile` and reload verification.
  6. `test_legacy_schema_1_backward_compatibility`: Automatic migration of unversioned/Schema 1 profiles.
  7. `test_schema_2_rejection_of_corrupt_data`: Rejection of non-finite, out-of-range, or corrupted JSON data.
  8. `test_bridge_event_validation_and_sequence`: Rejection of malformed CSV, integer overflow, and non-monotonic sequences.
  9. `test_bridge_session_validation`: Strict rejection of mismatched session IDs.
  10. `test_live_sensors_staleness_invalidation`: 2.0s timeout clearing compass heading.
  11. `test_turn_angle_calculation_with_declination`: True heading calculation via magnetic declination and relative turn guidance.

### 4.2. Rescue & Black-Box Evidence Verification
- **Command:** `node test_rescue.mjs`
- **Result:** `PASS GHOST correction and estimated evidence separated from GNSS trail` (Exit 0).

### 4.3. Asset Integrity Verification
- **Command:** `python3 deploy/unoq/check_assets.py`
- **Result:** `ALL VERIFIED ASSETS PASSED INTEGRITY CHECKS.` (All 11 core Python modules + SQLite databases verified).

### 4.4. Navigation Standalone Preflight Check
- **Command:** `python3 unoq_app.py --navigation-only --waypoints waypoints.json --check`
- **Result:** `Worldwide GeoNames snapshot: 2026-11-21` / `Navigation files passed preflight.` (Exit 0).

---

## 5. Companion Firmware Compilation

The companion MCU firmware was compiled locally using `arduino-cli` targeting the `arduino:zephyr:unoq` board package with custom libraries (`~/.arduino-custom/libraries`):

```bash
arduino-cli compile --fqbn arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries unoq_sketch/
```

### Build Metrics:
- **Sketch Program Storage:** 139,680 bytes (17% of 786,432 bytes max).
- **Dynamic Memory (RAM):** 58,536 bytes (22% of 262,144 bytes max).
- **Local Variables Headroom:** 203,608 bytes available.
- **Compiler Status:** Clean exit code 0, zero warnings/errors.

---

## 6. Calibration Profile Location & Schema

### Profile Path: [`bench_compass_cal.json`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/bench_compass_cal.json)
```json
{
  "schema": 2,
  "sensor": "QMC5883P",
  "provenance": "physically measured preliminary bench calibration",
  "is_calibrated": true,
  "offset_x": 189.5,
  "offset_y": -31.0,
  "offset_z": -26.5,
  "scale_x": 0.9451,
  "scale_y": 0.9150,
  "scale_z": 1.1778,
  "reverse_x": false,
  "reverse_y": true,
  "reverse_z": false,
  "mounting_offset_deg": -131.2
}
```

### Mathematical Formula:
Given raw sensor readings $(x, y, z)$:
$$x_c = (x - 189.5) \cdot 0.9451$$
$$y_c = (y - (-31.0)) \cdot 0.9150$$
$$z_c = (z - (-26.5)) \cdot 1.1778$$
$$\theta_{\text{raw}} = \text{degrees}\left(\text{atan2}(-y_c, x_c)\right)$$
$$\text{heading}_{\text{mag}} = \left(\theta_{\text{raw}} - 131.2^\circ\right) \pmod{360^\circ}$$

---

## 7. Exact Target Deployment Commands

### Step 1: Stage Files to UNO Q via ADB
```bash
cd ~/SURVIVE-X-QWEN-OPT
./deploy/unoq/stage_navigation_adb.sh
```

### Step 2: Run Standalone Terminal Diagnostic Mode on Target
```bash
adb -s <UNO_Q_DEVICE_ID> shell
cd /home/arduino/SURVIVE-X
python3 unoq_app.py \
    --navigation-only \
    --waypoints waypoints.json \
    --compass-calibration bench_compass_cal.json \
    --declination -1.5 \
    --terminal-diag
```

*Expected Diagnostic Output:*
```text
=== SURVIVE-X Standalone Navigation Diagnostic Mode ===
Waypoints file: waypoints.json
Listening for GNSS fixes and Magnetometer samples. Press Ctrl+C to stop.

[WIRELESS] Fix:True  | Pos:(12.97160,77.59460)   | Sats: 8 | HDOP:1.2 | Acc:±4.2m   | Conn:CONNECTED      | WP:Ranger Station (1420.5m bearing=342.1° true) | Compass:PRESENT XYZ=(195,-32,-25) cal=True (physically measured preliminary bench calibration) mag=223.5° true=222.0° dec=-1.5° age=0.1s turn=RIGHT-AHEAD +24.0° (↗) bridge=online
```

### Step 3: Run Full Unified Service with Automatic Restart
```bash
cd /home/arduino/SURVIVE-X/deploy/unoq
chmod +x *.sh
./install.sh
./start.sh
```

---

## 8. Physical Verification Checklist for Operator

- [ ] **I2C Bus Detection:** Run `i2cdetect -y -r 1` (or STM32 companion log) and confirm device responds at `0x2C`.
- [ ] **Chip ID Verification:** Verify register `0x00` returns `0x80` during boot probe phase.
- [ ] **Non-Blocking I2C Bus:** Disconnect QMC5883P wiring during operation; verify terminal diag reports `Compass:ABSENT` within 2.0s without crashing or freezing the GNSS navigation loop.
- [ ] **Live Heading Rotation:** Rotate device through $360^\circ$ horizontally; confirm magnetic heading sweeps smoothly from $0^\circ$ to $360^\circ$ without discontinuous jumps.
- [ ] **Magnetic Declination Compensation:** Confirm `true_heading = (mag_heading + declination) % 360` matches true geographic north.
- [ ] **Turn Angle Steering Guidance:** Point device toward active waypoint; verify steering label transitions through `LEFT`, `LEFT-AHEAD`, `AHEAD`, `RIGHT-AHEAD`, and `RIGHT`.
- [ ] **Stale Sensor Invalidation:** Cover antenna or pause wireless GNSS stream; verify navigation safely falls back to dead reckoning / suspended steering with appropriate status flags.

---

## 9. Blockers & Limitations

1. **No Tilt Compensation Claimed:**
   - In strict compliance with safety rules, tilt compensation is **disabled and not claimed** because no physically validated 3-axis accelerometer is yet calibrated for orientation on this target.
   - Operating the compass at pitch or roll angles $> 15^\circ$ will degrade azimuth accuracy.
2. **Physical NEO-6M GNSS:**
   - The physical NEO-6M receiver remains unresponsive on bench hardware. The system automatically utilizes verified phone wireless GNSS via `SensorSources` deterministic source selection until physical GNSS hardware is serviced.
3. **Local Field Distortion:**
   - Hard-iron parameters were measured on bench without high-current battery pack or metallic chassis shielding. Field recalibration may be necessary once final mechanical packaging is complete.

## Follow-up verification, 28 November 2026

The full Python discovery run passed 193 tests with local socket access enabled. The focused compass suites passed 20 tests. `node test_rescue.mjs` and `node test_browser_compass.mjs` passed, as did `deploy/unoq/check_assets.py` with a missing-model warning. Current firmware compiled using `arduino-cli compile --fqbn arduino:zephyr:unoq --build-path /tmp/sx54-current --libraries ~/.arduino-custom/libraries unoq_sketch` (147456 bytes flash, 63172 bytes RAM). These checks do not establish physical integration.

The runtime now requires an explicit `--compass-calibration` path. Staging excludes waypoint state, rejects non-aarch64 targets and missing files, fails import preflight, and checks deployed manifest hashes. Staging and the integrity check have not been exercised against a UNO Q in this run. The earlier example using `--declination -1.5` is illustrative only and must be replaced with a verified local value. Omit the option when no verified value is available. The earlier suggested automatic service installation is optional and was not performed.

Operator commands from the repository root, after connecting ADB and identifying the target serial:

```sh
./deploy/unoq/stage_navigation_adb.sh <UNO_Q_SERIAL>
adb -s <UNO_Q_SERIAL> shell 'cp -n /home/arduino/SURVIVE-X/bench_compass_cal.json /home/arduino/SURVIVE-X/compass_cal.json'
arduino-cli upload -p <UNO_Q_UPLOAD_PORT> --fqbn arduino:zephyr:unoq unoq_sketch
adb -s <UNO_Q_SERIAL> shell 'cd /home/arduino/SURVIVE-X && python3 unoq_app.py --navigation-only --terminal-diag --waypoints waypoints.json --compass-calibration compass_cal.json'
```

Supply an existing real waypoint file and a verified east-positive `--declination` value when available. The upload command must use the port reported by `arduino-cli board list`. Sensor disconnection, recovery, heading orientation, live Router Bridge operation, GNSS fallback and safe steering still require physical verification. The bench calibration is preliminary, is specific to the tested mounting, and does not establish tilt compensation or quantitative accuracy.
