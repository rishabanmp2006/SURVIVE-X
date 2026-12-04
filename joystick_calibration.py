"""Persistent Analog Joystick Calibration, Normalization, and Diagnostic Helpers."""
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional, Tuple


@dataclass
class JoystickProfile:
    center_x: int = 2048
    center_y: int = 2048
    min_x: int = 0
    max_x: int = 4095
    min_y: int = 0
    max_y: int = 4095
    deadzone: int = 450
    trigger: int = 950
    invert_x: bool = False
    invert_y: bool = False
    swap_axes: bool = False
    resolution_bits: int = 12
    joystick_enabled: bool = True
    encoder_enabled: bool = True


class JoystickCalibrator:
    """Manages analog joystick ADC calibration, normalization, directional hysteresis, and persistence."""

    def __init__(self, cal_file: Optional[Path] = None):
        self.cal_file = Path(cal_file) if cal_file else None
        self.profile = JoystickProfile()
        if self.cal_file and self.cal_file.is_file():
            self.load(self.cal_file)

    def restore_defaults(self):
        self.profile = JoystickProfile()

    @staticmethod
    def validate_ranges(min_x: int, max_x: int, min_y: int, max_y: int, adc_max: int = 4095) -> Tuple[bool, str]:
        for v in (min_x, max_x, min_y, max_y):
            if not isinstance(v, int) or v < 0 or v > adc_max:
                return False, f"ADC value {v} out of [0, {adc_max}] bounds"
        span_x = max_x - min_x
        span_y = max_y - min_y
        if span_x < 600 or span_y < 600:
            return False, f"Insufficient joystick travel: dx={span_x}, dy={span_y} (min 600 counts)"
        return True, "Joystick range valid"

    def calibrate_from_samples(
        self,
        center_samples: list[Tuple[int, int]],
        sweep_samples: list[Tuple[int, int]],
        invert_x: bool = False,
        invert_y: bool = False,
        swap_axes: bool = False,
    ) -> Tuple[bool, str]:
        if len(center_samples) < 5:
            return False, "Insufficient center samples (min 5)"
        if len(sweep_samples) < 8:
            return False, "Insufficient sweep samples (min 8)"

        cx = int(round(sum(x for x, _ in center_samples) / len(center_samples)))
        cy = int(round(sum(y for _, y in center_samples) / len(center_samples)))
        xs = [x for x, _ in sweep_samples]
        ys = [y for _, y in sweep_samples]
        mn_x, mx_x = min(xs), max(xs)
        mn_y, mx_y = min(ys), max(ys)

        ok, msg = self.validate_ranges(mn_x, mx_x, mn_y, mx_y)
        if not ok:
            return False, msg
        if not (mn_x < cx < mx_x and mn_y < cy < mx_y):
            return False, "Center reading must lie strictly inside min/max travel"

        min_half = min(cx - mn_x, mx_x - cx, cy - mn_y, mx_y - cy)
        deadzone = max(150, min(800, int(min_half * 0.25)))
        trigger = max(deadzone + 150, min(1600, int(min_half * 0.60)))

        self.profile = JoystickProfile(
            center_x=cx,
            center_y=cy,
            min_x=mn_x,
            max_x=mx_x,
            min_y=mn_y,
            max_y=mx_y,
            deadzone=deadzone,
            trigger=trigger,
            invert_x=bool(invert_x),
            invert_y=bool(invert_y),
            swap_axes=bool(swap_axes),
        )
        if self.cal_file:
            self.save(self.cal_file)
        return True, "Joystick calibration saved"

    def normalize(self, raw_x: int, raw_y: int) -> Tuple[float, float]:
        """Normalize raw ADC coordinates to [-1.0, 1.0] with deadzone and axis inversion."""
        p = self.profile
        rx, ry = (raw_y, raw_x) if p.swap_axes else (raw_x, raw_y)
        cx, cy = (p.center_y, p.center_x) if p.swap_axes else (p.center_x, p.center_y)
        mn_x, mx_x = (p.min_y, p.max_y) if p.swap_axes else (p.min_x, p.max_x)
        mn_y, mx_y = (p.min_x, p.max_x) if p.swap_axes else (p.min_y, p.max_y)

        def norm_axis(val: int, center: int, lo: int, hi: int, inv: bool) -> float:
            d = val - center
            if abs(d) <= p.deadzone:
                return 0.0
            span = (hi - center) if d > 0 else (center - lo)
            span = max(1, span - p.deadzone)
            mag = (abs(d) - p.deadzone) / span
            mag = max(0.0, min(1.0, mag))
            out = mag if d > 0 else -mag
            return -out if inv else out

        return (
            round(norm_axis(rx, cx, mn_x, mx_x, p.invert_x), 3),
            round(norm_axis(ry, cy, mn_y, mx_y, p.invert_y), 3),
        )

    def classify_direction(self, raw_x: int, raw_y: int, armed: bool = True) -> Tuple[Optional[str], bool]:
        """Classify discrete directional event with hysteresis and diagonal dominance."""
        p = self.profile
        dx = (raw_y - p.center_y) if p.swap_axes else (raw_x - p.center_x)
        dy = (raw_x - p.center_x) if p.swap_axes else (raw_y - p.center_y)
        if p.invert_x:
            dx = -dx
        if p.invert_y:
            dy = -dy

        dir_name = None
        if abs(dx) >= abs(dy):
            if dx < -p.trigger:
                dir_name = "LEFT"
            elif dx > p.trigger:
                dir_name = "RIGHT"
        else:
            if dy < -p.trigger:
                dir_name = "UP"
            elif dy > p.trigger:
                dir_name = "DOWN"

        if dir_name is None:
            if abs(dx) <= p.deadzone and abs(dy) <= p.deadzone:
                return None, True
            return None, armed
        if armed:
            return dir_name, False
        return None, False

    def mcu_config(self) -> dict:
        return asdict(self.profile)

    def save(self, path: Path):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema": 1, **asdict(self.profile)}
        with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as tmp:
            try:
                json.dump(payload, tmp, indent=2)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, target)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def load(self, path: Path) -> bool:
        try:
            target = Path(path)
            if not target.is_file():
                return False
            data = json.loads(target.read_text())
            if not isinstance(data, dict) or data.get("schema") != 1:
                return False
            ok, _ = self.validate_ranges(
                int(data["min_x"]), int(data["max_x"]),
                int(data["min_y"]), int(data["max_y"]),
            )
            if not ok:
                return False
            dz = int(data["deadzone"])
            trig = int(data["trigger"])
            if dz < 100 or trig <= dz:
                return False
            self.profile = JoystickProfile(
                center_x=int(data["center_x"]),
                center_y=int(data["center_y"]),
                min_x=int(data["min_x"]),
                max_x=int(data["max_x"]),
                min_y=int(data["min_y"]),
                max_y=int(data["max_y"]),
                deadzone=dz,
                trigger=trig,
                invert_x=bool(data.get("invert_x", False)),
                invert_y=bool(data.get("invert_y", False)),
                swap_axes=bool(data.get("swap_axes", False)),
                joystick_enabled=bool(data.get("joystick_enabled", True)),
                encoder_enabled=bool(data.get("encoder_enabled", True)),
            )
            return True
        except (OSError, ValueError, TypeError, KeyError):
            self.restore_defaults()
            return False


def diagnose_joystick_telemetry(diag: dict) -> str:
    """Return a concise diagnostic summary distinguishing wiring/ADC vs calibration/software faults."""
    rx, ry = diag.get("x", 0), diag.get("y", 0)
    mn_x, mx_x = diag.get("min_x", rx), diag.get("max_x", rx)
    mn_y, mx_y = diag.get("min_y", ry), diag.get("max_y", ry)
    span_x, span_y = mx_x - mn_x, mx_y - mn_y
    events = diag.get("events", 0)
    health = diag.get("health")
    faults = diag.get("faults", 0)
    suppressed = diag.get("suppressed", 0)
    if health and health.startswith("FAULT_"):
        return f"{health}: sx={diag.get('spread_x', 0)} sy={diag.get('spread_y', 0)} faults={faults} suppressed={suppressed}"
    if span_x < 50 and span_y < 50:
        if (rx in (0, 4095)) or (ry in (0, 4095)):
            return "FAULT: Raw X/Y ADC stuck at rail (0 or 4095) — check VCC->3.3V, GND, VRX->A0, VRY->A1 wiring."
        return "INFO: Raw X/Y stationary — move joystick full circle to test travel."
    if (span_x >= 500 or span_y >= 500) and events == 0:
        return "SOFTWARE/CAL: Raw ADC values change cleanly, but no directional events fired — calibrate thresholds/center."
    return f"OK: Travel dx={span_x} dy={span_y}, events={events}, suppressed={suppressed}"


class PeripheralHealthMonitor:
    """Deterministic peripheral fault isolation & neutral-gate monitor mirroring MCU pollInputs()."""

    def __init__(self, profile: Optional[JoystickProfile] = None):
        self.profile = profile or JoystickProfile()
        self.health = "WARMING"
        self.armed = False
        self.neutral_count = 0
        self.instability_streak = 0
        self.range_streak = 0
        self.hold_repeats = 0
        self.held_dir: Optional[str] = None
        self.pending_dir: Optional[str] = None
        self.dir_confirm = 0
        self.prev_x: Optional[int] = None
        self.prev_y: Optional[int] = None
        self.fault_count = 0
        self.recovery_count = 0
        self.suppressed_count = 0

    def step(self, x_samples: Tuple[int, int, int], y_samples: Tuple[int, int, int], sel_low: bool = False) -> Optional[str]:
        p = self.profile
        if not p.joystick_enabled:
            self.health = "DISABLED"
            self.armed = False
            self.neutral_count = 0
            return None

        sx_lo, sx_hi = min(x_samples), max(x_samples)
        sy_lo, sy_hi = min(y_samples), max(y_samples)
        med_x = sum(x_samples) - sx_lo - sx_hi
        med_y = sum(y_samples) - sy_lo - sy_hi
        spread_x = sx_hi - sx_lo
        spread_y = sy_hi - sy_lo

        jump = self.prev_x is not None and (abs(med_x - self.prev_x) > 1600 or abs(med_y - self.prev_y) > 1600)
        self.prev_x, self.prev_y = med_x, med_y

        range_bad = (
            med_x < p.min_x - 250 or med_x > p.max_x + 250
            or med_y < p.min_y - 250 or med_y > p.max_y + 250
        )
        unstable = spread_x > 250 or spread_y > 250 or jump

        if range_bad:
            self.range_streak += 1
            self.suppressed_count += 1
            self.neutral_count = 0
            if self.range_streak >= 3 and self.health != "FAULT_RANGE":
                self.health = "FAULT_RANGE"
                self.fault_count += 1
                self.armed = False
        else:
            self.range_streak = 0

        if unstable:
            self.instability_streak += 1
            self.suppressed_count += 1
            self.neutral_count = 0
            self.pending_dir = None
            self.dir_confirm = 0
            if self.instability_streak >= 3 and self.health != "FAULT_UNSTABLE":
                self.health = "FAULT_UNSTABLE"
                self.fault_count += 1
                self.armed = False
        else:
            self.instability_streak = 0

        dx = (med_y - p.center_y) if p.swap_axes else (med_x - p.center_x)
        dy = (med_x - p.center_x) if p.swap_axes else (med_y - p.center_y)
        if p.invert_x:
            dx = -dx
        if p.invert_y:
            dy = -dy
        in_deadzone = abs(dx) <= p.deadzone and abs(dy) <= p.deadzone

        if self.health == "WARMING" or self.health.startswith("FAULT_"):
            if not range_bad and not unstable and in_deadzone and not sel_low:
                self.neutral_count += 1
                if self.neutral_count >= 10:
                    if self.health.startswith("FAULT_"):
                        self.recovery_count += 1
                    self.health = "OK"
                    self.armed = True
                    self.held_dir = None
                    self.hold_repeats = 0
            else:
                self.neutral_count = 0
            return None

        if range_bad or unstable:
            return None

        if sel_low:
            return "SELECT"

        direction = None
        if abs(dx) >= abs(dy):
            if dx < -p.trigger:
                direction = "LEFT"
            elif dx > p.trigger:
                direction = "RIGHT"
        else:
            if dy < -p.trigger:
                direction = "UP"
            elif dy > p.trigger:
                direction = "DOWN"

        if direction is None:
            self.pending_dir = None
            self.dir_confirm = 0
            if in_deadzone:
                self.armed = True
                self.held_dir = None
                self.hold_repeats = 0
            return None

        if direction == self.pending_dir:
            self.dir_confirm = min(10, self.dir_confirm + 1)
        else:
            self.pending_dir = direction
            self.dir_confirm = 1

        if self.armed and self.dir_confirm >= 2:
            self.armed = False
            self.held_dir = direction
            self.hold_repeats = 0
            return direction
        if self.held_dir == direction:
            if self.hold_repeats >= 12:
                self.health = "FAULT_STUCK"
                self.fault_count += 1
                self.suppressed_count += 1
                self.armed = False
                self.neutral_count = 0
                return None
            self.hold_repeats += 1
            return direction
        return None


def evaluate_bias_resistor_network(r_bias_ohm: float = 100_000.0, r_pot_ohm: float = 10_000.0, vcc: float = 3.3) -> dict:
    """Evaluate symmetric VCC/2 midpoint bias resistors (pull-up + pull-down) on ADC pins."""
    r_thev_bias = r_bias_ohm / 2.0
    # At 75% pot throw (3/4 VCC), pot source impedance is (0.25*0.75)*R_pot = 0.1875*R_pot
    r_thev_pot_75 = 0.1875 * r_pot_ohm
    v_75_unloaded = 0.75 * vcc
    v_mid = 0.5 * vcc
    v_75_loaded = v_75_unloaded - (v_75_unloaded - v_mid) * (r_thev_pot_75 / (r_thev_bias + r_thev_pot_75))
    counts_error_75 = abs(v_75_loaded - v_75_unloaded) / vcc * 4095.0
    quiescent_ua_per_axis = (vcc / (2.0 * r_bias_ohm)) * 1e6
    return {
        "r_pullup_ohm": r_bias_ohm,
        "r_pulldown_ohm": r_bias_ohm,
        "open_circuit_adc": 2048,
        "thevenin_bias_ohm": r_thev_bias,
        "loading_error_counts_at_75pct": round(counts_error_75, 1),
        "quiescent_ua_per_axis": round(quiescent_ua_per_axis, 1),
        "compatible_with_cal_defaults": counts_error_75 < 100.0,
    }
