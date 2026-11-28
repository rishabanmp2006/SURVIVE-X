# GHOST MODE implementation report

**Status on 24 November 2026.** The Linux host can reconstruct a pedestrian track from calibrated motion measurements, withhold a bearing when the movement direction is unknown, and record how well the reconstruction agrees with returning GNSS. On a held-out synthetic walk, the adaptive estimate finished 13.95 m from ground truth after a 300 s outage. It spent only 77.28 s of that outage in the guidance-eligible state. The remaining estimates were available as evidence.

**Physical deployment limit.** The current Stage 11 handheld specifies a 4 GB / 32 GB UNO Q, a NEO-6M receiver, GY-271 compass module and 320 × 240 display. Earlier 2 GB memory figures describe a different configuration. The repo contains no verified accelerometer or gyro driver on this build. A GY-271 magnetic vector cannot count footsteps or measure gravity. With the documented inputs alone, Maps preserves the last trusted GNSS observation, reports distance unknown and suspends guidance during loss. No physical positioning accuracy, target timing or display operation was validated in this session. [Project hardware record](STAGE6.md) · [Arduino UNO Q datasheet](https://docs.arduino.cc/resources/datasheets/ABX00162-datasheet.pdf)

## Run the demonstration

From the project root, these commands exercise the actual estimator with deterministic synthetic input. They require no model, GNSS receiver, network or additional Python packages.

~~~sh
.venv/bin/python benchmark_ghost.py --demo
.venv/bin/python benchmark_ghost.py
.venv/bin/python -m unittest test_ghost_mode
~~~

The first command prints state transitions, source-tagged estimates and the eventual correction. The holdout loses GNSS just after 85 s, receives the first returning fix at 206 s and accepts the third at 208 s. To inspect the records, run the following, then open the generated JSON through the file picker in the local rescue dashboard. Select **ghost** in the event filter to inspect estimates, uncertainty and correction alongside the GNSS-only track.

~~~sh
demo_dir=$(mktemp -d)
.venv/bin/python benchmark_ghost.py --export "$demo_dir/walk.json"
~~~

The demo uses a temporary SQLite store labelled **SYNTHETIC TEST DATA** and creates a new export. The normal app never calls the trajectory generator. To exercise the visible Maps states without a sensor, the integration test feeds the local driver interface and inspects the actual handheld renderer at four points in the walk. [Offline dashboard](rescue.html) · [Integration tests](test_ghost_mode.py)

## Architecture and inputs

The UNO Q Linux process owns all calculations. The existing serial thread reads GNSS, the application loop advances reconstruction, and the existing SQLite recorder thread writes consented journey events. The STM32 display transport, watchdog and Wokwi surrogate keep their existing responsibilities. The optional phone bridge supplies a different position source and does not feed the reconstruction. Its browser location can be fused and its preview compass lacks independent heading assurance.

Both interactive live-GNSS launchers enable the state machine automatically. The desktop manual, simulated and paired-phone modes retain their own navigation. Switching away from live input clears continuity. The application returns a valid live GPSReading only when the current input matches the accepted fix. Estimated positions have a separate data path to Maps and the incident timeline. Saving a waypoint, returning to start, searching nearby, claiming arrival and drawing the normal steering arrow continue to use the existing GNSS/navigation checks. GHOST can show an estimated absolute destination bearing. It cannot establish terrain access.

**Receiver input.** Checksummed GGA remains the only sentence that establishes a fix. An optional checksummed u-blox `PUBX,00` on the same input supplies the receiver's horizontal accuracy in metres when the UTC epoch matches, positions agree within 1.5 m, the messages are within one second, and the reported navigation mode is G3 or D3 with no DR flag. The reader handles either order and preserves the GGA timestamp. A late adverse accuracy update can revoke the anchor. Plain GGA has no metre accuracy. There is no HDOP-to-metres conversion. Actual receiver output and configured WGS84 datum need confirmation on the purchased unit. [u-blox 6 protocol specification, §21.2](https://content.u-blox.com/sites/default/files/products/documents/u-blox6_ReceiverDescrProtSpec_%28GPS.G6-SW-10018%29_Public.pdf)

**Motion input.** Both launchers accept `--motion-fifo PATH`, `--declination DEGREES` and `--ghost-limit METRES`. The FIFO is optional. An installation with an identified, existing motion driver can deliver newline-delimited JSON objects using this contract.

| Field | Measurement or assertion |
|---|---|
| `t` | Acquisition time in seconds on the host monotonic clock. Translate device timestamps before submission. |
| `accel` | Three specific-force components in m/s², including gravity. At rest, gravity support points up. |
| `gyro` | Optional three-axis angular velocity in rad/s, right-hand positive. |
| `mag` | Optional, calibrated magnetic field in µT after hard/soft iron and mounting corrections. |
| `calibrated` | Boolean supplied by the driver after valid magnetic calibration. |
| `fixed_carry` | Boolean assertion that the device maintains a stable orientation relative to the pedestrian. Use false for free hand, regrip, pocket change or unknown mounting. |

All vectors share the right-handed **forward, left, up** device frame. Declination is verified local east-positive degrees. The live runner reads up to 8 KiB per tick without waiting, accepts records up to 512 bytes, and rejects stale or future samples. The harness uses 25 Hz. Gaps over 125 ms reset cadence and alignment, and measurements older than 250 ms are unavailable. A repeated or reversed timestamp cannot create a step. Only configure a private FIFO written by the verified local driver. The published interface does not identify a chip, assign pins, set calibration implicitly or install a new physical sensor.

## Adaptive Uncertainty-Aware Pedestrian Position Reconstruction (AUPPR)

The implementation contribution is the coupling of course alignment learned from GNSS walking windows, source-specific guidance gates, an interpretable error budget and recoverable estimates on this handheld architecture. Step counting, complementary filtering, stride learning and dead reckoning are established techniques.

1. **Step timing.** The detector uses the orientation-invariant feature `d = ‖a‖ − 9.80665` m/s². A low phase below −0.45 arms a high crossing above 0.85. The pulse must last 35–350 ms, peak below or equal to 5 m/s² above gravity, and follow another qualifying pulse by 0.31–1.15 s. The first pulse establishes cadence. Pulse height and duration give a bounded quality weight `q` for uncertainty. Position is never obtained by double-integrating acceleration.
2. **Azimuth.** A normalized low-pass gravity vector `u` uses a 0.35 s time constant. Magnetic north in the horizontal plane is `n = normalize(m − (m · u)u)`, and east is `n × u`. The top-edge magnetic azimuth is `atan2(east_x, north_x)`. Add declination once. For a tilted body with forward axis `x`, clockwise heading rate is `−(ωy uy + ωz uz) / (1 − ux²)`. A 0.4 s complementary correction pulls the gyro prediction toward the accepted magnetic measurement. Missing gyro increases the modelled heading spread. The filters reject a near-vertical forward axis, field outside 20–75 µT, a change over 20% from the accepted field reference, a horizontal field below 8 µT, or an angular innovation over 23°. These are engineering thresholds. Calibration and field stability depend on the actual enclosure. [Magnetometer interference testing](https://docs.inertialsense.com/user-manual/reference/interference/)
3. **Stride and course calibration.** For a good GNSS window with endpoint separation `D` and `N` detected steps, the candidate stride is `D/N`. Windows normally span 20–60 s, contain at least 20 steps, cover at least three times the sum of the two anchor error terms, and imply 0.55–2.4 m/s and 0.35–1.25 m/step. The circular resultant of device headings must exceed or equal 0.975. The bearings on either side of an intermediate GNSS observation must agree within 18°. The median of up to 12 accepted windows estimates stride. With fewer than three windows the spread is 0.18 m, then `max(0.06 m, 1.483 × MAD)`. The default stride is 0.72 m. Window count and spread expose the amount and consistency of evidence.
4. **Device angle and pedestrian course.** Each eligible window estimates their angular offset from GNSS course minus mean device azimuth. Two consecutive offsets must agree within 12°. A circularly centred median uses up to three offsets. Sampling gaps, missing calibration, interference, unstable carry, or a gravity vector more than 20° from the learned carry orientation invalidate alignment. A yaw-only regrip can look identical to a pedestrian turn. A fixed-carry assertion that stays true during such a regrip can produce a wrong course.
5. **Displacement.** For each qualified step of length `s` and estimated course `h`, accumulate `N += s cos(h)` and `E += s sin(h)`. Rotate the GNSS anchor's radius vector by `hypot(N,E)/R` in the local tangent direction, using the navigation module's mean Earth radius. The implementation handles the date line and exact poles without dividing by cosine latitude. A valid coordinate at a pole does not validate a magnetic course there.

### Uncertainty and guidance

For a propagated step, first-order radial mean-square error uses the covariance trace

~~~text
V += σ_stride² + (s × σ_heading)² + [s × (1 − q)]²
model radius = initial + √V + missing + 0.22 × sampled distance + 0.04 × seconds since anchor
~~~

Heading spread is 12° with gyro assistance or 22° with magnetic heading alone, converted to radians. The linear distance term allows for coherent scale and heading bias that independent step variances would understate. The time term allows for drift between detected steps. A step without reliable direction contributes its full length plus stride spread to `missing`. Missing motion or a late host tick adds a 2.4 m/s walking allowance. Lost alignment adds a 0.3 m/s allowance while samples continue. All additions are in metres.

The initial term uses a receiver-supplied accuracy with a 2 m floor. GGA-only records use a **12 m model prior** and remain ineligible for an actionable estimated bearing. The default **35 m** suspension threshold is an engineering choice for a short pedestrian outage. Together with the requirement that the target be more than twice the current model radius away, it disallows a direct bearing to a target inside 70 m when the model reaches that limit. The threshold is adjustable from 5 to 200 m. These figures are model estimates with **no validated statistical coverage**. Device damage, undetected bias, a vehicle or an unusual gait can exceed the allowances.

| State | Behaviour |
|---|---|
| GNSS_ACTIVE | Accepted live fix, original navigation rules, eligible walking windows. |
| GNSS_DEGRADED | Invalid input immediately gates the live fix. A silent 1 Hz receiver becomes degraded after 1.5 s. |
| GHOST_ACTIVE | At least 2.5 s since the last accepted fix, a propagated estimate, fresh aligned heading and radius below the limit. A destination, reported anchor accuracy and target separation determine bearing eligibility. |
| GHOST_DEGRADED | Motion available or prior estimate retained, but the prerequisites for directed propagation or guidance are missing. |
| POSITION_UNAVAILABLE | Startup, missing motion with no estimate, or radius at/above limit. The last trusted fix and available estimated evidence stay visible. |
| GNSS_REACQUIRING | Three distinct, progressing fixes over at least 1.5 s are required, with adjacent samples no more than 2.5 s apart. A failed candidate restarts qualification. Navigation guidance is held. |

Position quality includes the existing coordinate, source, freshness and GGA checks, plus maximum HDOP 2.5, age 2.5 s and reported accuracy at most 20 m. A new position must be reachable from the last trusted anchor at 3 m/s plus both error terms. Returning candidates must also agree with one another and, when a reconstruction exists, lie within twice its model radius plus the receiver error term. On acceptance, the engine records the great-circle residual, commits the correction in one transition, and starts a fresh calibration window. A missing estimate yields an unknown residual. The correction measures disagreement with the receiver, which can itself have error.

## Incident evidence and persistence

The consented Journey recorder accepts a typed `ghost` observation. Its payload distinguishes state transitions, loss, sensor health, guidance suspension, model-radius bands, estimated coordinates and correction. Estimates carry source `PDR` and are sampled at most once per five seconds. Correction preserves both endpoints and the measured residual. The dashboard validates the event schema and hash chain, lists PDR evidence in the timeline and uses only original position records for the GNSS trail. The recorder preferentially sheds GHOST telemetry before displacing pre-existing journey evidence and retains its loss accounting.

Only bounded stride history persists across restarts, in a separate SQLite file next to the waypoint store. The waypoint directory identifies the walking profile, so separate users need separate directories. A background writer coalesces pending updates and uses a FULL-synchronous transaction with a history comparison to detect competing writers. Corrupt or unrecognised records leave the default stride available and produce a diagnostic. Live positions, alignment, sample timestamps and unfinished steps are never restored. After unexpected termination the existing read-only recovery/export path preserves committed evidence, and a new session must acquire GNSS again. Queued records can be lost at power failure.

## Simulation and measured host cost

The training walk uses seed 31415, a different heading, carry angle, stride profile and noise sequence from the evaluation walk (seed 927). Seven training windows yielded a 0.8955 m median stride. Evaluation freezes that stride. During an independent 85 s GNSS prefix, both PDR methods learn the new carry offset. The fixed baseline uses the same detector, attitude, carry logic and noisy fixes with a 0.72 m stride. The last-fix baseline holds the final noisy GNSS point. Each duration uses a prefix of the same held-out turning route, with varying cadence and stride. These four durations are **not four independent trials**.

Each metric triplet is **endpoint error in metres / trajectory RMSE in metres / endpoint error as a percentage of actual distance walked**. RMSE includes every 25 Hz outage instant. Accuracy scoring continues after guidance suspension to measure reconstruction as evidence.

| Outage | Walked | Last fix | Fixed stride | Adaptive AUPPR |
|---|---:|---:|---:|---:|
| 30 s | 41.81 m | 41.11 / 23.46 / 98.32% | 6.18 / 3.70 / 14.79% | 2.34 / 1.18 / 5.59% |
| 60 s | 88.29 m | 87.49 / 49.23 / 99.09% | 13.06 / 7.42 / 14.80% | 5.13 / 2.82 / 5.81% |
| 120 s | 175.00 m | 138.52 / 89.77 / 79.15% | 22.91 / 14.06 / 13.09% | 6.65 / 4.78 / 3.80% |
| 300 s | 446.22 m | 354.14 / 203.93 / 79.37% | 61.86 / 34.25 / 13.86% | 13.95 / 9.36 / 3.13% |

| Outage | Detected / true steps | Count error | Delay to GHOST_ACTIVE | Time in GHOST_ACTIVE | Final model radius |
|---|---:|---:|---:|---:|---:|
| 30 s | 50 / 49 | +1 | 2.52 s | 27.52 s | 14.44 m |
| 60 s | 105 / 104 | +1 | 2.52 s | 57.52 s | 27.10 m |
| 120 s | 203 / 202 | +1 | 2.52 s | 77.28 s | 49.60 m |
| 300 s | 513 / 513 | 0 | 2.52 s | 77.28 s | 119.53 m |

On macOS 26.6.2 arm64 with Python 3.12.13, the estimator averaged 8.51–8.95 µs per sample across those runs. A separate pass through the actual local FIFO, JSON decoder, estimator and calibration scheduling measured 15.11 µs mean, 17.50 µs p95 and 89.58 µs maximum per tick. The sensor producer runs outside the timed interval. A separate allocation trace measured 4,224 bytes retained and 5,352 peak for the warmed estimator, or 16,328 retained and 25,001 peak for the host FIFO runtime. These are Python allocations and host timings. Process RSS, native SQLite allocations, target power consumption, board scheduling and physical driver cost require separate measurement. The simulator uses smooth synthetic turns and independent sensor noise. Field errors, sustained magnetic biases and human carry patterns can differ substantially.

## Verification and implementation record

The pre-change discovery suite passed 97 tests. Final discovery passed 118 tests, including 21 GHOST tests. Coverage includes walking at different rates and strides, tilted and free-hand carry, stationarity, weak or missing sensors, interference, geographic limits, outage transitions, rejected jumps, receiver accuracy pairing, held-out baselines, physical-source isolation, native 320 × 240 layout bounds, storage conflicts, corruption and abrupt process exit. The tests verify that restart requires new GNSS and that original evidence bytes survive recovery.

The app, navigation and places built-in suites passed 115/115, 47/47 and 31/31 assertions respectively. Four Wokwi receiver/bridge checks passed, including display bounds and watchdog recovery. The browser compass regression passed. The full Stage 13 trek ran local inference, recovered the abruptly interrupted journey and opened both its ordinary route and the synthetic GHOST export in offline Chrome. The browser verified that PDR observations remained outside the GNSS track.

| Files | Work in this session |
|---|---|
| `ghost_mode.py` (new) | Gait, heading, course calibration, dead reckoning, position quality, uncertainty and state transitions. |
| `ghost_runtime.py` (new) | Bounded local ingress, application/recorder binding and transactional stride history. |
| `hardware_sensors.py` | Same-epoch u-blox accuracy supplement to the existing GGA parser. |
| `app.py`, `unoq_app.py`, `handheld.py` | Live host wiring, verified-position gate, compass binding, Maps warnings and Device diagnostics. |
| `journey.py`, `rescue.html` | Recorder queue priority and schema-validated, source-labelled evidence review. |
| `benchmark_ghost.py`, `test_ghost_mode.py` (new), `test_rescue.mjs` | Reproducible benchmarks, demo/export, fault tests and offline browser regression. |
| `README.md`, `GHOST_MODE_IMPLEMENTATION_REPORT.md` (new report) | Project usage, session entry, implementation findings and physical validation procedure. |

## Hardware validation procedure and remaining work

1. Inventory the exact UNO Q revision, GNSS firmware/datum/output, compass IC and driver. Record available measurement axes, units, timestamp source and measured rate. If acceleration is absent, validate the GNSS-only outage presentation and leave physical PDR unavailable. No hardware purchase is assumed.
2. On any build already exposing suitable motion, verify the force sign at rest, six orientations, gyro axis signs through known rotations, magnetic calibration and local declination. Test the board with its own display, battery and power circuits active. Use the FIFO only after confirming a common body frame and acquisition clock. Verify a regrip deasserts fixed carry.
3. Use a measured, low-risk course with independent position markers and an observer. Separate training walks from evaluation walks and participants. Include stationary holds, deliberate hand shaking, very slow walking, different speeds, changes of carry, multiple turns, magnetic disturbance and dropout. Count actual steps independently. Mask GNSS **only for the estimator**, retaining independent ground truth.
4. Repeat the four durations, withhold implausible returning fixes and restore valid fixes. Measure endpoint error, time-matched RMSE, false and missed steps, transition latency, eligibility time and empirical coverage of the model radius for each carry mode. Log failures as well as successes before setting field thresholds.
5. Run the display and recorder with inference both idle and active. Measure on-board CPU, RSS, frame latency, FIFO backlog, eMMC sync time and watchdog behaviour. Inspect explicit consent, queue loss reporting and corrections in the recovered dashboard. Test interrupted power on disposable storage under the project's target test procedure. Reboot after moving the unpowered device and verify live continuity stays invalid.
6. Verify the actual TFT/touch controller and STM32 display implementation separately. The earlier transport scaffold still requires physical integration. The outstanding field work is sensor availability, calibration, carry observability, target performance, real power-loss behaviour and uncertainty validation.
