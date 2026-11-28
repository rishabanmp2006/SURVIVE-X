# SURVIVE-X — Tools, Benchmarks & Utilities

This directory contains standalone diagnostics, benchmark suites, data compilation scripts, and offline web inspection utilities.

---

## 1. Directory Structure

```
tools/
├── benchmarks/              # Performance, latency & resource benchmark suites
│   ├── benchmark.py         # 4-phase LLM benchmark (threads, context, 18 scenarios)
│   ├── benchmark_ghost.py   # Synthetic PDR dead-reckoning trajectory simulator
│   ├── benchmark_journey.py # Event journal throughput & SQLite stress tester
│   ├── benchmark_world.py   # GeoNames gazetteer latency & memory benchmark
│   └── results.json         # Archived benchmark metrics & scenario outputs
├── data/                    # Data ingestion & preparation scripts
│   └── import_places.py     # Bounded OSM extraction and SQLite R-Tree compiler
└── web/                     # Offline browser inspection & sensor bridge interfaces
    ├── phone_share.html     # Zero-install phone GNSS & compass web bridge
    └── rescue.html          # Offline Chrome rescue inspector & forensic ledger review
```

---

## 2. Root Hardware Diagnostics

In addition to the utilities in `tools/`, core production hardware diagnostics reside at the repository root for streamlined target deployment:

### `diag_compass_60s.py`
Executes an automated 60-second live magnetic sensor telemetry audit over the Arduino Router Bridge RPC:
- Samples raw 3-axis magnetic vectors from the QMC5883P.
- Computes effective sampling frequency (measured at **13.01 Hz** in Stage 5.4.1 / 5.5.3).
- Monitors for I2C communication errors, register saturation, and bus reconnect events (0 errors physically verified).
- Validates fresh sample counters and ensures stale repeated vectors are rejected.

```bash
python diag_compass_60s.py
```

### `diag_graphical_frame.py`
Audits the graphical RPC pipeline between the host application and STM32 display driver:
- Measures round-trip latency for `HELLO`, `FULL` frame (measured at 2,471.4 ms), and `DELTA` frame (measured at 175.5 ms).
- Simulates high-rate user input during active display transmission.
- Verifies transient `ERR:BUSY` recovery and fragment pacing.

```bash
python diag_graphical_frame.py
```

### `touch_calibration.py`
Interactive 5-point affine touchscreen calibration utility:
- Displays 5 crosshair targets on the 320×240 TFT (4 corners with 20px inset, plus screen center).
- Computes optimal 6-parameter affine transformation matrix ($x_{screen} = A \cdot u + B \cdot v + C$, $y_{screen} = D \cdot u + E \cdot v + F$) using least-squares optimization.
- Validates Root Mean Square Error (physically verified **RMSE = 5.94 pixels** in Stage 6.1.2) and rejects collinear or erratic touch points.
- Saves calibration parameters to `touch_cal.json`.

```bash
python touch_calibration.py
```

---

## 3. Benchmark Suites

### LLM Benchmark (`tools/benchmarks/benchmark.py`)
Profiles the Qwen3.5-0.8B Q4_K_M model on ARM64 Linux across 4 phases:
- Thread scaling (2 vs. 4 threads) and context length (512 vs. 1024 vs. 2048).
- Evaluation across 18 emergency survival scenarios (hypothermia, water purification, signaling, fracture splinting, orientation).
- Output recorded to `tools/benchmarks/results.json`.

```bash
python tools/benchmarks/benchmark.py --model models/Qwen3.5-0.8B-Q4_K_M.gguf
```

### GHOST Dead-Reckoning Benchmark (`tools/benchmarks/benchmark_ghost.py`)
Validates pedestrian dead reckoning without live GPS:
- Synthesizes complex walking trajectories with turns, stops, and heading noise.
- Validates step detection filters, Weinberg stride estimation, and consensus recovery.

```bash
python tools/benchmarks/benchmark_ghost.py
```

---

## 4. Offline Web Utilities

- **`tools/web/rescue.html`**: A single-file, zero-dependency offline HTML/JS web application that can be opened in any modern browser without network connectivity. Allows rescue teams to ingest exported `.json` incident journals, verify SHA-256 cryptographic hashes, view route maps, inspect sensor timelines, and analyze operator actions.
- **`tools/web/phone_share.html`**: Hosted locally on the UNO Q Wi-Fi hotspot (`192.168.8.1:8000`). Smartphones connecting to the hotspot can share high-precision mobile GNSS and compass readings with the SURVIVE-X unit without installing any mobile app.
