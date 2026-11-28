# SURVIVE-X — Hardware Architecture & Wiring Guide

This document describes the embedded dual-core system architecture, hardware peripheral pinouts, physical electrical wiring, and performance characteristics for **SURVIVE-X** running on the **Arduino UNO Q (4GB RAM / 32GB Storage)**.

---

## 1. System Architecture

The SURVIVE-X hardware architecture utilizes a heterogeneous processing model combining an ARM64 Linux processor with an ultra-low-power real-time microcontroller:

```mermaid
flowchart TD
    subgraph Host ["Linux Application Processor (Qualcomm QRB2210 Quad Cortex-A53 @ up to 2.0 GHz)"]
        APP["Survival Core Engine (app.py)"]
        NAV["Navigation & Haversine Engine (navigation.py)"]
        GHOST["GHOST PDR Inertial Model (ghost_mode.py)"]
        SPATIAL["Spatial Search & R-Tree (places.db)"]
        JOURNEY["Cryptographic Event Journal (journey.py)"]
        LLM["Qwen3.5-0.8B Q4_K_M (llama-server)"]
        BRIDGE["UnoQ BridgeLink (unoq_bridge.py)"]
        
        APP --> NAV
        APP --> GHOST
        APP --> SPATIAL
        APP --> JOURNEY
        APP --> LLM
        APP --> BRIDGE
    end

    subgraph MCU ["Real-Time Microcontroller (STM32U585 ARM Cortex-M33 @ Zephyr RTOS 1.1.0)"]
        ROUTER["Arduino Router Bridge (RPMSG RPC)"]
        SKETCH["Firmware Engine (unoq_sketch.ino)"]
        TFT["ILI9341 320x240 Display (Hardware SPI)"]
        TOUCH["XPT2046 Controller (Dedicated Software SPI)"]
        COMPASS["QMC5883P Magnetometer (I2C 0x2C @ 100Hz ODR)"]
        INPUTS["Analog Joystick & Rotary Encoder (ADC / GPIO)"]
        
        ROUTER <--> SKETCH
        SKETCH --> TFT
        SKETCH <--> TOUCH
        SKETCH <--> COMPASS
        SKETCH <--> INPUTS
    end

    BRIDGE <== "Shared Memory IPC / ttyRPMSG (sx_part / sx_event)" ==> ROUTER
```

- **Application Processor (Host)**: **Qualcomm QRB2210** quad-core ARM Cortex-A53 running Debian Linux 13. Executes high-level navigation, map search, offline LLM inference, journey logging, and UI state machines.
- **Microcontroller (MCU)**: **STM32U585** ARM Cortex-M33 @ 160 MHz running Zephyr RTOS 1.1.0 and Arduino Router Bridge 0.4.4. Executes low-latency graphical frame rendering, resistive touchscreen polling, 3-axis magnetic compass acquisition, and joystick/encoder inputs.
- **Inter-Core Communication**: Bidirectional framed RPC (`sx_part`, `sx_event`, `sx_sensor_heartbeat`, `sx_mag_telemetry`) with 80-byte fragment transactions, CRC verification, and delta-compression.

---

## 2. Pinout & Wiring Specifications

All peripherals interface to the UNO Q standard headers at **3.3V logic levels**. Do not apply 5V logic directly to these pins without level shifting.

### Complete Hardware Pinout Table

| Peripheral | Function / Signal | UNO Q Pin | Direction | Voltage | Description |
|:---|:---|:---|:---:|:---:|:---|
| **ILI9341 TFT** | `TFT_CS` | **D10** | Output | 3.3V | Display SPI Chip Select |
| *(320×240 2.8" SPI)* | `TFT_DC` | **D9** | Output | 3.3V | Command / Data selection |
| | `TFT_RST` | **D8** | Output | 3.3V | Hardware Reset line |
| | `TFT_MOSI` | **D11** | Output | 3.3V | Hardware SPI Data Out |
| | `TFT_SCK` | **D13** | Output | 3.3V | Hardware SPI Clock |
| | `TFT_MISO` | **D12** | Input | 3.3V | Hardware SPI Data In (Unused) |
| | `VCC` | **3.3V** | Power | 3.3V | Power rail |
| | `LED` | **3.3V** | Power | 3.3V | Backlight power |
| | `GND` | **GND** | Power | 0V | Ground rail |
| **XPT2046 Touch** | `T_CS` | **D6** | Output | 3.3V | Touch Software SPI Chip Select |
| *(Resistive Touch)* | `T_CLK` | **D7** | Output | 3.3V | Software SPI Clock |
| | `T_DIN` (MOSI) | **A2** | Output | 3.3V | Software SPI MOSI |
| | `T_DO` (MISO) | **A3** | Input | 3.3V | Software SPI MISO |
| | `T_IRQ` | *Unconnected* | - | - | Pressure-based polling via Z1/Z2 |
| **QMC5883P Compass**| `SDA` | **D18** (SDA) | Bidirectional | 3.3V | Dedicated I2C Data (0x2C) |
| *(3-Axis Magnetometer)*| `SCL` | **D19** (SCL) | Output | 3.3V | Dedicated I2C Clock |
| | `VCC` | **3.3V** | Power | 3.3V | Power rail |
| | `GND` | **GND** | Power | 0V | Ground rail |
| **Analog Joystick** | `VRx` | **A0** | Input | 3.3V | Analog X-axis deflection |
| | `VRy` | **A1** | Input | 3.3V | Analog Y-axis deflection |
| | `SW` | **D4** | Input | 3.3V | Center push button (Active LOW) |
| **Rotary Encoder** | `CLK` (Phase A) | **D2** | Input | 3.3V | Quadrature Phase A interrupt |
| | `DT` (Phase B) | **D3** | Input | 3.3V | Quadrature Phase B direction |
| | `SW` | **D5** | Input | 3.3V | Encoder push switch (Active LOW) |

---

## 3. Bus Isolation & Dual SPI Firmware Backends

During Stage 6.1.1 physical testing, sharing the primary hardware SPI bus (MOSI=D11, SCK=D13) between the high-speed ILI9341 display and the XPT2046 touch controller caused signal integrity degradation and bus contention during continuous frame transactions.

To ensure deterministic real-time responsiveness:
- **Software SPI Backend (`TOUCH_USE_SOFT_SPI 1`, Default Demo Build)**:
  - Uses dedicated GPIO pins: `T_CS` = D6, `T_CLK` = D7, `T_DIN` = A2, `T_DO` = A3.
  - Complete bus isolation from ILI9341 display transactions.
  - Configured touch polling target: **100 Hz** (measured host queue delay ≤ 21 ms in Stage 6.1.2).
  - 5-point affine calibration achieved physically measured **RMSE = 5.94 pixels**.
- **Hardware SPI Backend (`TOUCH_USE_SOFT_SPI 0`)**:
  - Retained for future perfboard assembly where hardware SPI pin sharing is desired.
  - Both firmware variants compile cleanly within the 800 kB Flash / 288 kB RAM memory budget.

---

## 4. QMC5883P Physical Configuration & Known Observations

The QMC5883P electronic compass operates on the dedicated hardware I2C header:
- **I2C Address**: `0x2C`
- **Expected Chip ID**: `0x80` (read from register `0x00`)
- **Initialization Sequence**:
  1. Write `0x80` to register `0x0B` (Soft Reset)
  2. Delay 20 ms
  3. Write `0x06` to register `0x29` (Set internal control register)
  4. Write `0x08` to register `0x0B` (Set set/reset period)
  5. Write `0xC3` to register `0x0A` (Continuous mode, 100 Hz ODR, 8G range, 512 OSR)
  6. Delay 100 ms
- **Bench Calibration**: Stored in `bench_compass_cal.json`:
  $$\text{Heading} = \left(\text{atan2}(-y_c, x_c) \times \frac{180}{\pi} - 131.2^\circ\right) \pmod{360^\circ}$$

### Physical Performance & Observations Disclosure
- **Acquisition Rate**: Measured at **13.01 Hz** (782 samples / 60.09 s, 0 I2C errors) during Stage 5.4.1 / 5.5.3 physical diagnostics.
- **Intermittent Sample Gaps**: Physical telemetry in Stage 6.1.1/6.1.2 recorded occasional maximum sample gaps of up to **121 ms**. Breadboard jumper sensitivity or solder joint resistance remains under investigation as the potential root cause.
- **Navigation Arrow Behavior**: Operator observation assessed arrow responsiveness at ~70% satisfaction during bench movement. Visual lease extension (up to 1.5 s) was introduced in Stage 6.1.2 to prevent the arrow from momentarily vanishing during brief magnetic sample pauses.

---

## 5. Power & Electrical Constraints

1. **Current Budget**:
   - STM32U585 MCU + Router Bridge: ~80 mA
   - ILI9341 Backlight + Driver: ~90 mA
   - QMC5883P: ~1.5 mA
   - XPT2046: ~0.5 mA
   - **Total 3.3V Peripheral Current**: ~172 mA (well within UNO Q 3.3V regulator 500 mA rating).
2. **Backlight**: The display `LED` pin is connected directly to the 3.3V power rail.
