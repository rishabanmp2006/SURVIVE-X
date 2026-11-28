# Stage 6.1 operator notes

The Linux UI produces ordered primitives. The encoder compares them with the acknowledged baseline, bundles them and sends indexed fragments via Router Bridge. Previously, the MCU painted each draw record immediately. A full-frame background therefore reached the TFT several RPCs before the arrow and labels. The final CRC could reject pixels that were already visible. Small text changes crossing a bordered rectangle could also force a full update. One timestamp for an entire long transaction could make fresh compass measurements fail the host's transport-age check.

The MCU now stages up to 128 × 161 bytes and paints after CRC verification. A full update composites 16 rows at a time before writing them to the TFT. The previous screen stays visible in the remaining rows. A screen transition can still span multiple panel scans. Delta updates clip filled and bordered rectangles. An arrow-only update transmits one dial primitive. The existing sequencing, baseline acknowledgement, fragment retry and resync protocols carry the new primitive. Install the host and firmware as a pair.

The navigation solver supplies the target. The MCU moves toward it along the shorter arc at intervals of 40 ms while the angle changes. The host renews the target using its GNSS and compass freshness limits and a one-second maximum lease. An expired lease clears the pointer. Receiver-age checks still gate steering. The MCU polls the compass between full-frame bands, and the host timestamps outgoing draw records individually. Compass electrical faults and the frequency of refresh-related arrow loss on this board remain unconfirmed.

The band and dial allocate 10,240 and 13,122 bytes respectively on the heap. Frame staging uses static storage. Measured stack high-water, free heap during a full repaint and physical frame rate require board measurements. The graphical launch option below logs maximum render time, maximum magnetic sample gap during sampling, host compass mailbox replacements and maximum input queue delay. Input queue delay excludes physical switch travel, SPI and panel refresh.

## Touch wiring and calibration (Stage 6.1 & Stage 6.1.1 Selectable Software SPI)

Identify the touch IC marking or the module schematic first. ILI9341 identifies the LCD controller only. This driver supports an **XPT2046 SPI resistive panel** with separately accessible touch select.

### Stage 6.1.1 Temporary Demo Wiring (Dedicated Software SPI Backend — Default)
For the upcoming demonstration, existing TFT SPI connections cannot be shared due to physical header/jumper wiring constraints. The firmware defaults to a dedicated non-blocking Software SPI backend (`TOUCH_USE_SOFT_SPI = 1`):

| Confirmed XPT2046 Signal | Dedicated UNO Q Pin | Port / Function | Wiring State / Note |
|---|---|---|---|
| **T_CS** | **D6** | Digital Output | Dedicated Chip Select (Active LOW) |
| **T_CLK** | **D7** | Digital Output | Dedicated Bit-Banged Clock (Mode 0, idle LOW) |
| **T_DIN** (MOSI) | **A2** | Digital Output | Controller Data In (Host -> XPT2046) |
| **T_DO** (MISO) | **A3** | Digital Input | Controller Data Out (XPT2046 -> Host) |
| **T_IRQ** | — | Unconnected | Leave open; pressure polling retained |
| **VCC / GND** | 3.3 V / GND | Power | Strictly 3.3 V logic and common ground |

### Future Perfboard Wiring (Shared Hardware SPI Backend — Optional)
For future permanent perfboard assembly, set `TOUCH_USE_SOFT_SPI = 0` (or build with `-DTOUCH_USE_SOFT_SPI=0`) to reuse the shared hardware SPI bus:

| Confirmed XPT2046 Signal | Shared UNO Q Pin | Port / Function |
|---|---|---|
| T_CLK | D13 / PB13 | Shared Hardware SCK |
| T_DIN | D11 / PB15 | Shared Hardware MOSI |
| T_DO | D12 / PB14 | Shared Hardware MISO |
| T_CS | D6 | Dedicated touch select (Active LOW) |
| T_IRQ | — | Leave open; pressure is polled |
| VCC / GND | 3.3 V / GND | Common 3.3 V and GND |

### Preserved Subsystems & Pin Map
- **TFT Display:** D10 (CS), D9 (DC), D8 (RST), D13 (SCK), D11 (MOSI). Hardware SPI preserved with zero bus contention.
- **Joystick:** A0 (X-axis ADC), A1 (Y-axis ADC), D4 (Select click).
- **Rotary Encoder:** D2 (Push / Cancel), D3 (CLK / Phase A), D5 (DT / Phase B).
- **Compass:** Dedicated I2C SDA / SCL header (3.3 V, 100 kHz, Address 0x2C).
- **Timing & CPU Budget:** Software SPI bit-banging runs at ~500 kHz (1 µs half-period), completing a 3-axis transaction in ~144 µs every 25 ms (~0.58% CPU load). Compass polling and 16-row TFT band rendering remain completely unblocked.

Calibration fits the raw axes directly to the three corners in displayed landscape orientation, including swapped or inverted axes. The graphical runtime enables touch only with an explicit profile. The calibration utility intentionally activates raw sampling. It requires the target Python environment containing arduino.router_bridge.

## Paired deployment and rollback

Run these commands from this repository. Set SERIAL and PORT to the corresponding UNO Q entries from the first two commands. Stop the foreground graphical application before upload. Use the existing operational deployment and the exact previously working integrated sketch for rollback. If the sketch on the board differs from the source at HEAD, substitute its known-good source before compiling the rollback image.

```sh
adb devices
arduino-cli board list
: "${SERIAL:?set UNO Q ADB serial}" "${PORT:?set UNO Q Arduino upload port}"
backup=$(mktemp -d)
mkdir -p "$backup/unoq_sketch" "$backup/old" "$backup/new"
git show HEAD:unoq_sketch/unoq_sketch.ino > "$backup/unoq_sketch/unoq_sketch.ino"
arduino-cli compile -b arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries --output-dir "$backup/old" "$backup/unoq_sketch"
arduino-cli compile -b arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries --output-dir "$backup/new" unoq_sketch
root=/home/arduino/SURVIVE-X
adb -s "$SERIAL" exec-out "cd $root && tar cf - app.py unoq_app.py unoq_bridge.py wokwi/display_adapter.py" > "$backup/host.tar"
tar tf "$backup/host.tar"
arduino-cli upload -p "$PORT" -b arduino:zephyr:unoq --input-dir "$backup/new" unoq_sketch
for f in app.py unoq_app.py unoq_bridge.py wokwi/display_adapter.py touch_calibration.py; do
  adb -s "$SERIAL" push "$f" "$root/$f" || break
done
adb -s "$SERIAL" shell
```

On the board, use the same Python environment and compass profile as the working navigation deployment. Run calibration only after confirming and connecting an XPT2046.

```sh
cd /home/arduino/SURVIVE-X
.venv/bin/python3 touch_calibration.py touch-landscape.json
.venv/bin/python3 unoq_app.py --navigation-only --waypoints waypoints.json --compass-calibration compass_cal.json --touch-calibration touch-landscape.json --ui-metrics
```

For initial TFT-only checks omit the touch option. For steering add the existing verified local declination. For the AI check use the existing model and llama-server launch arguments in place of --navigation-only. To roll back, stop the new process, return to the original host shell and run:

```sh
adb -s "$SERIAL" push "$backup/host.tar" /tmp/survivex-ui-rollback.tar
adb -s "$SERIAL" shell "cd $root && tar xf /tmp/survivex-ui-rollback.tar"
arduino-cli upload -p "$PORT" -b arduino:zephyr:unoq --input-dir "$backup/old" "$backup/unoq_sketch"
```

Restart the previous launch command. Keep the backup until physical acceptance.

## Physical acceptance

1. Record navigation, search typing and rapid option changes on camera. Look for blank frames, residual text, tearing and incorrect hit targets. Count distinct pointer positions per second during a slow turn through north. The design target is 20–30 FPS.
2. Rotate through north in both directions with valid GNSS, a calibrated compass, verified declination and a real destination. Remove GNSS, then separately disconnect the compass and stop the host. Check the pointer disappears and resumes only after the respective inputs recover.
3. Compare compass gaps, errors, recovery count and render latency before and during full repaints. Repeat during a long AI generation while navigating and operating the encoder. Check GNSS source and age. Log any I2C fault separately.
4. Tap all corners and the centre, both keyboards, tabs and list rows. Scroll, alternate with joystick and encoder, hold a tap during a screen change and check for unintended activation. Restart and verify calibration persistence.
5. Interrupt a graphical transaction, then reconnect. Verify resync restores a complete screen, fresh compass data and input. Measure physical tap-to-visible latency using video. Record the installed controller marking and firmware version alongside results.

## Validation results

The final Python discovery run passed 198 tests in 12.192 seconds. Five Stage 6.1 tests cover clipped button redraw, duplicate suppression, arrow-only updates, calibration rotation, collapsed calibration geometry, the firmware's compiled shortest-arc and expiration calculations, and interleaved touch, control and compass events while the graphical link is busy. Existing UI and AI tests exercise asynchronous generation with test workers. Timing under native Qwen inference on the UNO Q remains a physical acceptance item.

The native profile 3 receiver checks passed for FULL, DELTA, checksum rejection, missing base or chunk, timeout and recovery. In its keyboard fixture, the initial FULL used 5,531 serialized bytes, a highlight DELTA used 675, and a character DELTA used 450. These are protocol measurements on the test host.

The final UNO Q build used 161,536 bytes of flash and 90,656 bytes of static RAM. The linker reports 171,488 bytes remaining before runtime allocations. Subtracting the two graphics canvas payloads leaves 148,126 bytes before other heap allocations and stack use. No board was flashed during validation.
