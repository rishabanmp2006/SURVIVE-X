"""SURVIVE-X Compass Calibration & Diagnostics Framework.

Provides hard-iron bias offset correction, soft-iron scaling, raw sample collection,
quality validation, and persistent JSON storage for 3-axis magnetometers (e.g., QMC5883P).

CRITICAL SAFETY RULES:
1. Tilt compensation is NOT claimed or performed without a physically validated accelerometer.
2. The compass is NEVER marked calibrated until the operator completes physical calibration.
3. Uncalibrated or unreliable heading suspends directional guidance while allowing
   GNSS-only geodetic navigation to function normally.
"""
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import navigation as nav


def circular_mean_deg(angles: Sequence[float]) -> Optional[float]:
    """Compute circular mean of heading angles in degrees [0, 360)."""
    valid = [float(a) for a in angles if nav.finite_number(a)]
    if not valid:
        return None
    sin_sum = sum(math.sin(math.radians(a)) for a in valid)
    cos_sum = sum(math.cos(math.radians(a)) for a in valid)
    if abs(sin_sum) < 1e-9 and abs(cos_sum) < 1e-9:
        return None
    return math.degrees(math.atan2(sin_sum, cos_sum)) % 360.0


def circular_resultant_length(angles: Sequence[float]) -> float:
    """Mean resultant length R in [0, 1]; values near 1 indicate tight clustering."""
    valid = [float(a) for a in angles if nav.finite_number(a)]
    if not valid:
        return 0.0
    sin_sum = sum(math.sin(math.radians(a)) for a in valid) / len(valid)
    cos_sum = sum(math.cos(math.radians(a)) for a in valid) / len(valid)
    return math.hypot(sin_sum, cos_sum)


def compute_mounting_offset(measured_headings: Sequence[float], reference_heading_deg: float = 0.0) -> Tuple[Optional[float], str]:
    """Compute mounting offset in (-180, 180] so (measured + offset) == reference."""
    if not nav.finite_number(reference_heading_deg):
        return None, "Reference heading must be finite"
    valid = [float(a) for a in measured_headings if nav.finite_number(a)]
    if len(valid) < 3:
        return None, f"Insufficient alignment samples: {len(valid)} < 3"
    r_len = circular_resultant_length(valid)
    if r_len < 0.85:
        return None, f"Unstable alignment samples (spread R={r_len:.2f} < 0.85); hold device steady and level"
    mean_meas = circular_mean_deg(valid)
    if mean_meas is None:
        return None, "Unable to compute circular mean"
    offset = ((float(reference_heading_deg) - mean_meas + 180.0) % 360.0) - 180.0
    if offset == -180.0:
        offset = 180.0
    return round(offset, 2), "Mounting alignment computed"


class CompassCalibrator:
    """Manages raw magnetic vectors, hard-iron offsets, calibration quality, and persistence."""

    def __init__(self, cal_file: Optional[Path] = None):
        self.cal_file = Path(cal_file) if cal_file else None
        self.is_calibrated = False
        self.sample_count = 0
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.offset_z = 0.0
        self.scale_x = 1.0
        self.scale_y = 1.0
        self.scale_z = 1.0
        self.reverse_x = False
        self.reverse_y = False
        self.reverse_z = False
        self.swap_xy = False
        self.mounting_offset_deg = 0.0
        self.alignment_verified = False
        self.calibration_quality: Dict = {}
        self.sensor = "QMC5883P"
        self.provenance = "uncalibrated"
        self.min_x = float("inf")
        self.max_x = float("-inf")
        self.min_y = float("inf")
        self.max_y = float("-inf")
        self.min_z = float("inf")
        self.max_z = float("-inf")
        self.last_raw = (0.0, 0.0, 0.0)
        self.last_heading: Optional[float] = None
        self.sectors_hit: set[int] = set()
        self.calibrating: bool = False

        if self.cal_file and self.cal_file.is_file():
            self.load(self.cal_file)

    def begin_calibration(self):
        """Reset sample envelope to collect a fresh 360-degree level rotation."""
        if self.cal_file and self.cal_file.is_file():
            self.backup_calibration()
        self.sample_count = 0
        self.min_x = float("inf")
        self.max_x = float("-inf")
        self.min_y = float("inf")
        self.max_y = float("-inf")
        self.min_z = float("inf")
        self.max_z = float("-inf")
        self.sectors_hit = set()
        self.calibrating = True

    def cancel_calibration(self):
        """Cancel an in-progress calibration without overwriting any working profile."""
        self.calibrating = False
        self.sample_count = 0
        self.min_x = float("inf")
        self.max_x = float("-inf")
        self.min_y = float("inf")
        self.max_y = float("-inf")
        self.min_z = float("inf")
        self.max_z = float("-inf")
        self.sectors_hit = set()

    def coverage_progress(self) -> Tuple[int, int]:
        """Return (sectors_covered, total_sectors=8)."""
        return len(self.sectors_hit), 8

    def add_sample(self, x: float, y: float, z: float) -> Tuple[Optional[float], bool]:
        """
        Ingests a raw 3-axis magnetometer sample.
        Updates bounding envelope for calibration.
        Returns:
            (heading_deg, is_calibrated)
            where heading_deg is in [0.0, 360.0) magnetic degrees.
            If not calibrated, returns uncalibrated heading and is_calibrated=False.
        """
        if not (nav.finite_number(x) and nav.finite_number(y) and nav.finite_number(z)):
            return None, False

        self.last_raw = (float(x), float(y), float(z))
        self.sample_count += 1
        self.min_x = min(self.min_x, x)
        self.max_x = max(self.max_x, x)
        self.min_y = min(self.min_y, y)
        self.max_y = max(self.max_y, y)
        self.min_z = min(self.min_z, z)
        self.max_z = max(self.max_z, z)

        if self.max_x > self.min_x and self.max_y > self.min_y:
            cx = (self.max_x + self.min_x) / 2.0
            cy = (self.max_y + self.min_y) / 2.0
            if x != cx or y != cy:
                ang = math.degrees(math.atan2(y - cy, x - cx)) % 360.0
                self.sectors_hit.add(int(ang // 45) % 8)

        return self.measure(x, y, z)

    def calibrated_vector(self, x: float, y: float, z: float) -> Optional[Tuple[float, float, float]]:
        """Returns hard-iron and soft-iron corrected 3-axis vector (xc, yc, zc) if calibrated."""
        if not all(nav.finite_number(v) for v in (x, y, z)):
            return None
        if not self.is_calibrated:
            return (float(x), float(y), float(z))
        xc = (float(x) - self.offset_x) * self.scale_x * (-1.0 if self.reverse_x else 1.0)
        yc = (float(y) - self.offset_y) * self.scale_y * (-1.0 if self.reverse_y else 1.0)
        zc = (float(z) - self.offset_z) * self.scale_z * (-1.0 if self.reverse_z else 1.0)
        if self.swap_xy:
            xc, yc = yc, xc
        return (xc, yc, zc)

    def measure(self, x: float, y: float, z: float) -> Tuple[Optional[float], bool]:
        """Measure a horizontal vector without modifying the calibration envelope."""
        if not all(nav.finite_number(v) for v in (x, y, z)):
            return None, False
        self.last_raw = (float(x), float(y), float(z))
        vec = self.calibrated_vector(x, y, z)
        if vec is None:
            self.last_heading = None
            return None, False
        xc, yc, _ = vec
        if xc == 0.0 and yc == 0.0:
            self.last_heading = None
            return None, False
        offset = self.mounting_offset_deg if self.is_calibrated else 0.0
        self.last_heading = (math.degrees(math.atan2(yc, xc)) + offset) % 360.0
        return self.last_heading, self.is_calibrated

    def validate_calibration(self) -> Tuple[bool, str]:
        """Validates whether accumulated samples satisfy calibration quality requirements."""
        if self.sample_count < 24:
            return False, f"Insufficient samples: {self.sample_count} < 24 (rotate device in 360° figure-8)"
        span_x = self.max_x - self.min_x
        span_y = self.max_y - self.min_y
        if span_x < 80.0 or span_y < 80.0:
            return False, f"Insufficient field span: dx={span_x:.1f}, dy={span_y:.1f} (min 80 counts required)"
        ratio = min(span_x, span_y) / max(span_x, span_y)
        if ratio < 0.35:
            return False, f"Asymmetric magnetic field distortion (ratio {ratio:.2f} < 0.35)"
        return True, "Calibration quality verified"

    def complete_calibration(self, preserve_orientation: bool = True) -> Tuple[bool, str]:
        """Finalizes hard-iron offsets and soft-iron scaling factors from accumulated samples."""
        valid, msg = self.validate_calibration()
        if not valid:
            # Never overwrite an existing working calibration on incomplete data
            return False, msg

        self.offset_x = (self.max_x + self.min_x) / 2.0
        self.offset_y = (self.max_y + self.min_y) / 2.0
        self.offset_z = (self.max_z + self.min_z) / 2.0

        span_x = (self.max_x - self.min_x) / 2.0
        span_y = (self.max_y - self.min_y) / 2.0
        avg_span = (span_x + span_y) / 2.0
        self.scale_x = avg_span / span_x if span_x > 0 else 1.0
        self.scale_y = avg_span / span_y if span_y > 0 else 1.0
        self.scale_z = 1.0
        if not preserve_orientation:
            self.reverse_x = False
            self.reverse_y = False
            self.reverse_z = False
            self.swap_xy = False
            self.mounting_offset_deg = 0.0
            self.alignment_verified = False
        full_dx = self.max_x - self.min_x
        full_dy = self.max_y - self.min_y
        self.calibration_quality = {
            "sample_count": int(self.sample_count),
            "span_x": round(full_dx, 1),
            "span_y": round(full_dy, 1),
            "ratio": round(min(full_dx, full_dy) / max(full_dx, full_dy), 3) if max(full_dx, full_dy) > 0 else 0.0,
            "sectors_covered": len(self.sectors_hit),
        }
        self.provenance = "operator horizontal rotation"
        self.is_calibrated = True
        self.calibrating = False

        if self.cal_file:
            self.save(self.cal_file)
        return True, "Calibration completed successfully"

    def skip_alignment(self) -> Tuple[bool, str]:
        """Preserve existing orientation correction and mark absolute heading alignment as unverified."""
        if not self.is_calibrated:
            return False, "Complete magnetic calibration first"
        self.alignment_verified = False
        if self.cal_file:
            self.save(self.cal_file)
        return True, "Orientation preserved (alignment unverified)"

    def align_mounting_offset(self, measured_headings: Sequence[float], reference_heading_deg: float = 0.0) -> Tuple[bool, str]:
        """Set mounting_offset_deg from steady level samples pointed at a known magnetic reference."""
        if not self.is_calibrated:
            return False, "Complete magnetic calibration before mounting alignment"
        # Remove any previous mounting offset from the measured readings if already applied
        unaligned = [(float(h) - self.mounting_offset_deg) % 360.0 for h in measured_headings if nav.finite_number(h)]
        offset, msg = compute_mounting_offset(unaligned, reference_heading_deg)
        if offset is None:
            return False, msg
        self.mounting_offset_deg = offset
        self.alignment_verified = True
        self.provenance = "operator magnetic + mounting alignment"
        if self.cal_file:
            self.backup_calibration()
            self.save(self.cal_file)
        return True, f"Aligned (offset {offset:+.1f}°)"

    def backup_path(self) -> Optional[Path]:
        if not self.cal_file:
            return None
        return self.cal_file.with_suffix(self.cal_file.suffix + ".bak")

    def backup_calibration(self) -> bool:
        bkp = self.backup_path()
        if not bkp or not self.cal_file or not self.cal_file.is_file():
            return False
        try:
            bkp.write_bytes(self.cal_file.read_bytes())
            return True
        except OSError:
            return False

    def restore_backup(self) -> Tuple[bool, str]:
        bkp = self.backup_path()
        if not bkp or not bkp.is_file():
            return False, "No backup calibration profile found"
        if not self.load(bkp):
            return False, "Backup calibration profile is invalid"
        if self.cal_file:
            self.save(self.cal_file)
        return True, "Restored backup calibration"

    def save(self, path: Path):
        """Persists calibration parameters atomically to JSON."""
        target_path = Path(path)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "schema": 2,
            "sensor": self.sensor,
            "provenance": self.provenance,
            "is_calibrated": self.is_calibrated,
            "mounting_offset_deg": float(self.mounting_offset_deg),
            "offset_x": float(self.offset_x),
            "offset_y": float(self.offset_y),
            "offset_z": float(self.offset_z),
            "scale_x": float(self.scale_x),
            "scale_y": float(self.scale_y),
            "scale_z": float(self.scale_z),
            "reverse_x": bool(self.reverse_x),
            "reverse_y": bool(self.reverse_y),
            "reverse_z": bool(self.reverse_z),
            "swap_xy": bool(self.swap_xy),
            "alignment_verified": bool(self.alignment_verified),
            "calibration_quality": dict(self.calibration_quality),
        }
        with tempfile.NamedTemporaryFile(mode="w", dir=target_path.parent, delete=False) as tmp:
            try:
                json.dump(data, tmp, indent=2, allow_nan=False)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, target_path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def load(self, path: Path) -> bool:
        """Validate the complete profile before applying any parameter."""
        self.reset()
        try:
            target_path = Path(path)
            if not target_path.is_file():
                return False
            data = json.loads(target_path.read_text())
            if not isinstance(data, dict) or data.get("is_calibrated") is not True:
                return False

            # Backward-compatible upgrade for unversioned / Schema 1 files
            if "schema" not in data or data.get("schema") == 1:
                if "sample_count" in data:
                    count = data["sample_count"]
                    if type(count) is not int or count < 24:
                        return False
                    spans = []
                    for axis in "xyz":
                        lo = data.get("min_" + axis, float("nan"))
                        hi = data.get("max_" + axis, float("nan"))
                        if not all(nav.finite_number(v) for v in (lo, hi)) or hi < lo:
                            return False
                        spans.append(hi - lo)
                    if min(spans[:2]) < 80.0 or (min(spans[:2]) / max(spans[:2])) < 0.35:
                        return False
                data.setdefault("sensor", "QMC5883P")
                data.setdefault("provenance", "legacy horizontal calibration")
                data.setdefault("reverse_x", False)
                data.setdefault("reverse_y", False)
                data.setdefault("reverse_z", False)
                data.setdefault("mounting_offset_deg", 0.0)
                data.setdefault("scale_z", 1.0)
                data.setdefault("offset_z", 0.0)
                data["schema"] = 2

            if (type(data["schema"]) is not int or data["schema"] != 2 or data["sensor"] != self.sensor
                    or not isinstance(data["provenance"], str) or not data["provenance"].strip()):
                return False

            params = {"provenance": data["provenance"]}
            for axis in "xyz":
                for prefix in ("offset_", "scale_", "reverse_"):
                    key = prefix + axis
                    if key not in data:
                        return False
                    value = data[key]
                    if prefix == "reverse_":
                        if type(value) is not bool:
                            return False
                    elif prefix == "scale_":
                        if not nav.finite_number(value) or not (0 < value <= 65535):
                            return False
                    elif prefix == "offset_":
                        if not nav.finite_number(value) or not (-32768 <= value <= 32767):
                            return False
                    params[key] = value

            angle = data.get("mounting_offset_deg", 0.0)
            if not nav.finite_number(angle) or abs(angle) > 360.0:
                return False
            swap_xy = data.get("swap_xy", False)
            if type(swap_xy) is not bool:
                return False
            alignment_verified = data.get("alignment_verified", "mounting alignment" in str(data.get("provenance", "")).lower())
            if type(alignment_verified) is not bool:
                return False
            quality = data.get("calibration_quality", {})
            if not isinstance(quality, dict):
                quality = {}

            self.reset()
            self.__dict__.update(
                params,
                mounting_offset_deg=float(angle),
                swap_xy=swap_xy,
                alignment_verified=alignment_verified,
                calibration_quality=quality,
                is_calibrated=True,
            )
            return True
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            self.reset()
            return False

    def reset(self):
        """Resets calibration state and sample envelope."""
        self.is_calibrated = False
        self.sample_count = 0
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.offset_z = 0.0
        self.scale_x = 1.0
        self.scale_y = 1.0
        self.scale_z = 1.0
        self.reverse_x = False
        self.reverse_y = False
        self.reverse_z = False
        self.swap_xy = False
        self.mounting_offset_deg = 0.0
        self.alignment_verified = False
        self.calibration_quality = {}
        self.min_x = float("inf")
        self.max_x = float("-inf")
        self.min_y = float("inf")
        self.max_y = float("-inf")
        self.min_z = float("inf")
        self.max_z = float("-inf")
        self.provenance = "uncalibrated"
        self.last_heading = None

    def diagnostics(self) -> Dict:
        """Returns magnetic heading diagnostics dictionary."""
        span_x = (self.max_x - self.min_x) if self.max_x > self.min_x else 0.0
        span_y = (self.max_y - self.min_y) if self.max_y > self.min_y else 0.0
        return {
            "calibrated": self.is_calibrated,
            "provenance": self.provenance,
            "samples": self.sample_count,
            "last_raw": self.last_raw,
            "heading_deg": round(self.last_heading, 1) if self.last_heading is not None else None,
            "offset": (round(self.offset_x, 1), round(self.offset_y, 1), round(self.offset_z, 1)),
            "scale": (round(self.scale_x, 3), round(self.scale_y, 3)),
            "scale_z": round(self.scale_z, 3),
            "reverse": (self.reverse_x, self.reverse_y, self.reverse_z),
            "swap_xy": self.swap_xy,
            "mounting_offset_deg": round(self.mounting_offset_deg, 1),
            "alignment_verified": self.alignment_verified,
            "calibration_quality": dict(self.calibration_quality),
            "span_x": round(span_x, 1),
            "span_y": round(span_y, 1),
        }
