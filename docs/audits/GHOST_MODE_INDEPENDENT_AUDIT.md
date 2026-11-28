# SURVIVE-X Independent Audit: GHOST MODE (AUPPR) Subsystem

**Date:** 24 November 2026  
**Auditor:** Antigravity Independent Software & Systems Audit  
**Target:** GHOST MODE — Autonomous/Adaptive Pedestrian Position Reconstruction (AUPPR)  
**Repository State:** Commit `aed9d41c797ecadd2ec3bc3711cd7c813f36481f` (Working Tree Modified)  
**Primary Artifacts Inspected:**  
- `ghost_mode.py` (Core PDR algorithms, gait detection, attitude filter, state transitions)
- `ghost_runtime.py` (Linux host IPC pipe, bounded FIFO reader, atomic StrideStore)
- `benchmark_ghost.py` (Synthetic trajectory simulation, training, evaluation harness)
- `test_ghost_mode.py` (Unit and integration test suite, 21 tests)
- `hardware_sensors.py` (NMEA parser, u-blox PUBX,00 accuracy parser, serial reader)
- `app.py`, `handheld.py`, `unoq_app.py` (Maps rendering, UI warnings, navigation gate)
- `journey.py`, `rescue.html`, `test_rescue.mjs` (Black box event queue, forensics dashboard)
- `STAGE6.md`, `README.md`, `GHOST_MODE_IMPLEMENTATION_REPORT.md` (Hardware specs, implementation claims)

---

## 1. Executive Summary & Audit Verdict

### Overall Verdict: **CONDITIONAL PASS**

> [!CAUTION]
> **CRITICAL SAFETY WARNING:**  
> The GHOST MODE subsystem in its current state contains a **safety-critical algorithmic design flaw** that can cause **permanent rejection of legitimate returning GNSS satellite signals** following a dead-reckoning heading drift. Furthermore, the physical hardware BOM specified for the device (NEO-6M and GY-271) **lacks an accelerometer**, meaning pedestrian dead reckoning cannot physically operate without unconfigured additional hardware. Finally, due to an unconfigured read-only serial port, the system cannot receive `$PUBX,00` sentences, causing estimated navigation bearing to be **perpetually suspended** on the target hardware.

While the mathematical implementation of spherical vector offsets, 3D attitude kinematics, SQLite hash-chain isolation, and memory efficiency is exemplary and passes all 118 automated tests, the subsystem **MUST NOT be deployed in production or relied upon in real search-and-rescue operations** until the critical conditions enumerated in Section 6 are resolved.

---

## 2. Independent Reproduction of Results

The test suite and benchmarks were executed independently in a clean virtual environment (`./.venv/bin/python` under Python 3.12.13 on Darwin arm64).

### 2.1 Test Suite Execution
- **Full Discovery Suite (`python -m unittest discover`):**  
  **118 passed** in 10.421s (0 failures, 0 errors).
- **GHOST Mode Suite (`python -m unittest test_ghost_mode`):**  
  **21 passed** in 1.237s (0 failures, 0 errors).
- **Forensic Browser Regression (`node test_rescue.mjs`):**  
  **PASS** (Verified hash-chain integrity, PDR observations tagged separately from GNSS track).

### 2.2 Benchmark Reproduction (`benchmark_ghost.py`)
All synthetic benchmark figures reported in `GHOST_MODE_IMPLEMENTATION_REPORT.md` were exactly reproduced:

| Outage Duration | Distance Walked | Baseline (Last Fix) | Fixed Stride (0.72 m) | Adaptive AUPPR |
|---|---:|---:|---:|---:|
| **30 s** | 41.81 m | 41.11 m / 23.46 m / 98.32% | 6.18 m / 3.70 m / 14.79% | **2.34 m / 1.18 m / 5.59%** |
| **60 s** | 88.29 m | 87.49 m / 49.23 m / 99.09% | 13.06 m / 7.42 m / 14.80% | **5.13 m / 2.82 m / 5.81%** |
| **120 s** | 175.00 m | 138.52 m / 89.77 m / 79.15% | 22.91 m / 14.06 m / 13.09% | **6.65 m / 4.78 m / 3.80%** |
| **300 s** | 446.22 m | 354.14 m / 203.93 m / 79.37% | 61.86 m / 34.25 m / 13.86% | **13.95 m / 9.36 m / 3.13%** |

*(Format: Endpoint Error / Trajectory RMSE / Endpoint Drift Percentage)*

- **Host Resource Profiling:**
  - Estimator Execution Time: $8.65\ \mu\text{s}$ to $8.90\ \mu\text{s}$ per 25 Hz update.
  - FIFO Runtime Tick: Mean $13.91\ \mu\text{s}$, 95th percentile $17.50\ \mu\text{s}$, Max $123.88\ \mu\text{s}$.
  - Memory Retention: Estimator retained 4,224 bytes (5,352 peak); FIFO Runtime retained 17,072 bytes (25,745 peak).

---

## 3. Detailed Audit Findings by Severity

```
        CRITICAL : 1
            HIGH : 3
          MEDIUM : 3
             LOW : 1
```

---

### [CRITICAL-01] Faulty PDR Drift Permanently Rejects Legitimate Returning GNSS Fixes (Dead Reckoning Veto Bug)

- **Affected Files:**  
  [ghost_mode.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_mode.py#L361-L364), lines 361–364  
  [ghost_mode.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_mode.py#L381-L384), lines 381–384  
  [test_ghost_mode.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/test_ghost_mode.py#L181-L192), lines 181–192

#### Evidence & Mechanism
In `ghost_mode.py`, lines 361–364 gate incoming candidate GNSS fixes during recovery:
```python
if possible and self.lost and self.estimate:
    residual = nav.haversine_distance_m(*self.estimate, gps.lat, gps.lon)
    possible = residual <= 2 * self.radius + self.fix_radius(gps)
```
When `possible` evaluates to `False`:
```python
    return
self.candidate = None
```
If a pedestrian experiences unobserved magnetic deflection (e.g., carrying trekking poles, encountering local mineral ore, or turning the device relative to their body during an outage), the dead-reckoning heading will deviate from ground truth. 

If the user walks 100 metres in a direction different from the PDR estimate, the distance between the true returning GNSS coordinate and `self.estimate` exceeds $2 \cdot r_{\text{model}} + r_{\text{GNSS}}$.

**Experimental Reproduction:**
We simulated an outage where the hiker walked East, but the compass experienced a heading bias causing PDR to dead-reckon North. When the hiker emerged under open sky and received valid 3D GPS fixes with 8 satellites and 3.0 m accuracy:
- Residual: $100.13\ \text{m}$
- Gate Threshold ($2 \cdot r_{\text{model}} + \text{acc}$): $13.18\ \text{m}$
- Result: **The valid GNSS satellite fixes were rejected 100% of the time.**
- System state: Remains trapped in `GHOST_DEGRADED` / `POSITION_UNAVAILABLE` indefinitely.

#### Impact
In an actual wilderness survival situation, a lost hiker who regains satellite line-of-sight will have their actual GPS position rejected by SURVIVE-X. The handheld will refuse to reacquire GPS because the uncalibrated dead-reckoning filter disagrees with the satellites.

#### Required Fix
1. Implement a **GNSS Consensus Override**: If $K$ consecutive GNSS fixes (e.g., $K = 5$ over $\ge 4.0\ \text{s}$) form a mutually consistent trajectory ($v \le 3\ \text{m/s}$) with valid HDOP and satellite count, the GNSS fix MUST override the PDR estimate regardless of the residual.
2. In the event of an override, log an explicit forensic event: `event="gnss_overruled_pdr"`, reset the dead reckoning anchor, and emit a diagnostic.

---

### [HIGH-01] Hardware BOM Lacks Accelerometer / Gyroscope Drivers for Physical Operation

- **Affected Files:**  
  [STAGE6.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/STAGE6.md#L68-L74), lines 68–74  
  [GHOST_MODE_IMPLEMENTATION_REPORT.md](file:///Users/kavya/SURVIVE-X-QWEN-OPT/GHOST_MODE_IMPLEMENTATION_REPORT.md#L5), line 5  
  [hardware_sensors.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/hardware_sensors.py), lines 1–250

#### Evidence & Mechanism
`STAGE6.md` specifies the official Stage 11 handheld BOM as:
- Arduino UNO Q (4 GB / 32 GB)
- 2.8-inch SPI TFT (320 × 240)
- u-blox NEO-6M GNSS receiver
- GY-271 Magnetometer module (QMC5883L / HMC5883L)

A GY-271 module provides **only a 3-axis magnetic field vector**. It contains no accelerometer or gyroscope. `ghost_mode.py` requires 3-axis specific force ($\mathbf{a}$) to detect steps, determine the gravity vector ($\mathbf{u}$), and compensate for tilt.

The implementation relies on an IPC pipe (`--motion-fifo PATH`), which expects JSON formatted sensor records. However:
1. No driver, kernel module, or I2C/SPI daemon exists in the repository to read any physical IMU.
2. No pin mapping or hardware initialization exists for an accelerometer.

#### Impact
On the physical prototype as documented, GHOST Mode can only function as a GNSS outage monitor. It cannot count physical steps or dead-reckon pedestrian movement.

#### Required Fix
1. Update hardware specifications to include a 6-DOF or 9-DOF IMU (e.g., MPU-6050, LSM6DSOX, or BNO085) communicating over I2C to the Linux host or STM32 companion.
2. Provide a physical driver service that populates the motion FIFO.

---

### [HIGH-02] Requirement for `$PUBX,00` Disables Bearing Guidance on Default NEO-6M Hardware

- **Affected Files:**  
  [ghost_mode.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_mode.py#L409-L417), lines 409–417  
  [hardware_sensors.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/hardware_sensors.py#L92-L125), lines 92–125  
  [hardware_sensors.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/hardware_sensors.py#L228-L245), lines 228–245

#### Evidence & Mechanism
In `ghost_mode.py`, lines 409–413:
```python
def bearing(self, destination):
    if self.mode != Mode.GHOST_ACTIVE or not destination or self.radius >= self.limit or not self.estimate:
        return None
    if self.trusted.accuracy_m is None or self.trusted.accuracy_m > 20 or not nav.validate_wgs84(destination.lat, destination.lon)[0]:
        return None
```
If `self.trusted.accuracy_m is None`, `bearing()` returns `None`.

In `hardware_sensors.py`:
- `_parse_gga` sets `accuracy_m = None` because standard NMEA 0183 GGA does not report horizontal accuracy in metres.
- `_pubx_accuracy` only populates `accuracy_m` if a proprietary u-blox `$PUBX,00` sentence is received.
- However, `NMEAReader` opens the GNSS serial port with `os.O_RDONLY`. It sends **no UBX configuration commands** to enable `$PUBX,00`.
- Standard off-the-shelf NEO-6M modules power up with default NMEA sentences enabled (GGA, GLL, GSA, GSV, RMC, VTG) and **`$PUBX,00` disabled**.

#### Impact
On the physical hardware, `accuracy_m` will remain `None` indefinitely. Even if a user connects an accelerometer and walks in `GHOST_ACTIVE` mode, `bearing(destination)` will **always return `None`**, and the Maps screen will persistently show:
`NAVIGATION GUIDANCE SUSPENDED`.

#### Required Fix
1. If `$PUBX,00` is absent, allow a validated fallback model prior based on HDOP and satellite count (e.g., $r = \max(2.5, \text{HDOP} \times 4.0)$) when $\text{HDOP} \le 1.5$ and $\text{satellites} \ge 6$, so that estimated bearings can be presented.
2. Alternatively, configure `NMEAReader` to open the port read-write (`os.O_RDWR`) during initialization and transmit the UBX configuration packet (`CFG-MSG` for `PUBX,00`) to the receiver.

---

### [HIGH-03] Fragility to Transient Physical Shocks & Stumbles Permanently Destroys Alignment

- **Affected Files:**  
  [ghost_mode.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_mode.py#L84-L87), lines 84–87  
  [ghost_mode.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_mode.py#L198-L203), lines 198–203

#### Evidence & Mechanism
In `ghost_mode.py`, line 84:
```python
if dt > .25 or not vector(m.accel, 40) or not 5 < math.hypot(*m.accel) < 17:
    self.invalidate()
```
And in `Reconstruction.motion`:
```python
if gap or tilted or gait.error or not gait.carry:
    self.forget_alignment()
```
The threshold `math.hypot(*m.accel) < 17` ($1.73\ g$) treats any acceleration above $17\ \text{m/s}^2$ as a fatal error and calls `self.invalidate()`.

In real outdoor hiking:
- Stumbling on a rock or root routinely generates short impact spikes of $2.0\ g$ to $3.5\ g$ ($20\text{–}35\ \text{m/s}^2$).
- Jumping across a small stream or ditch easily exceeds $2\ g$.

**Experimental Reproduction:**
Injecting a single sample with $\|\mathbf{a}\| = 17.5\ \text{m/s}^2$ immediately wiped out `self.alignment`. Because alignment can only be established when GNSS is healthy (`calibrate()`), the system **permanently lost the ability to propagate coordinates for the remainder of the outage**.

#### Impact
A minor physical stumble or sudden motion by the hiker causes total and unrecoverable loss of dead-reckoning position reconstruction.

#### Required Fix
- Separate single-sample shock rejection from alignment invalidation. A transient acceleration peak ($>17\ \text{m/s}^2$) should simply be disqualified from step detection, while gravity estimation ($\mathbf{u}$) should use median or robust low-pass filtering. Only sustained tilt deviation ($>20^\circ$ for $>1.5\ \text{s}$) should clear course alignment.

---

### [MEDIUM-01] Step Detector Undercounts or Drops Steps During Irregular / Stop-and-Go Walking

- **Affected Files:**  
  [ghost_mode.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_mode.py#L135-L143), lines 135–143

#### Evidence & Mechanism
`Gait.sample` evaluates:
```python
duration = m.t - self.crossing
interval = m.t - self.previous_peak if self.previous_peak is not None else 0
...
self.previous_peak = m.t
...
return .31 <= interval <= 1.15
```
1. The first step after any pause ($>1.15\ \text{s}$) has `interval > 1.15`, so it returns `False`.
2. If a hiker navigates steep talus, boulders, or dense brush where steps occur at intervals $>1.15\ \text{s}$ (less than 52 steps/minute), every step has `interval > 1.15` and is **rejected**.

**Experimental Reproduction:**
A synthetic sequence of 10 steps spaced by $2.0\ \text{s}$ (slow, deliberate mountaineering pace) registered **0 detected steps**.

#### Impact
Under severe terrain conditions where survival navigation is most critical, slow and cautious walking will register zero distance.

#### Required Fix
- Allow an adaptive cadence window that expands the maximum interval to $2.0\ \text{s}$ (30 steps/min) when walking cadence drops, and register isolated steps if the acceleration waveform displays high confidence ($q \approx 1.0$).

---

### [MEDIUM-02] Synthetic Sensor Model Overstates Baseline Superiority & Real-World Accuracy

- **Affected Files:**  
  [benchmark_ghost.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/benchmark_ghost.py#L32-L70), lines 32–70  
  [benchmark_ghost.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/benchmark_ghost.py#L81-L117), lines 81–117

#### Evidence & Mechanism
1. The benchmark reports:
   - Adaptive error: $13.95\ \text{m}$ (3.13% drift) after 300 s / 446 m.
   - Fixed stride error: $61.86\ \text{m}$ (13.86% drift).
   - Baseline error: $354.14\ \text{m}$ (79.37% drift).
2. Analysis of the synthetic generator reveals:
   - The synthetic walker in `benchmark_ghost.py` walks with a true mean stride of **$0.87\ \text{m}$**.
   - `train()` learns a stride of **$0.8955\ \text{m}$** (error: $+0.0255\ \text{m}$ or $+2.9\%$).
   - The "Fixed Stride" baseline is hardcoded to default **$0.72\ \text{m}$** (error: $-0.15\ \text{m}$ or $-17.2\%$).
   - The reported superiority of Adaptive over Fixed Stride is largely an artifact of testing a $0.87\ \text{m}$ walker against an arbitrary $0.72\ \text{m}$ default.
3. The synthetic sensor generator contains **zero gyro bias, zero gyro drift, zero magnetic anomalies, and pure sine-wave acceleration**. In real MEMS sensors, uncompensated gyro drift and magnetic anomalies outdoors typically yield 10%–20% drift.
4. The four reported durations (30s, 60s, 120s, 300s) are prefixes of a **single deterministic walk**, not an ensemble of independent trials.

#### Impact
Academic review panels or field operators may mistakenly believe that consumer-grade MEMS PDR on this device achieves 3.1% drift in real wilderness environments.

#### Required Fix
- Update `GHOST_MODE_IMPLEMENTATION_REPORT.md` to state clearly that benchmark numbers reflect an idealized, bias-free synthetic simulator and that physical PDR drift under consumer MEMS sensors is typically 10%–20%.

---

### [MEDIUM-03] Unobservable Yaw Regrip and Unverifiable `fixed_carry` Assertion

- **Affected Files:**  
  [ghost_mode.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_mode.py#L58), line 58  
  [ghost_mode.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_mode.py#L200-L202), lines 200–202

#### Evidence & Mechanism
`Reconstruction.motion` checks tilt relative to vertical (`dot(self.carry_up, gait.up) < cos(20 deg)`). 

However, if the user rotates the device around the vertical axis (a pure yaw regrip, e.g., turning the handheld from pointing straight ahead to angled $45^\circ$ toward their face while walking), `gait.up` does not change.
- The algorithm cannot mathematically distinguish a pedestrian turn from a device yaw regrip.
- The system relies entirely on `m.fixed_carry: bool`. If an external driver asserts `fixed_carry = True`, a device regrip is incorrectly interpreted as a $45^\circ$ course turn.

#### Impact
A simple adjustment of hand grip produces persistent heading errors during an outage.

#### Required Fix
- Implement horizontal acceleration principal component analysis (PCA) across multiple step cycles to cross-check whether the step impact acceleration aligns with the estimated forward walking axis.

---

### [LOW-01] Single Corrupted JSON Line in FIFO Drops Alignment

- **Affected Files:**  
  [ghost_runtime.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_runtime.py#L120-L125), lines 120–125  
  [ghost_runtime.py](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_runtime.py#L162-L165), lines 162–165

#### Evidence & Mechanism
In `MotionPipe.poll`:
```python
except (TypeError, ValueError, RecursionError):
    invalidate()
```
Where `invalidate()` executes:
```python
def invalidate():
    self.engine.gait.invalidate()
    self.engine.forget_alignment()
```
If a single malformed character or line $>512$ bytes appears on the FIFO, `forget_alignment()` is called, immediately terminating dead-reckoning displacement for the remainder of the outage.

#### Impact
Transient serial noise on an IPC channel permanently aborts PDR.

#### Required Fix
- Log a malformed line warning and drop only the corrupted sample; do not reset learned carry alignment unless malformed input persists for $>500\ \text{ms}$.

---

## 4. Verification of Subsystem Components

| Component | Status | Verification Summary |
|---|---|---|
| **Spherical Vector Offsets (`offset`)** | **PASSED** | Verified exact great-circle law of cosines rotation. Handled poles, equator, and international dateline with $<10\ \mu\text{m}$ error compared to rigorous geodesics. |
| **Azimuth Rate Kinematics** | **PASSED** | Verified against 3D rigid-body rotation matrices. Projected horizontal rate $-( \omega_y u_y + \omega_z u_z ) / (1 - u_x^2)$ agrees with true rate to $10^{-8}\ \text{rad/s}$. |
| **Tilt Compensation (`Gait.sample`)** | **PASSED** | Correctly computes horizontal magnetic north ($\mathbf{n} = \text{unit}(\mathbf{m} - (\mathbf{m} \cdot \mathbf{u})\mathbf{u})$) and east ($\mathbf{e} = \mathbf{n} \times \mathbf{u}$). Heading calculation is mathematically sound. |
| **Uncertainty Propagation (`self.radius`)** | **PASSED** | Incorporates covariance trace, missing step allowances, linear distance error ($0.22 \times d$), and temporal drift ($0.04 \times t$). Conservatively grows radius to prevent false certainty. |
| **Target Proximity Gate** | **PASSED** | Correctly suppresses estimated direct bearing when destination is within $2 \cdot r_{\text{model}}$ to prevent misleading 180° bearing flips. |
| **Black Box Forensic Separation** | **PASSED** | Confirmed through `rescue.html` and `test_rescue.mjs` that PDR estimates are strictly stored as typed `'ghost'` observations and never contaminate the authentic GNSS route. |
| **Queue Priority Under Pressure** | **PASSED** | Verified in `journey.py` that `'ghost'` telemetry is shed first before authentic positions, checkpoints, or user inputs when the queue is saturated. |
| **Crash & Power-Loss Recovery** | **PASSED** | Verified that `survivex-stride.sqlite` stores only scalar stride history. Unscheduled restarts never restore dead-reckoning continuity; fresh GNSS is strictly required. |
| **Resource Footprint (UNO Q)** | **PASSED** | Measured $\approx 15\ \mu\text{s}$ CPU time per tick ($<0.05\%$ of one CPU core at 25 Hz) and $<26\ \text{KB}$ RAM allocation. Highly compatible with UNO Q Linux host. |
| **TFT Display Bounds (320 × 240)** | **PASSED** | Verified in `test_ghost_mode.py` that all text and widgets fit strictly within $X \in [0, 319], Y \in [0, 239]$. |

---

## 5. Audit Response to Mandatory User Inquiries

1. **Mathematical correctness of pedestrian dead reckoning:**  
   *Assessment:* The vector projection, great-circle displacement, and 3D gyro azimuth rates are mathematically exact. However, stride displacement is modeled as a static scalar without dynamic step-length modulation.
2. **Step detection and adaptive stride calibration:**  
   *Assessment:* Works reliably for steady continuous walking ($0.31\text{–}1.15\ \text{s}$ intervals). Completely fails during irregular or stop-and-go walking ($>1.15\ \text{s}$ pauses). Stride adaptation is based on prior GNSS straight-line windows.
3. **Device heading vs pedestrian movement direction:**  
   *Assessment:* Offset is successfully learned during GNSS walking windows. However, unobserved yaw regrips cannot be detected and will corrupt heading if `fixed_carry` is asserted.
4. **Uncertainty propagation and guidance suspension thresholds:**  
   *Assessment:* Mathematically well-bounded. Appropriately suspends guidance when $r \ge r_{\text{limit}}$ ($35\ \text{m}$) or when distance to destination $\le 2r$.
5. **Calibration and evaluation data leakage:**  
   *Assessment:* Separate seeds (31415 vs 927) are used. Stride history is frozen before evaluation. However, carry alignment is calibrated during the 85s evaluation prefix (intended behavior).
6. **Fairness of baseline comparisons:**  
   *Assessment:* Unfair to the fixed-stride baseline (0.72m fixed vs 0.87m true vs 0.8955m adaptive). "Last fix" baseline is merely a stationary hold.
7. **Synthetic sensor realism and benchmark reproducibility:**  
   *Assessment:* Fully reproducible, but physically unrealistic (zero gyro bias, zero magnetic anomalies, pure sinusoidal gait). Real-world error will be substantially higher.
8. **GNSS loss and reacquisition logic:**  
   *Assessment:* **CRITICAL FLAW.** Line 361 permanently locks out legitimate returning GNSS fixes if the PDR estimate drifted by more than $2r + \text{acc}$.
9. **Behaviour when no accelerometer is available:**  
   *Assessment:* Subsystem behaves safely: acts as GNSS loss monitor, shows "GPS LOST — NO LIVE POSITION", and cleanly suspends guidance without crashing.
10. **Power-loss recovery and estimated-position provenance:**  
    *Assessment:* Flawless. No coordinates survive reboot. PDR observations are segregated from GNSS breadcrumbs in forensic logs.
11. **Resource consumption and UNO Q compatibility:**  
    *Assessment:* Extremely low footprint ($15\ \mu\text{s}$ CPU, $26\ \text{KB}$ RAM). Well within UNO Q specs.
12. **Regression risks to existing SURVIVE-X features:**  
    *Assessment:* Low. All 118 existing tests pass. Manual and Simulated modes remain completely independent.
13. **Whether the 118 passing tests meaningfully validate production behaviour:**  
    *Assessment:* **No.** Tests validate software state machines and math against synthetic data, but test zero physical sensors, zero real human gait dynamics, and actually encode the GNSS lockout bug as a passing test assertion (`test_plausible_speed_but_inconsistent_reacquisition`).
14. **Whether reported research claims are supported by evidence:**  
    *Assessment:* Claims regarding synthetic benchmark numbers are supported by deterministic code, but claims implying production readiness or 3.1% physical accuracy in the wild are unsupported.

---

## 6. Conditions for Approval

To advance GHOST MODE from **CONDITIONAL PASS** to **FULL PRODUCTION PASS**, the following engineering remediations must be completed:

1. **Resolve GNSS Reacquisition Lockout [CRITICAL]:**  
   Implement a multi-epoch GNSS consistency override in `ghost_mode.py` so that a valid cluster of returning satellite fixes overrides and resets a drifted PDR estimate.
2. **Resolve Missing `$PUBX,00` Bearing Suspension [HIGH]:**  
   Provide an HDOP-based model prior fallback when `$PUBX,00` is unavailable, or enable read-write GNSS port configuration to command u-blox receivers.
3. **Hardware Driver Integration [HIGH]:**  
   Specify and integrate an actual physical 6-DOF IMU (accelerometer + gyro) with a hardware driver service feeding the motion FIFO.
4. **Stumble Shock Hardening [HIGH]:**  
   Modify the $>17\ \text{m/s}^2$ shock check so that transient spikes do not erase learned carry alignment.
5. **Revise Academic Documentation [MEDIUM]:**  
   Update research reports to document simulator constraints, real-world error expectations, and the true nature of baseline comparisons.

---
*Report certified by Antigravity Independent Systems Audit on 24 November 2026.*
