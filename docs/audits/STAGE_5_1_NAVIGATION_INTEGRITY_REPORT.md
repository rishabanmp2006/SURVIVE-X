# Stage 5.1 navigation integrity report

**Verdict: FAIL.** This work has not reached physical deployment readiness. The fixes below are partial. The Android APK and source were left as found, including the existing build. No device was flashed or deployed.

## Findings and changes

The prior host assigned the physical NMEA reader and wireless receiver the same parser and GNSS state. Either reader could clear the other reader's fix. `sensor_sources.py` supplies separate `LiveSensors` instances and selects a fresh physical fix before a wireless fix. `unoq_app.py` connects each receiver to its own instance. Source diagnostics expose the selected source, generation and each parser's state. A stale source is excluded using both wall and monotonic age.

`ghost_runtime.py` clears the live reconstruction when the selected physical source changes to wireless or vice versa. It preserves the stride history. Loss and recovery of the same source leave the existing outage behaviour intact. The reset requires new fixes and prevents an old source anchor from being used to learn displacement across the switch.

`wireless_gnss.py` distinguishes a configured gateway from a discovered address. A beacon updates the latter while disconnected. A new authenticated connection resets its wireless fix epoch and status. Manual gateway configuration continues to take precedence.

`unoq_app.py --navigation-only` makes model and llama-server arguments optional. The existing regional places database is still required and the rest of the UI is instantiated. The local preflight succeeded with `places.db`; a target startup and interaction test remains outstanding.

The current sketch emits an uncalibrated compass heading that the host rejects. Its register map also conflicts with the QMC5883P datasheet. QST specifies chip ID at 0x00, X/Y/Z starting at 0x01, status at 0x09 and control at 0x0A and 0x0B. The current sketch uses 0x0D for identification, writes 0x09 as control and reads data starting at 0x00. A chip-ID observation at 0x0D is insufficient to establish correct register operation. The firmware has not been changed or tested. [QST QMC5883P datasheet](https://www.qstcorp.com/upload/pdf/202512/13-52-19%20QMC5883P%20Datasheet%20Rev.E.pdf)

## Verification

Before changes, the local sandbox discovery run reported 140 tests with two errors because its loopback sockets could not bind. After changes, the complete discovery run with permitted local socket access passed **143 tests in 10.553 s**, including three source-selection tests and the existing TCP loopback tests. The two runs used different socket permissions, so the difference is not a comparable before/after failure rate. `deploy/unoq/check_assets.py` passed its available asset checks and reported the absent local model. `unoq_app.py --navigation-only --database places.db --waypoints /tmp/sx51-wp.json --check` passed locally.

ADB is installed on the Mac. `adb devices` returned an empty device list. No target transport, target dependencies, device timing or hardware operation was verified during this work.

## Files changed

- `sensor_sources.py` adds isolated source stores and selection.
- `unoq_app.py` uses those stores and adds navigation-only preflight.
- `ghost_runtime.py` resets reconstruction on source changes.
- `wireless_gnss.py` updates discovered endpoints and resets connection-session state.
- `test_sensor_sources.py` covers source disconnects, selection and freshness.
- This report records the incomplete state.

## Outstanding work

The Router Bridge compass schema, raw XYZ collection, calibration and persistence remain unimplemented. The identified firmware register mismatch requires a corrected driver and physical validation. Raw versus reconstructed NMEA provenance, duplicate subsecond epochs, altitude provenance and accuracy-derived HDOP remain unresolved. Android connection arbitration, bounded session-specific queue ownership and additional simultaneous/reconnect tests remain unverified. The source-selection layer is wired into the UNO Q launcher, while other users of `LiveSensors` keep their existing behaviour. Source health diagnostics currently show parser state and selected source, and need an explicit connection/freshness status per source.

The navigation-only entry point still depends on a places database and does not provide a standalone diagnostic CLI, deployment manifest, verified target dependencies or a tested target transfer procedure. It has not been tested without the model while navigating through the complete TFT pipeline. Authentication uses a shared plaintext token over the local network and discovery is unauthenticated, so it requires a trusted LAN.

## Deployment and rollback

No transfer commands are asserted as verified because ADB detected no connected target. Do not deploy this partial build as a completed Stage 5.1 repair. Once a target appears in `adb devices`, its shell, writable destination and Router Bridge installation still need verification before preparing an explicit file manifest. No firmware flashing is authorized by this task.

Rollback consists of retaining the existing target installation. No target changes were made. Local modifications are uncommitted and overlap pre-existing user changes, so do not reset the repository wholesale.

## Physical checks still required

After the outstanding repairs and software tests, verify raw QMC5883P chip ID, register configuration, data-ready and overflow status, XYZ axes and calibrated heading on the actual board. Independently test wireless and physical receiver loss and recovery, source changes, GNSS-only outage handling, target memory and TFT guidance. Verify an accelerometer before enabling physical PDR. Keep all synthetic motion labelled as simulation.
