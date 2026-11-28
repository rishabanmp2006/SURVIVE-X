# SURVIVE-X — Hardware Architecture & Wiring Guide

This document describes the embedded dual-core system architecture, hardware peripheral pinouts, and physical electrical wiring for **SURVIVE-X** running on the **Arduino UNO Q**.

---

## 1. System Architecture

The SURVIVE-X hardware architecture utilizes a dual-core heterogeneous processing model:

```mermaid
flowchart TD
    subgraph Host ["Linux Application Core (ARM64 Cortex-A53)"]
        APP["Survival App (app.py)"]
        NAV["Navigation Engine (navigation.py)"]
        GHOST["GHOST PDR Engine (ghost_mode.py)"]
        SQL["Spatial SQLite DBs (places.db / R-Tree)"]
        LLM["Qwen 2.5 0.5B Instruct (llama-server)"]
        BRIDGE["UnoQ BridgeLink (unoq_bridge.py)"]
        
        APP --> NAV
        APP --> GHOST
        APP --> SQL
        APP --> LLM
        APP --> BRIDGE
    end

    subgraph MCU ["Real-Time Controller (STM32 Cortex-M4 @ Zephyr RTOS)"]
        ROUTER["Arduino Router Bridge (RPC)"]
        SKETCH["Firmware Engine (unoq_sketch.ino)"]
        TFT["ILI9341 Driver (Hardware SPI)"]
        TOUCH["XPT2046 Driver (Software SPI)"]
        COMPASS["QMC5883P Driver (I2C 0x2C)"]
        INPUTS["Joystick & Rotary Encoder (GPIO / ADC)"]
        
        ROUTER <--> SKETCH
        SKETCH --> TFT
        SKETCH <--> TOUCH
        SKETCH <--> COMPASS
        SKETCH <--> INPUTS
    end

    BRIDGE <== "Shared Memory IPC / ttyRPMSG" ==> ROUTER
```

- **Application Processor (Host)**: Quad-core ARM Cortex-A53 running Debian Linux 13. Executes high-level navigation, map search, offline LLM inference, journey logging, and UI state machines.
- **Microcontroller (MCU)**: STM32 ARM Cortex-M4 running Zephyr RTOS 1.1.0 and Arduino Router Bridge 0.4.4. Executes low-latency graphical frame rendering, resistive touchscreen polling, 3-axis magnetic compass acquisition, and joystick/encoder inputs.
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

## 3. Bus Isolation & Software SPI Architecture

During Stage 6.1.1 physical hardware testing, sharing the primary hardware SPI bus (MOSI=D11, SCK=D13) between the high-speed ILI9341 display and the XPT2046 touch controller caused signal integrity degradation and bus contention during continuous frame transactions.

To ensure deterministic real-time responsiveness:
- **Display**: Retains high-speed Hardware SPI (D10, D9, D8, D11, D13).
- **Touch**: Uses a dedicated bit-banged Software SPI bus on dedicated GPIOs:
  - `TOUCH_CS_PIN`: **6**
  - `TOUCH_CLK_PIN`: **7**
  - `TOUCH_MOSI_PIN`: **A2**
  - `TOUCH_MISO_PIN`: **A3**
- Software SPI is enabled by default in `unoq_sketch/unoq_sketch.ino` via `#define TOUCH_USE_SOFT_SPI 1`.
- If hardware SPI sharing is required on custom PCBs, `#define TOUCH_USE_SOFT_SPI 0` switches back to hardware SPI mode.

---

## 4. QMC5883P Physical Configuration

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
- **Bench Calibration**: Stored in `bench_compass_cal.json` and verified with hard-iron and soft-iron corrections:
  $$\text{Heading} = \left(\text{atan2}(-y_c, x_c) \times \frac{180}{\pi} - 131.2^\circ\right) \pmod{360^\circ}$$

---

## 5. Power & Electrical Constraints

1. **Current Budget**:
   - STM32 MCU + Router Bridge: ~80 mA
   - ILI9341 Backlight + Driver: ~90 mA
   - QMC5883P: ~1.5 mA
   - XPT2046: ~0.5 mA
   - **Total 3.3V Peripheral Current**: ~172 mA (well within UNO Q 3.3V regulator 500 mA rating).
2. **Backlight Current**: If power optimization is required, the `LED` pin may be tied through a 100Ω resistor or PWM dimmed.
