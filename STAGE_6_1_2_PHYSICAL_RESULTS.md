# SURVIVE-X — Stage 6.1.2 Physical Validation

Date: November 28, 2026
Status: Functional pass with optimization pending

## Hardware
- Arduino UNO Q 4GB RAM / 32GB storage
- ILI9341 2.8-inch landscape TFT
- XPT2046 resistive touchscreen
- QMC5883P magnetometer
- Analog joystick
- Rotary encoder
- Wireless phone GNSS bridge

## Software verification
- 216/216 automated regression tests passed
- Software SPI and hardware SPI firmware builds passed
- Software SPI is the default demonstration configuration
- Stage 6.1.2 firmware deployed to physical UNO Q

## Firmware memory
- Flash: 170268 bytes
- Static RAM: 94272 bytes
- Remaining RAM before runtime allocations: 167872 bytes

## Physical results
- Offline Qwen3.5-0.8B AI demonstrated
- Worldwide offline location search demonstrated
- Physical TFT interface operational
- Joystick and rotary encoder operational
- XPT2046 software SPI physically operational
- Touch responsiveness significantly improved
- Five-point affine calibration passed
- Calibration RMSE: 5.94 pixels
- Navigation arrow operational with intermittent disappearance

## Touch calibration residuals
- Upper left: 3.2 px
- Upper right: 3.0 px
- Lower right: 3.6 px
- Lower left: 3.0 px
- Centre: 11.2 px

## Previous Stage 6.1.1 physical telemetry
- Additional valid compass samples: 841
- I2C errors: 0
- Compass recoveries: 0
- Maximum magnetic sample gap: 121 ms
- Maximum render time: 1449 ms
- Maximum input queue delay: 21 ms

## Remaining issues
- Further touchscreen accuracy and responsiveness improvements
- Intermittent navigation arrow disappearance
- Possible loose compass wiring or solder joints
- Root cause of intermittent compass failure not confirmed
- Physical arrow animation FPS not measured
- Extended combined reliability testing pending

## Planned development
- Compact soldered wiring using 5x7 cm perfboard
- 3 mm acrylic handheld enclosure
- Automatic startup when external power is connected
- Simplified homepage with large touch targets
- Automatic Black Box recording from startup
- PC Black Box dashboard
- Verified export and confirmation-based deletion
- Safe shutdown and automatic crash recovery
- Final AI, rendering, memory and power optimization

## Project separation
SURVIVE-X and SURVIVE-X: EXO remain separate development
repositories. This checkpoint preserves the terrestrial
SURVIVE-X hardware implementation.
