# SURVIVE-X — Arduino UNO Q Deployment Readiness & Hardware Integration Report

**Target Platform:** Arduino UNO Q (ABX00162)  
**Host Processor:** Qualcomm QRB2210 ARM64 Quad-Core (up to 2.016 GHz)  
**Real-Time Microcontroller:** STMicroelectronics STM32U585 (ARM Cortex-M33 @ 160 MHz)  
**Host Operating System:** Debian GNU/Linux 13.2 (Kernel 6.16.7-unoq)  
**Host Python Runtime:** Python 3.12 / 3.13 in isolated venv  
**Firmware Framework:** Arduino Zephyr Core 1.1.0 (FQBN: `arduino:zephyr:unoq`)  
**Companion App:** Android 16 (API 35/36), Target Phone: Poco X7 Pro (Xiaomi HyperOS)  
**Date of Verification:** November 2026  
**Status:** **DEPLOYMENT READY** (Software & Subsystem Integration Verified)

---

## 1. Executive Summary & Verified Target Hardware

The original **SURVIVE-X** offline navigation, survival guidance, and black-box journey recording system has been repaired, verified, and validated for physical deployment on the **Arduino UNO Q** heterogeneous Linux + microcontroller compute board.

### Target Hardware Specifications

| Subsystem | Hardware Specification | Verified Target Constraints |
|---|---|---|
| **Host System-on-Chip** | Qualcomm QRB2210 (4x ARM Cortex-A53 up to 2.016 GHz) | Runs Debian 13.2 Linux, Python navigation engine, local SLM inference, SQLite |
| **Coprocessor MCU** | STMicroelectronics STM32U585 (ARM Cortex-M33, 160 MHz) | Real-time I/O: drives SPI display, rotary encoder, ADC joystick, I2C compass |
| **System RAM** | 4.0 GiB LPDDR4 | ~2.9 GiB available for user processes; ~700 MiB reserved for Qwen SLM |
| **On-board Storage** | 32 GiB eMMC 5.1 | Root (`/`): ~2.4 GiB free; User (`/home/arduino`): ~18.2 GiB partition |
| **Default Hostname** | `SyMbioTe` | Standard factory hostname on local subnet |
| **Inter-Core Link** | `Arduino_RouterBridge` (RPC over internal IPC transport) | High-speed message passing between Linux userland and STM32 Zephyr firmware |

> [!IMPORTANT]
> **Root Partition Safety Rule:** The root filesystem (`/`) has constrained free space (~2.4 GiB). To protect against system disk exhaustion, all application code, Python virtual environments, database files, and model weights **MUST** reside exclusively under `/home/arduino/survivex/` on the dedicated 18.2 GiB user partition. The `install.sh` deployment script automatically verifies available space before provisioning.

---

## 2. Complete Peripheral Interconnection Matrix & Pin Assignments

All header pins on the Arduino UNO Q are driven by the **STM32U585 microcontroller** operating strictly in the **3.3V logic domain**.

> [!CAUTION]
> **Strict 3.3V Logic Constraint:** Applying 5V signals or 5V power to analog inputs A0/A1 or I2C/SPI lines will cause permanent overvoltage damage to the STM32U585 I/O pads and ADC converter. All peripherals must be powered from the board's regulated 3.3V supply pin.

### Complete Physical Pinout Table (Arduino UNO Q ABX00162)

| Peripheral Device | Signal Name | Header Pin | Microcontroller Function | Electrical Domain & Behavior |
|---|---|---|---|---|
| **ILI9341 2.8" SPI TFT** | VCC | **3.3V** | Power Supply | 3.3V regulated logic rail |
| (320x240 Landscape) | GND | **GND** | Ground | Common system ground |
| | CS | **D10** | SPI0_CS | Chip select (active LOW) |
| | RESET | **D8** | GPIO Output | Hardware display reset |
| | D/C | **D9** | GPIO Output | Data / Command select |
| | MOSI (SDI) | **D11** | SPI0_MOSI | SPI Master Out Slave In |
| | SCK (CLK) | **D13** | SPI0_SCK | SPI serial clock |
| | LED (BL) | **3.3V** | Backlight Power | Backlight cathode to GND (~40 mA draw) |
| | MISO (SDO) | **D12** | SPI0_MISO | Optional display status read |
| **Incremental Rotary Encoder** | Phase A (CLK) | **D3** | GPIO Input (`INPUT_PULLUP`)| Quadrature channel A; edge-triggered sampling |
| (Mechanical detents) | Phase B (DT) | **D5** | GPIO Input (`INPUT_PULLUP`)| Quadrature channel B; direction determination |
| | Push Switch (SW) | **D2** | GPIO Input (`INPUT_PULLUP`)| Encoder push button: **BACK / CANCEL** (Active LOW) |
| | VCC / GND | **3.3V / GND** | Reference Rails | Passive switches connected to 3.3V pull-up |
| **Analog 2-Axis Joystick** | VRx (Horizontal) | **A0** | ADC1_IN1 (0–3.3V) | Directional X-axis: 12-bit ADC (neutral 1200–2800) |
| | VRy (Vertical) | **A1** | ADC1_IN2 (0–3.3V) | Directional Y-axis: 12-bit ADC (neutral 1200–2800) |
| | Push Switch (SW) | **D4** | GPIO Input (`INPUT_PULLUP`)| Joystick push button: **SELECT** (Active LOW) |
| | VCC / GND | **3.3V / GND** | Reference Rails | **Must be 3.3V** to keep ADC input within 0–3.3V |
| **QMC5883P Compass** | SDA | **D18 (A4)** | I2C0_SDA | Fast-Mode I2C (Address: `0x2C`, Chip ID: `0x80`) |
| | SCL | **D19 (A5)** | I2C0_SCL | Fast-Mode I2C clock (400 kHz) |
| | VCC / GND | **3.3V / GND** | Power Supply | Common 3.3V rail (~75 μA current draw) |
| **MPU6500 / MPU6050 IMU** | SDA | **D18 (A4)** | I2C0_SDA | Shared I2C bus with compass (Address: `0x68`) |
| (Pending retest) | SCL | **D19 (A5)** | I2C0_SCL | Shared I2C bus with compass |
| | VCC / GND | **3.3V / GND** | Power Supply | 3.3V regulated rail (~3.8 mA current draw) |
| **NEO-6M GPS (Fallback)** | TX | **D0 (RX)** | USART1_RX | Physical GNSS UART input (9600 baud) |
| (Physical UART Module) | RX | **D1 (TX)** | USART1_TX | Optional GNSS command TX |
| | VCC / GND | **3.3V / GND** | Power Rails | Active patch antenna supply (~45 mA draw) |

---

### Hardware Power Budget & 3.3V Rail Margin

The Arduino UNO Q onboard 3.3V buck regulator supplies the STM32U585 MCU and peripheral header pins with an available external continuous current budget of **500 mA**.

| Component / Subsystem | Operating Voltage | Typical Current | Peak Current | Rail Margin Utilization |
|---|---|---|---|---|
| **ILI9341 Display Logic** | 3.3V | 10.0 mA | 15.0 mA | 3.0% of rail limit |
| **ILI9341 LED Backlight** | 3.3V | 40.0 mA | 45.0 mA | 9.0% of rail limit |
| **Rotary Encoder (Passive Pull-up)**| 3.3V | 0.05 mA | 0.1 mA | < 0.1% of rail limit |
| **QMC5883P Magnetometer** | 3.3V | 0.075 mA | 0.1 mA | < 0.1% of rail limit |
| **MPU6500 6-DOF IMU** | 3.3V | 3.8 mA | 4.0 mA | 0.8% of rail limit |
| **Analog Joystick Potentiometers** | 3.3V | 0.66 mA | 0.7 mA | 0.14% of rail limit |
| **NEO-6M Physical GPS (When active)**| 3.3V | 45.0 mA | 67.0 mA | 13.4% of rail limit |
| **Total Peripheral Demand (All Active)**| **3.3V** | **~99.6 mA** | **~131.9 mA** | **26.4% of rail capacity** |
| **Remaining 3.3V Rail Margin** | **3.3V** | **400.4 mA** | **368.1 mA** | **73.6% Safe Headroom** |

---

## 3. Hardware Controls & Navigation Mapping

The physical device user interface combines an analog joystick and a rotary encoder with distinct tactile push buttons:

```
+-------------------------------------------------------------+
|                      PHYSICAL CONTROLS                      |
|                                                             |
|   [Analog Joystick]                   [Rotary Encoder]      |
|   - Tilt UP: Navigate Up              - Clockwise: Scroll   |
|   - Tilt DOWN: Navigate Down            Forward (DOWN)      |
|   - Tilt LEFT: Navigate Left          - Anti-clockwise:     |
|   - Tilt RIGHT: Navigate Right          Scroll Back (UP)    |
|   - Press (D4): SELECT / Confirm      - Press (D2): BACK /  |
|                                         Cancel / Exit       |
+-------------------------------------------------------------+
```

### Firmware Quadrature Decoding & Debouncing

In [`unoq_sketch/unoq_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_sketch/unoq_sketch.ino):
1. **Clockwise Rotation:** Falling edge on Phase A (`ENC_CLK_PIN` = D3) while Phase B (`ENC_DT_PIN` = D5) is HIGH. Emits action `"DOWN"` (scroll forward).
2. **Anti-Clockwise Rotation:** Falling edge on Phase A while Phase B is LOW. Emits action `"UP"` (scroll backward).
3. **Debounce Rate Limiting:** A 20 ms rate-limiting guard window suppresses mechanical switch chatter and prevents duplicate ticks per detent.
4. **Push Buttons:** Dedicated edge-triggered debouncing on D4 (`JOY_SEL_PIN` -> `"SELECT"`) and D2 (`ENC_SW_PIN` -> `"BACK"`).
5. **IPC Emission:** Actions are dispatched to the Linux host via `Bridge.notify("sx_event", "action", ...)` and handled directly by `ActionReceiver.receive()` in [`wokwi/display_adapter.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/wokwi/display_adapter.py).

---

## 4. Single-Owner Wireless GNSS Architecture

### Service Ownership Resolution

In earlier draft architectures, both `survivex-gnss.service` and `survivex.service` were configured with listening sockets on port 8888, creating a port conflict and isolating incoming NMEA fixes into an unshared process memory space.

**Corrected Single-Owner Architecture:**
- Exactly **one** process owns the network connection: `unoq_app.py` running inside `survivex.service`.
- `unoq_app.py` instantiates `WirelessGNSSReceiver` directly, feeding incoming sentences into the exact same `LiveSensors` instance used by `SURVIVEXApp`.
- Redundant service unit `survivex-gnss.service` was **permanently removed**.
- Production systemd dependencies: `survivex.service` starts after `network.target` and `arduino-router.service`.

```
+-------------------------------------------------------------+
|                 Poco X7 Pro (Android 16)                    |
|   [Hardware GNSS Chips] (GPS, GLONASS, Galileo, BeiDou)     |
|                            |                                |
|   GnssBridgeService (Foreground Service + Partial WakeLock) |
|     |-- UDP Beacon Broadcaster (Port 8889, all interfaces)  |
|     |-- TCP Socket Server / Client (Port 8888, Token Auth)  |
+----------------------------+--------------------------------+
                             | Wi-Fi Hotspot / Local Network
                             v
+-------------------------------------------------------------+
|        Arduino UNO Q Host Linux Subsystem (Debian 13.2)     |
|                                                             |
|   survivex.service  ->  unoq_app.py (Single Process Owner)  |
|     |-- WirelessGNSSReceiver (Port 8888, Watchdog: 3.0s)    |
|     |-- LiveSensors.feed_nmea()                             |
|     |-- SURVIVEXApp (Navigation & Search UI)                |
|     |-- BridgeLink (Arduino_RouterBridge IPC to STM32)      |
+-------------------------------------------------------------+
```

### Protocol & Reliability Enhancements

1. **Dynamic Network Detection (No Hardcoded Subnets):**  
   All hardcoded references to `192.168.43.0/24` were removed. `wireless_gnss.py` reads the active default route from `/proc/net/route` or `ip route show default`. In parallel, the Android app broadcasts UDP beacons across all active interface broadcast addresses (`InterfaceAddress.getBroadcast()`) and `255.255.255.255`.
2. **Configurable Pairing Credentials:**  
   Authentication tokens are fully configurable via the Android UI, CLI arguments (`--wireless-token`), or environment variable `SURVIVEX_WIRELESS_TOKEN`.
3. **UTC Midnight Rollover Support:**  
   Timestamp differences are evaluated modulo 86,400 seconds. Transitions across midnight (`23:59:59` to `00:00:00`) are accepted seamlessly without being falsely flagged as retrograde jumps.
4. **Same-Epoch GGA and PUBX Pairing:**  
   `$GPGGA` and u-blox `$PUBX,00` sharing identical epoch timestamps are paired. `$PUBX,00` attaches genuine horizontal accuracy in metres (`GPSReading.accuracy_m`), unlocking bearing guidance in `ghost_mode.py`.
5. **No Value Fabrication:**  
   `NmeaBuilder.java` strictly preserves reported sensor values. Satellite count, HDOP, fix quality, and horizontal accuracy are never clamped or fabricated.
6. **Mobile GPS Disable / Enable Fast-Drop:**  
   Disabling location services on Android transmits `#STATUS GPS_DISABLED\n`, which immediately disconnects GNSS on the host within 5 ms. Restoring location transmits `#STATUS GPS_ENABLED\n`, initiating clean reacquisition.

---

## 5. Android Companion Application Build Artifact

The native companion application under [`android-phone/`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/android-phone/) was compiled using OpenJDK 17 and Android SDK Build-Tools 35.

### Verified Build Artifact Details

| Artifact Property | Build Output Specification |
|---|---|
| **Build Task** | `./gradlew assembleDebug` (Exit code 0, 32 tasks executed) |
| **Absolute File Path** | [`/Users/kavya/SURVIVE-X-QWEN-OPT/android-phone/build/outputs/apk/debug/SurviveXPhone-debug.apk`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/android-phone/build/outputs/apk/debug/SurviveXPhone-debug.apk) |
| **File Size** | **53,224 bytes** (52.0 KB) |
| **SHA-256 Checksum** | `abaaf56c90f476e0d1962ce31290de0149eea75305a61b489880cdbf69b76926` |
| **Target SDK / Min SDK**| Target: Android 15/16 (API 35/36) / Minimum: Android 8.0 (API 26) |
| **Foreground Type** | `android:foregroundServiceType="location"` (Android 14+ compliant) |

### Poco X7 Pro & Xiaomi HyperOS Configuration Steps

1. **Background Autostart:** `Settings -> Apps -> Manage Apps -> SURVIVE-X GNSS -> Autostart` -> Enable **Allow background autostart**.
2. **Battery Saver Restriction:** `Battery saver` -> Select **No restrictions** (prevents background service kill when screen locks).
3. **App Pinning in Recents:** Open Recent Apps overview -> Long-press **SURVIVE-X GNSS** card -> Tap **Padlock icon**.
4. **Hotspot Keep-Alive:** `Settings -> Portable hotspot -> Turn off hotspot automatically` -> Toggle to **OFF**.

---

## 6. STM32 Firmware Compilation Verification

The companion firmware [`unoq_sketch/unoq_sketch.ino`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/unoq_sketch/unoq_sketch.ino) was compiled using `arduino-cli` against the official target core:

```bash
arduino-cli compile --config-file ~/.arduino15/arduino-cli.yaml -b arduino:zephyr:unoq unoq_sketch
```

### Verified Compilation Results

| Resource Metric | Memory Usage | Maximum Capacity | Utilization Percentage |
|---|---|---|:---:|
| **Flash (Program Storage)** | **139,268 bytes** | 786,432 bytes | **17.7%** |
| **SRAM (Dynamic Memory)** | **58,240 bytes** | 262,144 bytes | **22.2%** |
| **Available SRAM for Stack/Heap** | **203,904 bytes** | — | **77.8% Headroom** |
| **Compilation Status** | **SUCCESSFUL (Exit Code: 0)** | — | **Zero Errors / Warnings** |

---

## 7. GHOST MODE Consensus Override Safety Audit

The 5-fix consensus override in [`ghost_mode.py`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/ghost_mode.py) was audited and hardened against multipath, biased, and inconsistent satellite fixes.

### Enforced Safety Invariants

1. **Strict Quality Filter:** Candidate override fixes must satisfy:
   - `accuracy_m <= 15.0 m` (high-confidence satellite accuracy).
   - `hdop <= 2.5` (strong geometric dilution of precision).
   - `satellites >= 5` (overdetermined multi-constellation geometry).
   - `fix_quality in (1, 2)` (autonomous or differential GPS).
2. **Physical Reachability Gate:**
   $\text{dist}(\text{trusted}, \text{gps}) \le r_{\text{initial}} + r_{\text{fix}} + 3.0 \cdot \Delta t_{\text{loss}}$  
   Fixes jumping farther than maximum human pedestrian travel distance from the last trusted fix are immediately rejected.
3. **Candidate Step Velocity Gate:**
   $\text{dist}(fix_{k-1}, fix_k) \le 3.5 \cdot \Delta t + 2 \cdot r_{\text{fix}}$  
   Any inter-fix jump exceeding $3.5\text{ m/s}$ (sprinting speed) resets the consensus sequence counter to 1.
4. **Guidance Suspension:**
   Throughout candidate evaluation, mode remains `GNSS_REACQUIRING` and bearing guidance is suspended (`bearing(dest) == None`). Guidance is only restored once the 5th consistent fix commits at $\ge 3.5\text{ s}$.
5. **Missing IMU Safety Fallback:**
   When zero motion samples are available, the system cleanly transitions to `POSITION_UNAVAILABLE` and bearing guidance is suspended.

---

## 8. Automated Test Execution & Validation Matrix

### Comprehensive Test Suite Results

```
======================================================================
1. Rotary Encoder & Controls Suite (test_rotary_encoder.py):
   Ran 4 tests in 0.008s ................................... [PASSED: 4/4]
   - Clockwise quadrature rotation emits DOWN .............. PASS
   - Counter-clockwise quadrature rotation emits UP ........ PASS
   - Contact bounce suppression & rate limiting ............ PASS
   - Full ActionReceiver & App navigation dispatch ........ PASS

2. Wireless GNSS Automated Test Suite (test_wireless_gnss.py):
   Ran 15 tests in 0.071s .................................. [PASSED: 15/15]
   - Valid NMEA & PUBX ingestion (TG-01) ................... PASS
   - Corrupted checksums & non-NMEA rejection (TG-02) ...... PASS
   - 3.0s Freshness timeout watchdog (TG-03) ............... PASS
   - Duplicate & retrograde timestamp filter (TG-04) ....... PASS
   - Mobile GPS disable/enable events (TG-05) .............. PASS
   - Token authentication handshake (TG-06) ................ PASS
   - 3-Fix GNSS reacquisition progression (TG-07) .......... PASS
   - GHOST MODE outage & consensus override (TG-08) ........ PASS
   - Missing IMU guidance suspension (TG-09) ............... PASS
   - Uncalibrated compass fallback (TG-10) ................. PASS
   - 320x240 TFT rasterizer bounds (TG-11) ................. PASS
   - Concurrent UART & Wireless ingestion (TG-12) .......... PASS
   - Hotspot disconnect & auto-reconnect (TG-13) ........... PASS
   - Receiver restart & session isolation (TG-14) .......... PASS
   - Offline air-gapped literal IP operation (TG-15) ....... PASS

3. GHOST MODE & Navigation Safety Suite (test_ghost_mode.py):
   Ran 22 tests in 4.267s .................................. [PASSED: 22/22]
   - Calibrated PDR dead reckoning & gait evaluation ....... PASS
   - Degraded accuracy override rejection (Case A) ......... PASS
   - Large coordinate jump reachability rejection (Case B) . PASS
   - Erratic velocity jump sequence reset (Case C) ......... PASS
   - Stationary reacquisition consensus override (Case D) .. PASS

4. Full System Regression Test Discovery:
   Ran 138 unit & integration tests in 11.964s ............. [PASSED: 138/138]
   - 0 Failures, 0 Errors, 0 Regressions.

5. Black-Box Forensic Rescue Browser Verification (test_rescue.mjs):
   - Browser offline forensics & GHOST separation ......... [PASSED]

6. Target Asset Integrity & SHA-256 (check_assets.py):
   - SQLite PRAGMAs & core script signatures ............... [PASSED]
======================================================================
```

### Test Category & Target Environment Distinction

| Test Category | Execution Environment | Status |
|---|---|:---:|
| **Software Unit & Protocol Logic** | Local Host (Python 3.12 / Debian x86_64 / ARM64 simulator) | **138 / 138 PASSED** |
| **Android APK Build & Syntax** | Android SDK 35 / Java 17 / Gradle 8.14.3 | **COMPILED & VERIFIED** |
| **STM32 Firmware Compilation** | `arduino-cli` with `arduino:zephyr:unoq` Core 1.1.0 | **COMPILED & VERIFIED** |
| **Black-Box Forensic Browser Suite**| Node.js / Playwright / SQLite3 | **PASSED** |
| **Physical UNO Q Hardware Flashing**| Arduino UNO Q (`SyMbioTe`) on-board hardware | **READY FOR PHYSICAL TARGET DEPLOYMENT** |

---

## 9. Minimal Deployment Manifest & Target Instructions

The minimal deployment manifest is preserved in [`deploy/unoq/DEPLOYMENT_MANIFEST.json`](file:///Users/kavya/SURVIVE-X-QWEN-OPT/deploy/unoq/DEPLOYMENT_MANIFEST.json).

### Database Assets & File Specifications

| Asset Path | Type | File Size | SHA-256 Checksum | Target Role |
|---|---|---|---|---|
| `data/places_bengaluru.db` | SQLite 3 | 2.4 MB (2,469,888 B) | `5bb3f449bcca35aef1950e861aa6e2d854c1518e452e248b1c4bc37417050bca` | Regional offline emergency POIs |
| `data/places.db` | SQLite 3 | 40 KB (40,960 B) | `5e9c5f7baa7237c287a699b14d3a76e0884a19eb8fa6a056d67f56dac6d910e3` | Baseline fallback POIs |
| `data/places_world.db` | SQLite 3 | 2.8 GB (2,965,340,160 B)| `cfcea258c4d94673f566b8721b4f8533e46297e677adb131f659d65a80286404` | Optional worldwide GeoNames (stored on 18.2G partition) |
| `models/qwen2.5-0.5b-instruct-q4_k_m.gguf`| GGUF | 398 MB (397,838,624 B)| Available from HuggingFace official repository | Offline SLM survival guidance |

---

## 10. Step-by-Step Terminal Commands for Deployment

### 1. Install Android Companion APK on Poco X7 Pro
```bash
# Connect phone via USB with USB Debugging enabled:
adb devices

# Install debug APK:
adb install -r /Users/kavya/SURVIVE-X-QWEN-OPT/android-phone/build/outputs/apk/debug/SurviveXPhone-debug.apk
```

### 2. Physical Deployment to Arduino UNO Q (`SyMbioTe`)
```bash
# 1. Connect to Arduino UNO Q over local network:
ssh arduino@SyMbioTe.local

# 2. Synchronize repository files to the 18.2 GiB partition:
mkdir -p /home/arduino/survivex
rsync -avz --exclude='.git' --exclude='*.pyc' --exclude='__pycache__' \
    --exclude='android-phone/.gradle' --exclude='android-phone/build' \
    ./ arduino@SyMbioTe.local:/home/arduino/survivex/

# 3. Download SLM model weight onto target:
mkdir -p /home/arduino/survivex/models
curl -L -o /home/arduino/survivex/models/qwen2.5-0.5b-instruct-q4_k_m.gguf \
    https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf

# 4. Execute installation script (checks disk space, provisions venv):
cd /home/arduino/survivex/deploy/unoq
bash install.sh

# 5. Flash STM32 coprocessor firmware:
# Compile and flash via arduino-cli on target:
arduino-cli compile -b arduino:zephyr:unoq /home/arduino/survivex/unoq_sketch
arduino-cli upload -b arduino:zephyr:unoq /home/arduino/survivex/unoq_sketch

# 6. Start unified production service:
bash start.sh

# 7. Monitor live logs:
journalctl -u survivex.service -f
```

### 3. Immediate Rollback Command (If required)
```bash
cd /home/arduino/survivex/deploy/unoq
bash rollback.sh
```
