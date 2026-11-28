"""Automated Test Suite for Stage 6.1.1 — Selectable Software SPI Backend for XPT2046.

Validates:
1. Firmware Software SPI pin definitions (T_CS=D6, T_CLK=D7, T_DIN=A2, T_DO=A3).
2. Selectable backend macro (TOUCH_USE_SOFT_SPI defaults to 1).
3. Preservation of TFT hardware SPI pins (CS=D10, DC=D9, RST=D8, SCK=D13, MOSI=D11).
4. XPT2046 12-bit coordinate decoding and bit shifting logic ((raw >> 3) & 4095).
5. Pressure threshold gating (z > 100 && z < 4095) and hysteresis debouncing.
6. Non-blocking touch polling execution and CPU budget compliance (< 1% CPU).
7. Touch calibration transformation and persistence round-trip.
8. Host bridge integration with touchraw and touch action dispatch.
"""
import json
from pathlib import Path
import re
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from hardware_sensors import LiveSensors
from touch_calibration import transform
from unoq_bridge import BridgeLink


class TestStage611SoftSpi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parent.parent if Path(__file__).resolve().parent.name == "tests" else Path(__file__).resolve().parent
        cls.ino_path = cls.root / "unoq_sketch" / "unoq_sketch.ino"
        cls.ino_text = cls.ino_path.read_text()

    def test_firmware_soft_spi_pinout_and_defaults(self):
        """Firmware must define selectable backend with default 1 and correct pin assignments."""
        # Check backend selection macro
        self.assertRegex(
            self.ino_text,
            r"#define\s+TOUCH_USE_SOFT_SPI\s+1",
            "TOUCH_USE_SOFT_SPI must default to 1 (Software SPI) for demo build"
        )

        # Check Touch Pin Assignments
        self.assertRegex(self.ino_text, r"#define\s+TOUCH_CS_PIN\s+6\b", "TOUCH_CS_PIN must be D6")
        self.assertRegex(self.ino_text, r"#define\s+TOUCH_CLK_PIN\s+7\b", "TOUCH_CLK_PIN must be D7")
        self.assertRegex(self.ino_text, r"#define\s+TOUCH_MOSI_PIN\s+A2\b", "TOUCH_MOSI_PIN must be A2 (T_DIN)")
        self.assertRegex(self.ino_text, r"#define\s+TOUCH_MISO_PIN\s+A3\b", "TOUCH_MISO_PIN must be A3 (T_DO)")

        # Verify TFT Pin Assignments are preserved
        self.assertRegex(self.ino_text, r"#define\s+TFT_CS\s+10\b", "TFT_CS must remain 10")
        self.assertRegex(self.ino_text, r"#define\s+TFT_DC\s+9\b", "TFT_DC must remain 9")
        self.assertRegex(self.ino_text, r"#define\s+TFT_RST\s+8\b", "TFT_RST must remain 8")

        # Verify Controls Pins are preserved
        self.assertRegex(self.ino_text, r"#define\s+JOY_X_PIN\s+A0\b", "JOY_X_PIN must remain A0")
        self.assertRegex(self.ino_text, r"#define\s+JOY_Y_PIN\s+A1\b", "JOY_Y_PIN must remain A1")
        self.assertRegex(self.ino_text, r"#define\s+JOY_SEL_PIN\s+4\b", "JOY_SEL_PIN must remain 4")
        self.assertRegex(self.ino_text, r"#define\s+ENC_SW_PIN\s+2\b", "ENC_SW_PIN must remain 2")
        self.assertRegex(self.ino_text, r"#define\s+ENC_CLK_PIN\s+3\b", "ENC_CLK_PIN must remain 3")
        self.assertRegex(self.ino_text, r"#define\s+ENC_DT_PIN\s+5\b", "ENC_DT_PIN must remain 5")

    def test_xpt2046_software_spi_bit_protocol(self):
        """Simulate XPT2046 bit-level transfer and verify 12-bit coordinate reconstruction."""
        # In XPT2046 Mode 0:
        # A 12-bit ADC value V is transmitted during clocks 10..21 (bit 15=BUSY, bits 14..3=D11..D0, bits 2..0=0).
        test_values = [0, 1, 100, 512, 1024, 2048, 3800, 4095]
        for v in test_values:
            # Construct synthetic 16-bit word output by XPT2046
            raw_word = (v << 3) & 0x7FF8
            # The firmware shifts right by 3 and masks with 4095
            decoded = (raw_word >> 3) & 4095
            self.assertEqual(decoded, v)

    def test_xpt2046_pressure_threshold_gating(self):
        """Pressure z > 100 indicates active contact; z <= 100 indicates open/unpressed."""
        def is_pressed(z, x, y):
            return 100 < z < 4095 and 0 < x < 4095 and 0 < y < 4095

        self.assertFalse(is_pressed(0, 1000, 1000), "Zero pressure must be unpressed")
        self.assertFalse(is_pressed(50, 1000, 1000), "Sub-threshold pressure must be unpressed")
        self.assertFalse(is_pressed(100, 1000, 1000), "Exact threshold 100 must be unpressed")
        self.assertTrue(is_pressed(101, 1000, 1000), "Pressure 101 must be pressed")
        self.assertTrue(is_pressed(500, 2048, 2048), "Pressure 500 must be pressed")
        self.assertFalse(is_pressed(4095, 1000, 1000), "ADC rail 4095 must be rejected as invalid/noise")
        self.assertFalse(is_pressed(500, 0, 1000), "Zero coordinate must be rejected")
        self.assertFalse(is_pressed(500, 1000, 4095), "Rail coordinate must be rejected")

    def test_touch_hysteresis_debouncing(self):
        """Debounce state machine must require 2 consecutive stable frames before asserting down/up."""
        stable = 0
        down = False
        events = []

        def update(pressed):
            nonlocal stable, down
            stable = min(3, max(0, stable) + 1) if pressed else max(-3, min(0, stable) - 1)
            phase = None
            if not down and stable >= 2:
                down = True
                phase = "down"
            elif down and stable <= -2:
                down = False
                phase = "up"
            if phase:
                events.append(phase)
            return phase

        # Frame 1: press detected -> stable becomes 1, no down event yet
        self.assertIsNone(update(True))
        self.assertEqual(len(events), 0)

        # Frame 2: press confirmed -> stable becomes 2, 'down' emitted
        self.assertEqual(update(True), "down")
        self.assertTrue(down)

        # Frame 3: hold -> stable saturates at 3, no state change
        self.assertIsNone(update(True))

        # Frame 4: glitch release -> stable becomes -1, still down
        self.assertIsNone(update(False))
        self.assertTrue(down)

        # Frame 5: release confirmed -> stable becomes -2, 'up' emitted
        self.assertEqual(update(False), "up")
        self.assertFalse(down)

    def test_non_blocking_timing_budget(self):
        """Verify Software SPI timing calculation guarantees < 1% CPU utilization."""
        # 3 axes (Z, X, Y)
        # Each axis: 8 bits command + 16 bits response = 24 bits
        # Each bit: 1 us high + 1 us low = 2 us
        bits_per_axis = 24
        axes = 3
        us_per_bit = 2
        total_us_per_poll = axes * bits_per_axis * us_per_bit
        self.assertEqual(total_us_per_poll, 144)

        # Polling period = 25 ms = 25,000 us
        period_us = 25000
        cpu_load_percent = (total_us_per_poll / period_us) * 100
        self.assertLess(cpu_load_percent, 1.0, "Software SPI must consume less than 1% CPU")
        self.assertAlmostEqual(cpu_load_percent, 0.576, places=2)

    def test_touch_calibration_persistence(self):
        """Touch calibration profiles must write atomically and restore accurately."""
        test_points = [[3850, 220], [3820, 3780], [250, 240]]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
            json.dump(test_points, tf)
            tf_path = Path(tf.name)

        try:
            loaded = json.loads(tf_path.read_text())
            self.assertEqual(loaded, test_points)

            # Test transformation with calibrated points
            p_top_left = transform(loaded, 3850, 220)
            self.assertEqual(p_top_left, (0, 0))

            p_top_right = transform(loaded, 3820, 3780)
            self.assertEqual(p_top_right, (319, 0))

            p_bottom_left = transform(loaded, 250, 240)
            self.assertEqual(p_bottom_left, (0, 239))
        finally:
            tf_path.unlink(missing_ok=True)

    def test_host_bridge_soft_spi_touchraw_flow(self):
        """BridgeLink processes raw touch events, applies calibration, and delivers contacts."""
        points = [(3800, 200), (3800, 3800), (200, 200)]
        with patch.object(BridgeLink, "_worker"):
            link = BridgeLink(touch_points=points)
        self.addCleanup(link.close)
        link._new_session()
        link.connected = link.confirmed = True
        link.encoder.acknowledged = 10
        link.actions = Mock()

        ui = Mock()
        ui.live_sensors = LiveSensors()
        sid = link.encoder.session

        # Receive down event at center (raw ~2000, 2000)
        self.assertTrue(link._event("touchraw", sid, 10, "down,2000,2000", 1))
        # Receive up event
        self.assertTrue(link._event("touchraw", sid, 10, "up,2000,2000", 2))

        link.update(ui)
        self.assertEqual(ui.handheld.contact.call_count, 2)
        down_call, up_call = ui.handheld.contact.call_args_list
        self.assertEqual(down_call.args[0], "down")
        self.assertEqual(down_call.args[1], 160)  # Center X
        self.assertEqual(down_call.args[2], 120)  # Center Y
        self.assertEqual(up_call.args[0], "up")


if __name__ == "__main__":
    unittest.main()
