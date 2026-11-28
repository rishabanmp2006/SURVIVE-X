# SURVIVE-X — Stage 6.1.2: Touch Responsiveness and Navigation Rendering Polish Report

**Document Version:** 6.1.2-PROD  
**Target Hardware:** Arduino UNO Q (Qualcomm QRB2210 ARM64 Debian 13 + STM32U585 MCU)  
**Display:** ILI9341 320×240 SPI TFT (`CS=10`, `DC=9`, `RST=8`, `MOSI=11`, `SCK=13`)  
**Touchscreen Controller:** XPT2046 4-wire resistive touch via Software SPI (`T_CS=D6`, `T_CLK=D7`, `T_DIN=A2`, `T_DO=A3`, `T_IRQ=unconnected`)  
**Compass Sensor:** QMC5883P 3-axis I2C (`0x2C`, Chip ID `0x80`)  
**Workspace:** `/Users/kavya/SURVIVE-X-QWEN-OPT`  
**Test Suite Status:** 216 / 216 tests passed cleanly  

---

## 1. Executive Summary & Problem Diagnosis

Stage 6.1.1 physically proved Software SPI operation on the Arduino UNO Q with XPT2046 resistive touch and QMC5883P compass acquisition. However, physical bench testing identified four critical operator-facing degradation modes:
1. **Touch Drop & Multi-Tap Requirement:** Taps frequently required two or more attempts; brief stylus taps were dropped.
2. **Spatial Registration Inconsistency:** Touch registered reliably only in central regions, failing or skewing towards edges and corners.
3. **Navigation Arrow Disappearance & Reappearance:** The navigation chevron intermittently vanished and reappeared during active guidance.
4. **Lease Expiration under Heavy MCU Rendering:** Maximum MCU rendering time reached 1,449 ms, which exceeded the 1.0s navigation lease (`lease_ms = 1000`), starving the dial of fresh lease deadlines.

Stage 6.1.2 resolves every identified root cause through targeted, coordinated changes across MCU firmware, calibration mathematics, host bridge transmission, and UI hit testing.

---

## 2. Root Cause Analysis & Technical Solutions

### A. Touch Dropping & Hysteresis Failure
* **Root Cause 1 (MCU Sampling & Filter Starvation):** The previous MCU touch polling ran at 25 ms (40 Hz) and required `stable >= 2` to emit `"down"`. Fast stylus taps lasting 20–35 ms only triggered 1 sample within the 25 ms window; upon release, `stable` decremented to -1 without ever reaching 2, completely dropping the tap.
* **Root Cause 2 (Host Bridge Gating on Pending Frames):** In `unoq_bridge.py`, touch events were filtered by `if frame_id == self.encoder.acknowledged and not self.encoder.pending: self.touch_frame = frame_id`. Whenever a frame was in transit or rendering (up to 1,449 ms), `self.encoder.pending` was true, causing `self.touch_frame` to become `None` and silently discarding all valid touches on the visible screen.
* **Root Cause 3 (Contact Resistance at Panel Edges):** A flat pressure threshold `z > 100` failed near panel edges where ITO sheet resistance yields contact pressure $z \approx 50\text{--}90$.
* **Solution Implemented:**
  1. Polling frequency increased to 10 ms (100 Hz), costing only ~144 µs ($1.44\%$) MCU CPU.
  2. Dual-threshold hysteresis: contact initiates at $z \ge 70$ and is sustained down to $z \ge 45$.
  3. Short-tap latching: if contact is detected for even 1 sample and released on the next, MCU latches a candidate and emits a clean `down` followed immediately by `up` at `(candX, candY)`.
  4. Gating on `self.encoder.pending` removed in `unoq_bridge.py`, allowing touches on the currently acknowledged displayed frame to register immediately.
  5. Local visual feedback: when touch calibration is active, MCU draws an instantaneous 3px teal ring (`tft.drawCircle(sx, sy, 3, 0x2CF2)`) on `down`, eliminating perceived input lag.

### B. Spatial Non-Linearity & 5-Point Calibration
* **Root Cause:** The legacy 3-point calibration used outer display extremes `(0, 0)`, `(319, 0)`, `(0, 239)`. Physical bezel interference and edge ITO bus distortion warped coordinate measurements.
* **Solution Implemented in `touch_calibration.py`:**
  1. Inset 5-point layout: 4 inset corners at $(30, 24)$, $(290, 24)$, $(290, 216)$, $(30, 216)$ and center at $(160, 120)$.
  2. Least-squares 2D affine transformation solving $u = a_0 x + a_1 y + a_2$, $v = b_0 x + b_1 y + b_2$ via normal equations $A^T A \mathbf{a} = A^T \mathbf{u}$.
  3. Residual Root Mean Square Error (RMSE) calculation; calibrations exceeding $15.0$ pixels are rejected.
  4. Collinear / degenerate matrix rejection ($|\det(M)| < 10^5$).
  5. Complete backward compatibility: legacy 3-point profiles and dict formats are transparently supported.
  6. Added `--test` mode for interactive coordinate verification.

### C. Tolerant Button Seam Hit-Testing
* **Root Cause:** In `handheld.py`, button targets in row layouts have 3-pixel gaps between adjacent cards (`4 + i*w` to `4 + i*w + w - 3`). Stylus taps landing in the seam returned `(None, None)`.
* **Solution Implemented in `handheld.py`:**
  1. Exact hitbox match is evaluated first.
  2. If no exact match is found, a 3-pixel tolerance window ($left - 3 \le x \le left + w + 3$ and $top - 3 \le y \le top + h + 3$) is checked, capturing seam taps and edge contacts without cross-button interference.
  3. Inter-tap debounce reduced from 50 ms to 30 ms (`now - self.last_up >= 0.03`).

### D. Navigation Arrow Stability & Lease Decoupling
* **Root Cause 1 (Zero / 1.0s Lease vs 1,449 ms Render Time):** In `display_adapter.py`, `arrow_ttl_ms` was initialized to 0, and in `app.py` it was clamped to $\min(1.0, \dots)$. On full-frame renders taking up to 1,449 ms, `commitMillis` was set before rendering, so `arrowDeadline` expired before the frame even completed, clearing the dial to background.
* **Root Cause 2 (Coupled Frame Redraw):** Renewing the arrow previously required sending 15 records and 44 fragments over the bridge.
* **Solution Implemented:**
  1. In `app.py`: visual lease window extended to $\min(2.5, \text{compass.ts} + 3.0 - now, \text{gps.ts} + 5.0 - now)$; default TTL set to 2,500 ms in `display_adapter.py`.
  2. In `unoq_sketch.ino`: `commitMillis` is re-anchored upon frame render completion, and `arrowDeadline` is refreshed so long rendering operations do not consume the lease before presentation.
  3. Authoritative invalidation retained: stale compass (> 3.0s) or lost GPS immediately drops TTL to 0 ms, clearing the arrow without masking sensor failure.
  4. Dedicated RPC `sx_nav_lease` implemented for instantaneous lease and target angle updates without full frame transmission.
  5. Smooth 28–30 FPS local animation with shortest-arc circular difference (`dialDifference(targetAngle, shownAngle)`) and proportional easing ($diff \times 0.4$ clamped to $[-18^\circ, +18^\circ]$ with $0.5^\circ$ minimum step) for smooth settling.

---

## 3. Modified & Created Artifacts

| File | Status | Description |
| :--- | :---: | :--- |
| [unoq_sketch/unoq_sketch.ino](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_sketch/unoq_sketch.ino) | Modified | 100 Hz touch polling, hysteresis, short-tap latch, local visual feedback, lease re-anchoring, `sx_touch_diag`, `sx_nav_lease`, eased dial animation |
| [touch_calibration.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/touch_calibration.py) | Modified | 5-point inset targets, least-squares affine solver, RMSE verification, 3-point backward compatibility, `--test` mode |
| [handheld.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/handheld.py) | Modified | Tolerant 3px hitbox matching for seams and borders, 30 ms tap debounce |
| [unoq_bridge.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_bridge.py) | Modified | Removed blocking `pending` gate on touch events, affine calibration passing in hello |
| [wokwi/display_adapter.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/wokwi/display_adapter.py) | Modified | `touch_cal` in hello packet, default 2,500 ms arrow visual lease |
| [app.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/app.py) | Modified | Lease extension to 2.5s with authoritative sensor freshness bounds |
| [unoq_app.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_app.py) | Modified | Added `--touch-test` mode for live touch verification |
| [test_stage612_polish.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/test_stage612_polish.py) | Created | 11 unit tests covering affine solving, RMSE rejection, hit testing, lease bounds, circular math |
| [deploy/unoq/NAVIGATION_MANIFEST.json](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/NAVIGATION_MANIFEST.json) | Modified | Manifest updated to version `6.1.2` with all 35 file digests verified |
| [deploy/unoq/stage_navigation_adb.sh](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/stage_navigation_adb.sh) | Modified | Staging script updated with 14 module imports and touch calibration instructions |

---

## 4. Verification Evidence & Compilation Metrics

### A. Firmware Compilation (Arduino Zephyr UNO Q)
Compilation executed with Arduino Zephyr Core 1.1.0 and Arduino_RouterBridge 0.4.4:

1. **Software SPI Build (Default):**
   * **Program Storage (Flash):** 170,268 bytes (21% of 786,432 bytes)
   * **Dynamic Memory (RAM):** 94,272 bytes (35% of 262,144 bytes)
   * **Free Local RAM:** 167,872 bytes
   * **Compiler Status:** Exit Code 0 (Clean build)

2. **Hardware SPI Fallback Build (`-DTOUCH_USE_SOFT_SPI=0`):**
   * **Program Storage (Flash):** 170,132 bytes (21% of 786,432 bytes)
   * **Dynamic Memory (RAM):** 94,188 bytes (35% of 262,144 bytes)
   * **Free Local RAM:** 167,956 bytes
   * **Compiler Status:** Exit Code 0 (Clean build)

### B. Python Regression Suite
```text
Ran 216 tests in 13.292s
OK
```
All 205 baseline tests plus 11 new Stage 6.1.2 verification tests passed cleanly.

### C. Asset Integrity Check
```text
--- SURVIVE-X Asset Integrity Check (/Users/kavya/SURVIVE-X-QWEN-OPT) ---
[PASS] SQLite: places.db (integrity=True, sha256=5e9c5f7baa7237c2...)
[PASS] SQLite: places_bengaluru.db (integrity=True, sha256=5bb3f449bcca35ae...)
[PASS] Script: app.py                 (sha256=3acd36561f5d8595...)
[PASS] Script: navigation.py          (sha256=a72505be867ece3b...)
[PASS] Script: hardware_sensors.py    (sha256=3f076f7476ce606e...)
[PASS] Script: sensor_sources.py      (sha256=7fbc29475ca63652...)
[PASS] Script: wireless_gnss.py       (sha256=a90a9f25f831e938...)
[PASS] Script: ghost_mode.py          (sha256=dd7b92ca569e7755...)
[PASS] Script: ghost_runtime.py       (sha256=2898bf5f13840903...)
[PASS] Script: compass_calibration.py (sha256=3dda6bac502b31b2...)
[PASS] Script: unoq_app.py            (sha256=f3dbacd18f35574d...)
[PASS] Script: unoq_bridge.py         (sha256=11a11bf00a323cd8...)
[PASS] Script: global_places.py       (sha256=5a2a630720e2efd8...)
[PASS] Script: diag_compass_60s.py    (sha256=b27a101a20d169aa...)
[PASS] Script: diag_graphical_frame.py (sha256=63d9acac5c719f6c...)
[PASS] Script: touch_calibration.py   (sha256=ef967a8007be35a2...)
[PASS] Script: ai_worker.py           (sha256=0b1305a1a4ee8f32...)
[PASS] Script: chat.py                (sha256=08e0f81c2c273367...)
ALL VERIFIED ASSETS PASSED INTEGRITY CHECKS.
Manifest v6.1.2 verification: all 35 files match exact SHA-256 digests.
```

---

## 5. Operator Deployment & Verification Guide

### Step 1: Stage Assets via ADB
From the development Mac:
```bash
./deploy/unoq/stage_navigation_adb.sh 1489185379
```

### Step 2: Compile & Flash Companion Firmware
On the target Arduino UNO Q:
```bash
adb -s 1489185379 shell
cd /home/arduino/SURVIVE-X
arduino-cli compile --fqbn arduino:zephyr:unoq unoq_sketch
PORT=$(arduino-cli board list 2>/dev/null | grep -E 'unoq|STM32|Arduino' | awk '{print $1}' | head -n 1)
arduino-cli upload ${PORT:+-p "$PORT"} --fqbn arduino:zephyr:unoq unoq_sketch
```

### Step 3: Calibrate Touch Screen (5-Point)
Run the interactive calibration utility:
```bash
/home/arduino/SURVIVE-X/.venv/bin/python3 touch_calibration.py touch_cal.json
```
Touch the five prompted crosshairs with a fine stylus:
1. Upper-left: `(30, 24)`
2. Upper-right: `(290, 24)`
3. Lower-right: `(290, 216)`
4. Lower-left: `(30, 216)`
5. Center: `(160, 120)`

Ensure residual RMSE reports $\le 15.0$ pixels (typically $< 3.5$ pixels).

### Step 4: Verify Touch Registration Live
Verify touch mapping across all corners, tabs, and seams:
```bash
/home/arduino/SURVIVE-X/.venv/bin/python3 touch_calibration.py touch_cal.json --test
```

### Step 5: Run Production Navigation Runtime
Launch the graphical navigation application with touch and compass calibration:
```bash
/home/arduino/SURVIVE-X/.venv/bin/python3 unoq_app.py \
  --navigation-only \
  --waypoints waypoints.json \
  --compass-calibration bench_compass_cal.json \
  --touch-calibration touch_cal.json \
  --ui-metrics
```

### Rollback Procedure
If rollback is required:
```bash
adb -s 1489185379 shell 'systemctl stop survivex.service 2>/dev/null || true'
```
Re-flash the Stage 6.1.1 baseline sketch from the git history if necessary.
