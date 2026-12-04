# Stage 6.6.2 touchscreen verification

The native replay compiles the checkout's sampler and baseline 1b2f1c0 against the same synthetic ADC, clock, display and transport. Run `.venv/bin/python tools/benchmarks/touch_sampler_replay.py` on the development Mac. Its 200 contacts span 8–32 ms at different polling phases with periodic single-conversion spikes. Baseline/candidate single down-up pairs were 195/200 and 200/200, feedback rings 133 and 200, duplicate pairs zero in both, P95 onset-to-ring 18.493 and 6.070 ms, and P95 down-position error 60 and 0 pixels. Timing excludes real SPI, RouterBridge, panel refresh and Linux scheduling.

## Incremental deployment

For an already calibrated, systemd-managed UNO Q running 1b2f1c0, select its ADB serial. These commands use the installed service working directory and the software-SPI default. The MCU build uses the board's existing Arduino CLI, libraries and internal upload port. Run during a maintenance window.

```sh
cd ~/SURVIVE-X-QWEN-OPT
: "${SERIAL:?Set the UNO Q ADB serial}"
set -e
stage=$(adb -s "$SERIAL" shell 'mktemp -d /tmp/sx662.XXXXXX' | tr -d '\r')
git archive --format=tar HEAD -- handheld.py touch_calibration.py unoq_app.py unoq_bridge.py unoq_sketch tools/benchmarks/touch_stage662.py deploy/unoq/NAVIGATION_MANIFEST.json > "$TMPDIR/sx662.tar"
adb -s "$SERIAL" push "$TMPDIR/sx662.tar" "$stage/"
adb -s "$SERIAL" shell "cd '$stage' && tar xf sx662.tar && arduino-cli compile -b arduino:zephyr:unoq --libraries ~/.arduino-custom/libraries --output-dir '$stage/build' unoq_sketch"
adb -s "$SERIAL" shell "cd '$stage' && sudo systemctl stop survivex.service && arduino-cli upload -p /dev/ttyHS1 -b arduino:zephyr:unoq --input-dir '$stage/build' unoq_sketch"
adb -s "$SERIAL" shell "set -eu; cd \"\$(systemctl show survivex.service -p WorkingDirectory --value)\"; test -f unoq_app.py; for f in handheld.py touch_calibration.py unoq_app.py unoq_bridge.py unoq_sketch/unoq_sketch.ino tools/benchmarks/touch_stage662.py; do sudo install -D -m 644 '$stage'/\$f \$f; done; if test -f deploy/unoq/NAVIGATION_MANIFEST.json; then sudo install -m 644 '$stage'/deploy/unoq/NAVIGATION_MANIFEST.json deploy/unoq/; fi; sudo systemctl start survivex.service; systemctl is-active survivex.service"
```

## Physical acceptance

Run a single graphical app using the installation's usual arguments, including its existing `--touch-calibration` profile. Stop the service before launching the foreground instance. Append `--touch-benchmark /tmp/sx662.jsonl`. For the FULL-load pass also append `--touch-benchmark-full`. From another UNO Q shell in the application directory, open the lowercase search keyboard on the TFT and run the following command. Tap the specified centre exactly once per prompt. Enter confirms the independently attempted trial even when the device missed it.

```sh
.venv/bin/python tools/benchmarks/touch_stage662.py /tmp/sx662.jsonl 33 119 --command '["char","a"]' --trials 100
```

Repeat with the adjacent S key at (64,119), and test edge keys such as Q at (18,74) and P at (297,74). Use a stylus and a physical reference mark for positioning. Run ordinary typing with DELTA updates, forced FULL updates, and a reachable stable control while AI generation is active. Check per-trial frame mode, busy and AI state in the trace. Check rapid alternating keys, a held delete followed by release, a drag off delete, and a tap spanning a screen transition. Restore the service after exiting the foreground app.

Compare per-load recognition (≥99%), duplicates, median positioning error (≤5 px), sample rate (150–200 Hz), lifetime maximum sample gap and P95 action time (≤100 ms). The host bound starts at the first accepted MCU ADC sample and includes finger dwell. The diagnostic RTT contributes uncertainty. Record independent high-speed video or a synchronized contact trigger and photodiode for actual contact-to-visible latency (P95 ≤30 ms). The local software timestamp ends when the ring draw returns. Report the number of matched latency trials alongside percentiles and missed taps.
