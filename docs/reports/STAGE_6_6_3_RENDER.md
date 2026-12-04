# Stage 6.6.3 rendering

## Mac results

Twenty repeats per navigation sequence compared e98e50c with the candidate. Times below are P95 wall time in milliseconds from starting the real host encoder to the last fragment accepted by an immediate-response RouterBridge stand-in. They include host pacing. They exclude the physical router, TFT and scanout. Bytes and fragment calls are medians.

| Workload | Baseline ms | Updated ms | Bytes before → after | RPC calls before → after |
|---|---:|---:|---:|---:|
| Home FULL | 26.769 | 0.326 | 5,027 → 5,027 | 76 → 76 |
| Unchanged home | 3.768 | 0.111 | 0 → 0 | 0 → 0 |
| Home to navigation | 15.663 | 0.192 | 2,848 → 2,848 | 43 → 43 |
| Compass view update | 6.394 | 0.112 | 673 → 512 | 10 → 8 |
| Keyboard FULL | 26.045 | 0.278 | 4,649 → 4,649 | 70 → 70 |
| Typing update | 7.461 | 0.169 | 761.5 → 671.5 | 11 → 10 |
| Conversation polling during live inference | 5.479 | 0.352 | 0 → 0 | 0 → 0 |

Both runs delivered all 160 synthetic keypresses through the real calibrated touchraw callback and host hit-testing. P95 callback-to-action was 0.213 → 0.024 ms. Both samplers registered 200/200 synthetic contacts with 200 feedback rings, zero duplicates and 6.07 ms P95 simulated onset to ring.

The existing Qwen GGUF and llama-server generated one answer per version on the Mac. Both produced seven visible updates during inference, at 2.52 → 3.08 updates/s. Most conversation polls sent zero bytes. The maximum gap in a synthetic 50 Hz host sensor-service loop was 24.915 → 25.058 ms. Peak host Python RSS was 50.66 MiB in both runs. These figures exclude the llama-server process. Physical compass sample gaps and animation FPS require the UNO Q.

## Device-side findings

The installed Adafruit Zephyr path submits two single-byte SPI transfers per RGB565 pixel. With the UNO Q core, each invokes spi_transceive. The candidate submits one contiguous big-endian buffer per row and keeps canvas memory separate from the receive buffer. A native test exercised the firmware helper with a receiver that overwrote the transfer buffer. A FULL frame takes 240 row calls for 153,600 pixel bytes, down from 153,600 single-byte calls identified in the baseline driver. These counts exclude address commands. Moving compass frames update the 69 × 69 needle area instead of 81 × 81. The 32 ms scheduler targets 31.25 FPS and clamps the last angle step to avoid overshoot.

FULL frames and opaque DELTA regions are composed in the existing 16-row canvas before transfer. Touch, buttons and compass get a service opportunity after each band. The host removes occluded fills, clips changed glyph runs and skips serialization of unchanged frames. Transport retains bounded BUSY retries. A full work queue retains the latest dirty state. The MCU decodes incoming payloads into bounded command pools and checks the completed frame and CRC before painting. Display updates still proceed in bands, so optical tearing remains a physical acceptance item.

| Touch SPI | Flash before → after | Global RAM before → after |
|---|---:|---:|
| Software | 187,412 → 183,196 B | 113,516 → 92,072 B |
| Hardware | 187,276 → 183,068 B | 113,456 → 92,012 B |

## Reproduction

From the repository root, run the two host workloads sequentially. The temporary baseline imports the two changed baseline Python modules alongside the common application and model.

```sh
baseline=$(mktemp -d)
git archive e98e50c -- wokwi unoq_bridge.py | tar -x -C "$baseline"
SX_RENDER_BASELINE="$baseline" .venv/bin/python tools/benchmarks/render_stage663.py --live-ai
.venv/bin/python tools/benchmarks/render_stage663.py --live-ai
.venv/bin/python tools/benchmarks/touch_sampler_replay.py --baseline e98e50c
.venv/bin/python -m unittest discover -s tests
```

## Incremental deployment

For an installed e98e50c systemd service on the software-SPI UNO Q, run these commands from the Mac repository. Select the connected board through its ADB serial. The build uses the board's installed toolchain and internal MCU upload port.

```sh
cd ~/SURVIVE-X-QWEN-OPT
: "${SERIAL:?Set the UNO Q ADB serial}"
set -e
stage=$(adb -s "$SERIAL" shell 'mktemp -d /tmp/sx663.XXXXXX' | tr -d '\r')
archive=$(mktemp)
git archive --format=tar HEAD -- unoq_bridge.py wokwi/display_adapter.py unoq_sketch deploy/unoq/NAVIGATION_MANIFEST.json > "$archive"
adb -s "$SERIAL" push "$archive" "$stage/update.tar"
adb -s "$SERIAL" shell "cd '$stage' && tar xf update.tar && arduino-cli compile -b arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries --output-dir '$stage/build' unoq_sketch"
adb -s "$SERIAL" shell "cd '$stage' && sudo systemctl stop survivex.service && arduino-cli upload -p /dev/ttyHS1 -b arduino:zephyr:unoq --input-dir '$stage/build' unoq_sketch"
adb -s "$SERIAL" shell "set -eu; cd \"\$(systemctl show survivex.service -p WorkingDirectory --value)\"; test -f unoq_app.py; for f in unoq_bridge.py wokwi/display_adapter.py unoq_sketch/unoq_sketch.ino unoq_sketch/dial_motion.h unoq_sketch/tft_transfer.h; do sudo install -D -m 644 '$stage'/\$f \$f; done; if test -f deploy/unoq/NAVIGATION_MANIFEST.json; then sudo install -m 644 '$stage'/deploy/unoq/NAVIGATION_MANIFEST.json deploy/unoq/; fi; sudo systemctl start survivex.service; systemctl is-active survivex.service"
```

For physical acceptance, run the Stage 6.6.2 operator-counted trials under ordinary DELTA updates, forced FULL rendering and AI generation. Compare the same scenarios with e98e50c. Use sx_mag_telemetry for render_max_ms, mag_gap_max_ms and dial_frames, and sx_touch_diag for sampling gaps. Count dial frames over an interval of continuous motion. Film menu changes, scrolling, typing and 359°/0° crossings to measure contact-to-visible response, partial-frame wiping and tearing. Instrumented render time and optical response measure different parts of the pipeline.
