"""QMC5883P 3-axis hard-iron / soft-iron calibration & reliability assessment.

Coordinate & Heading Convention (Stage 6.6.4.1):
- Raw sensor axes (x, y, z) from QMC5883P are signed 16-bit counts in sensor frame.
- Hard-iron + soft-iron correction computes horizontal calibrated vector:
      dx = x - offset_x
      dy = y - offset_y
      xc = dx * scale_x + dy * cross_xy
      yc = dx * cross_xy + dy * scale_y
      (then optional reverse_x, reverse_y sign flips and optional swap_xy exchange)
- Azimuth heading in [0.0, 360.0) degrees increases clockwise from Magnetic North:
      heading = (degrees(atan2(yc, xc)) + mounting_offset_deg) % 360.0
- Hardware caveat: Arduino UNO Q currently has no working tilt accelerometer, so
  level horizontal orientation is required during calibration and runtime use.
"""

from __future__ import annotations

import json
import math
import os
import statistics
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import navigation as nav

MAX_RAW_MAG_COUNT = 32767.0
SECTOR_NAMES = ("E", "NE", "N", "NW", "W", "SW", "S", "SE")


def circular_mean_deg(angles: Sequence[float]) -> Optional[float]:
    """Compute circular mean angle in [0.0, 360.0) handling 359 <-> 0 wraparound."""
    vals = [float(a) for a in angles if nav.finite_number(a)]
    if not vals:
        return None
    sin_sum = sum(math.sin(math.radians(a)) for a in vals)
    cos_sum = sum(math.cos(math.radians(a)) for a in vals)
    if math.hypot(sin_sum, cos_sum) < 1e-6:
        return None
    return math.degrees(math.atan2(sin_sum, cos_sum)) % 360.0


def _angular_diff_deg(a: float, b: float) -> float:
    return (float(a) - float(b) + 180.0) % 360.0 - 180.0


def compute_mounting_offset(
    measured_headings: Sequence[float],
    reference_heading_deg: float = 0.0,
    max_spread_deg: float = 15.0,
) -> Tuple[Optional[float], str]:
    """Compute mounting_offset_deg from steady samples pointed at reference_heading_deg."""
    vals = [float(a) % 360.0 for a in measured_headings if nav.finite_number(a)]
    if len(vals) < 3:
        return None, "Need at least 3 compass samples while pointing at reference"
    mean = circular_mean_deg(vals)
    if mean is None:
        return None, "Compass readings unstable during alignment"
    spread = max(abs(_angular_diff_deg(a, mean)) for a in vals)
    if spread > max_spread_deg:
        return None, f"Readings shifted {spread:.1f} deg; hold steady and retry"
    offset = ((float(reference_heading_deg) - mean + 180.0) % 360.0) - 180.0
    return round(offset, 2), f"Mounting offset calibrated to {offset:+.1f} deg"


def _solve_linear(mat: List[List[float]], rhs: List[float]) -> Optional[List[float]]:
    """Solve small dense linear system A x = rhs using partial-pivot Gauss-Jordan."""
    n = len(rhs)
    aug = [list(mat[i]) + [rhs[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[piv][col]) < 1e-11:
            return None
        aug[col], aug[piv] = aug[piv], aug[col]
        inv = 1.0 / aug[col][col]
        for j in range(col, n + 1):
            aug[col][j] *= inv
        for r in range(n):
            if r != col and aug[r][col] != 0.0:
                fac = aug[r][col]
                for j in range(col, n + 1):
                    aug[r][j] -= fac * aug[col][j]
    return [aug[i][n] for i in range(n)]


def _fit_2d_ellipse(points: Sequence[Tuple[float, float]]) -> Optional[Dict[str, float]]:
    """Fit centered 2D ellipse in pure Python returning hard-iron & soft-iron parameters."""
    if len(points) < 10:
        return None
    mx = sum(p[0] for p in points) / len(points)
    my = sum(p[1] for p in points) / len(points)
    sx = max(math.sqrt(sum((p[0] - mx) ** 2 for p in points) / len(points)), 1.0)
    sy = max(math.sqrt(sum((p[1] - my) ** 2 for p in points) / len(points)), 1.0)
    scale_norm = max(sx, sy)

    # Fit b*v^2 + c*u*v + d*u + e*v + f = -u^2
    ata = [[0.0] * 5 for _ in range(5)]
    atb = [0.0] * 5
    for px, py in points:
        u = (px - mx) / scale_norm
        v = (py - my) / scale_norm
        row = (v * v, u * v, u, v, 1.0)
        y_rhs = -(u * u)
        for i in range(5):
            atb[i] += row[i] * y_rhs
            for j in range(5):
                ata[i][j] += row[i] * row[j]

    sol = _solve_linear(ata, atb)
    if sol is None:
        return None
    b_val, c_val, d_val, e_val, f_val = sol
    a_val = 1.0
    disc = 4.0 * a_val * b_val - c_val * c_val
    if disc <= 1e-6 or b_val <= 1e-4:
        return None

    u0 = (c_val * e_val - 2.0 * b_val * d_val) / disc
    v0 = (c_val * d_val - 2.0 * a_val * e_val) / disc
    rhs = -(a_val * u0 * u0 + c_val * u0 * v0 + b_val * v0 * v0 + d_val * u0 + e_val * v0 + f_val)
    if rhs <= 1e-6:
        return None

    q11 = a_val / rhs
    q12 = (c_val * 0.5) / rhs
    q22 = b_val / rhs
    trace = q11 + q22
    det = q11 * q22 - q12 * q12
    rad_disc = trace * trace - 4.0 * det
    if det <= 1e-8 or rad_disc < 0.0:
        return None
    sq_disc = math.sqrt(rad_disc)
    lam1 = 0.5 * (trace + sq_disc)
    lam2 = 0.5 * (trace - sq_disc)
    if lam1 <= 1e-8 or lam2 <= 1e-8:
        return None

    semi_minor = scale_norm / math.sqrt(lam1)
    semi_major = scale_norm / math.sqrt(lam2)
    if semi_minor <= 15.0 or semi_major / semi_minor > 3.0:
        return None

    # Principal symmetric whitening matrix Q^(1/2) scaled by geometric-mean radius
    r_geo = math.sqrt(semi_major * semi_minor)
    s1 = math.sqrt(lam1)
    s2 = math.sqrt(lam2)
    denom = s1 + s2
    w11 = (q11 + s1 * s2) / denom * (r_geo / scale_norm)
    w12 = q12 / denom * (r_geo / scale_norm)
    w22 = (q22 + s1 * s2) / denom * (r_geo / scale_norm)

    # Zero out tiny numerical shear so axis-aligned circles remain pure diagonal scaling
    if abs(w12) < 0.02 * min(w11, w22):
        det_w = max(w11 * w22, 1e-9)
        norm_diag = math.sqrt(w11 * w22) / math.sqrt(det_w)
        w11 *= norm_diag
        w22 *= norm_diag
        w12 = 0.0

    return {
        "offset_x": mx + scale_norm * u0,
        "offset_y": my + scale_norm * v0,
        "scale_x": w11,
        "scale_y": w22,
        "cross_xy": w12,
        "semi_major": semi_major,
        "semi_minor": semi_minor,
        "r_geo": r_geo,
    }


def _apply_xy_transform(
    x: float,
    y: float,
    offset_x: float,
    offset_y: float,
    scale_x: float,
    scale_y: float,
    cross_xy: float,
    reverse_x: bool,
    reverse_y: bool,
    swap_xy: bool,
) -> Tuple[float, float]:
    dx = x - offset_x
    dy = y - offset_y
    xc = dx * scale_x + dy * cross_xy
    yc = dx * cross_xy + dy * scale_y
    if reverse_x:
        xc = -xc
    if reverse_y:
        yc = -yc
    if swap_xy:
        xc, yc = yc, xc
    return xc, yc


class CompassCalibrator:
    """Manages 3-axis QMC5883P calibration, fit verification, persistence, and disturbance gating."""

    DEFAULT_FILENAME = "compass_cal.json"

    def __init__(self, cal_file: Optional[Path] = None):
        self.cal_file = Path(cal_file) if cal_file else None
        self.schema = 2
        self.sensor = "QMC5883P"
        self.provenance = "uncalibrated"
        self.reset()
        if self.cal_file and self.cal_file.is_file():
            self.load(self.cal_file)

    def reset(self) -> None:
        self.is_calibrated = False
        self.provenance = "uncalibrated"
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.offset_z = 0.0
        self.scale_x = 1.0
        self.scale_y = 1.0
        self.scale_z = 1.0
        self.cross_xy = 0.0
        self.reverse_x = False
        self.reverse_y = False
        self.reverse_z = False
        self.swap_xy = False
        self.mounting_offset_deg = 0.0
        self.alignment_verified = False
        self.ref_field_mag = 0.0
        self.cal_status = "UNVERIFIED"
        self.calibration_quality: Dict[str, object] = {}
        self.min_x = float("inf")
        self.max_x = float("-inf")
        self.min_y = float("inf")
        self.max_y = float("-inf")
        self.min_z = float("inf")
        self.max_z = float("-inf")
        self.calibrating = False
        self.sample_count = 0
        self.sectors_hit: set[int] = set()
        self._raw_samples: List[Tuple[float, float, float]] = []
        self.last_raw = (0.0, 0.0, 0.0)
        self._reset_runtime_monitor()

    def _reset_runtime_monitor(self) -> None:
        self._disturbed = False
        self._disturbance_reason = ""
        self._bad_streak = 0
        self._good_streak = 0
        self._last_field_mag: Optional[float] = None
        self._mag_history: List[float] = []

    def begin_calibration(self) -> None:
        self.min_x = self.min_y = self.min_z = float("inf")
        self.max_x = self.max_y = self.max_z = float("-inf")
        self.calibrating = True
        self.sample_count = 0
        self.sectors_hit = set()
        self._raw_samples = []

    def cancel_calibration(self) -> None:
        self.calibrating = False

    def _filter_inliers(
        self, samples: Sequence[Tuple[float, float, float]]
    ) -> Tuple[List[Tuple[float, float, float]], List[Tuple[float, float, float]]]:
        """Reject transient magnetic spikes via robust MAD radial filter without dropping circle geometry."""
        if len(samples) < 12:
            return list(samples), []
        fit = _fit_2d_ellipse([(s[0], s[1]) for s in samples])
        if fit is not None:
            cx, cy = fit["offset_x"], fit["offset_y"]
        else:
            xs = sorted(s[0] for s in samples)
            ys = sorted(s[1] for s in samples)
            cx = 0.5 * (xs[0] + xs[-1])
            cy = 0.5 * (ys[0] + ys[-1])
        radii = [math.hypot(s[0] - cx, s[1] - cy) for s in samples]
        med_r = statistics.median(radii)
        if med_r < 20.0:
            return list(samples), []
        abs_devs = [abs(r - med_r) for r in radii]
        mad = statistics.median(abs_devs) * 1.4826
        tol = max(3.5 * mad, 0.48 * med_r)
        inliers = [s for s, dev in zip(samples, abs_devs) if dev <= tol]
        outliers = [s for s, dev in zip(samples, abs_devs) if dev > tol]
        if len(inliers) < 24 and len(samples) >= 24:
            # Never prune below minimum sample threshold if all samples are moderately noisy
            return list(samples), []
        return inliers, outliers

    def _evaluate_candidate(
        self,
        samples: Sequence[Tuple[float, float, float]],
        reverse_x: bool,
        reverse_y: bool,
        swap_xy: bool,
    ) -> Tuple[bool, str, Optional[Dict[str, object]]]:
        if len(samples) < 24:
            return False, f"Need at least 24 samples while rotating 360 deg ({len(samples)}/24)", None

        inliers, outliers = self._filter_inliers(samples)
        if len(inliers) < 24:
            return False, f"Too many outlier spikes; collect >= 24 steady samples ({len(inliers)}/24)", None

        ixs = [s[0] for s in inliers]
        iys = [s[1] for s in inliers]
        izs = [s[2] for s in inliers]
        dx = max(ixs) - min(ixs)
        dy = max(iys) - min(iys)
        if dx < 80.0 or dy < 80.0:
            return False, "Rotate slowly 360 deg in all horizontal directions", None
        raw_ratio = min(dx, dy) / max(dx, dy)
        if raw_ratio < 0.35:
            return False, "Incomplete rotation arc; continue rotating smoothly", None

        fit = _fit_2d_ellipse([(x, y) for x, y, _ in inliers])
        if fit is None:
            return False, "Calibration fit unstable; keep flat away from metal and retry", None

        cx = fit["offset_x"]
        cy = fit["offset_y"]
        sx = fit["scale_x"]
        sy = fit["scale_y"]
        cross_xy = fit["cross_xy"]

        corrected = [
            _apply_xy_transform(x, y, cx, cy, sx, sy, cross_xy, reverse_x, reverse_y, swap_xy)
            for x, y, _ in inliers
        ]
        mags = [math.hypot(xc, yc) for xc, yc in corrected]
        ref_mag = statistics.median(mags)
        if ref_mag < 40.0:
            return False, "Magnetic field too weak or sensor saturated; move away from metal", None

        angles_deg = sorted(math.degrees(math.atan2(yc, xc)) % 360.0 for xc, yc in corrected)
        sector_mags: Dict[int, List[float]] = {i: [] for i in range(8)}
        for (xc, yc), m in zip(corrected, mags):
            sec = int((math.degrees(math.atan2(yc, xc)) % 360.0) // 45.0) % 8
            sector_mags[sec].append(m)

        covered = sorted(sec for sec, vals in sector_mags.items() if vals)
        missing = [i for i in range(8) if i not in covered]
        if missing:
            miss_names = ", ".join(SECTOR_NAMES[i] for i in missing[:3])
            return False, f"Incomplete 360 deg circle ({len(covered)}/8 sectors; missing {miss_names})", {
                "sectors_covered": covered,
                "missing_sectors": missing,
            }

        gaps = [angles_deg[i + 1] - angles_deg[i] for i in range(len(angles_deg) - 1)]
        gaps.append(360.0 - angles_deg[-1] + angles_deg[0])
        max_gap = max(gaps)
        if max_gap > 75.0:
            return False, f"Rotation has {max_gap:.0f} deg gap; sweep smoothly through all directions", {
                "sectors_covered": covered,
                "missing_sectors": missing,
                "max_gap_deg": max_gap,
            }

        rms_res = math.sqrt(sum((m - ref_mag) ** 2 for m in mags) / len(mags))
        residual_pct = (rms_res / ref_mag) * 100.0
        if residual_pct > 25.0:
            return False, f"Distorted magnetic field (residual {residual_pct:.0f}%); move away from metal", {
                "sectors_covered": covered,
                "residual_rms_pct": residual_pct,
            }

        sec_medians = [statistics.median(sector_mags[i]) for i in range(8)]
        sec_spread_ratio = max(sec_medians) / max(1e-6, min(sec_medians))
        if sec_spread_ratio > 1.75:
            return False, f"Asymmetric field bias across quadrants ({sec_spread_ratio:.1f}x); retry away from metal", {
                "sectors_covered": covered,
                "residual_rms_pct": residual_pct,
            }

        z_min, z_max = min(izs), max(izs)
        dz = z_max - z_min
        avg_span = 0.5 * (dx + dy)
        scale_z = (avg_span / dz) if dz > 20.0 else 1.0

        return True, "Calibration fit verified (8/8 sectors)", {
            "offset_x": cx,
            "offset_y": cy,
            "offset_z": 0.5 * (z_min + z_max),
            "scale_x": sx,
            "scale_y": sy,
            "scale_z": scale_z,
            "cross_xy": cross_xy,
            "ref_field_mag": ref_mag,
            "quality": {
                "sample_count": int(len(samples)),
                "inlier_count": int(len(inliers)),
                "outlier_count": int(len(outliers)),
                "span_x": round(dx, 1),
                "span_y": round(dy, 1),
                "ratio": round(raw_ratio, 3),
                "post_ratio": round(fit["semi_minor"] / fit["semi_major"], 3),
                "sectors_covered": 8,
                "missing_sectors": [],
                "max_gap_deg": round(max_gap, 1),
                "residual_rms_pct": round(residual_pct, 2),
                "sector_balance": round(sec_spread_ratio, 3),
                "ref_field_mag": round(ref_mag, 1),
            },
        }

    def add_sample(self, x: float, y: float, z: float = 0.0) -> Tuple[Optional[float], bool]:
        if not (nav.finite_number(x) and nav.finite_number(y) and nav.finite_number(z)):
            return None, False
        fx, fy, fz = float(x), float(y), float(z)
        if abs(fx) > MAX_RAW_MAG_COUNT or abs(fy) > MAX_RAW_MAG_COUNT or abs(fz) > MAX_RAW_MAG_COUNT:
            return None, False
        if fx == 0.0 and fy == 0.0 and fz == 0.0:
            return None, False
        self.last_raw = (fx, fy, fz)

        if len(self._raw_samples) >= 1500:
            self._raw_samples.pop(0)
        self._raw_samples.append((fx, fy, fz))
        self.sample_count += 1
        self.min_x = min(self.min_x, fx)
        self.max_x = max(self.max_x, fx)
        self.min_y = min(self.min_y, fy)
        self.max_y = max(self.max_y, fy)
        self.min_z = min(self.min_z, fz)
        self.max_z = max(self.max_z, fz)

        # Estimate current corrected center dynamically for live 8-sector indicator
        self.sectors_hit = self._compute_live_sectors()
        return self.measure(fx, fy, fz)

    def _compute_live_sectors(self) -> set[int]:
        pts = self._raw_samples
        if len(pts) < 4:
            return set()
        inliers, _ = self._filter_inliers(pts)
        fit = _fit_2d_ellipse([(p[0], p[1]) for p in inliers]) if len(inliers) >= 12 else None
        if fit is not None:
            cx, cy = fit["offset_x"], fit["offset_y"]
            sx, sy, cross_xy = fit["scale_x"], fit["scale_y"], fit["cross_xy"]
        else:
            ixs = [p[0] for p in inliers]
            iys = [p[1] for p in inliers]
            cx = 0.5 * (min(ixs) + max(ixs))
            cy = 0.5 * (min(iys) + max(iys))
            sx = sy = 1.0
            cross_xy = 0.0

        hit: set[int] = set()
        for px, py, _ in inliers:
            xc, yc = _apply_xy_transform(
                px, py, cx, cy, sx, sy, cross_xy, self.reverse_x, self.reverse_y, self.swap_xy
            )
            if abs(xc) > 20.0 or abs(yc) > 20.0:
                ang = math.degrees(math.atan2(yc, xc)) % 360.0
                hit.add(int(ang // 45.0) % 8)
        return hit

    def coverage_progress(self) -> Tuple[int, int]:
        """Return (sectors_covered, total_sectors) for calibration wizard UI."""
        return len(self.sectors_hit), 8

    def missing_sectors(self) -> List[str]:
        return [SECTOR_NAMES[i] for i in range(8) if i not in self.sectors_hit]

    def validate_calibration(self) -> Tuple[bool, str]:
        """Validate whether collected samples form a complete, physically sound 8-sector ellipse."""
        ok, msg, _ = self._evaluate_candidate(
            self._raw_samples, self.reverse_x, self.reverse_y, self.swap_xy
        )
        return ok, msg

    def complete_calibration(self, preserve_orientation: bool = True) -> Tuple[bool, str]:
        ok, msg, info = self._evaluate_candidate(
            self._raw_samples,
            self.reverse_x if preserve_orientation else False,
            self.reverse_y if preserve_orientation else False,
            self.swap_xy if preserve_orientation else False,
        )
        if not ok or not info:
            return False, msg

        self.offset_x = float(info["offset_x"])
        self.offset_y = float(info["offset_y"])
        self.offset_z = float(info["offset_z"])
        self.scale_x = float(info["scale_x"])
        self.scale_y = float(info["scale_y"])
        self.scale_z = float(info["scale_z"])
        self.cross_xy = float(info["cross_xy"])
        self.ref_field_mag = float(info["ref_field_mag"])
        if not preserve_orientation:
            self.reverse_x = False
            self.reverse_y = False
            self.reverse_z = False
            self.swap_xy = False
            self.mounting_offset_deg = 0.0
            self.alignment_verified = False

        self.calibration_quality = dict(info["quality"])  # type: ignore[arg-type]
        self.sectors_hit = set(range(8))
        self.provenance = "operator horizontal rotation (ellipse-verified)"
        self.cal_status = "VERIFIED"
        self.is_calibrated = True
        self.calibrating = False
        self._reset_runtime_monitor()
        if self.cal_file:
            if self.cal_file.is_file():
                self.backup_calibration()
            self.save(self.cal_file)
        return True, "Calibration completed successfully (8/8 sectors)"

    def skip_alignment(self) -> Tuple[bool, str]:
        """Preserve existing orientation correction and mark absolute heading alignment as unverified."""
        if not self.is_calibrated:
            return False, "Complete magnetic calibration first"
        self.alignment_verified = False
        if self.cal_file:
            self.save(self.cal_file)
        return True, "Orientation preserved (alignment unverified)"

    def align_mounting_offset(
        self, measured_headings: Sequence[float], reference_heading_deg: float = 0.0
    ) -> Tuple[bool, str]:
        """Set mounting_offset_deg from steady level samples pointed at a known magnetic reference."""
        if not self.is_calibrated:
            return False, "Complete magnetic calibration before alignment"
        if self._disturbed:
            return False, f"Cannot align during disturbance ({self._disturbance_reason})"
        offset, msg = compute_mounting_offset(measured_headings, reference_heading_deg)
        if offset is None:
            return False, msg
        self.mounting_offset_deg = offset
        self.alignment_verified = True
        self.provenance = "operator magnetic + mounting alignment"
        if self.cal_file:
            self.backup_calibration()
            self.save(self.cal_file)
        return True, msg

    def calibrated_vector(self, x: float, y: float, z: float = 0.0) -> Optional[Tuple[float, float, float]]:
        """Return axis-corrected calibrated magnetic vector (xc, yc, zc)."""
        if not (nav.finite_number(x) and nav.finite_number(y) and nav.finite_number(z)):
            return None
        if not self.is_calibrated:
            return (float(x), float(y), float(z))
        xc, yc = _apply_xy_transform(
            float(x), float(y),
            self.offset_x, self.offset_y,
            self.scale_x, self.scale_y, self.cross_xy,
            self.reverse_x, self.reverse_y, self.swap_xy,
        )
        zc = (float(z) - self.offset_z) * self.scale_z
        if self.reverse_z:
            zc = -zc
        return xc, yc, zc

    def _update_disturbance_state(self, field_mag_xy: float) -> Tuple[bool, str]:
        """Update persistent magnetic disturbance monitor with hysteresis & recovery."""
        # Track recent baseline even for legacy profiles without stored ref_field_mag
        if self.ref_field_mag > 0.0:
            ref = self.ref_field_mag
            ratio = field_mag_xy / ref
            step_bad = (
                self._last_field_mag is not None
                and abs(field_mag_xy - self._last_field_mag) > 0.85 * ref
            )
            self._last_field_mag = field_mag_xy
            severe = ratio < 0.25 or ratio > 3.0
            out_of_band = ratio < 0.45 or ratio > 2.1 or step_bad
            in_recover_band = 0.55 <= ratio <= 1.85 and not step_bad

            if severe:
                self._bad_streak += 2
                self._good_streak = 0
                reason = "WEAK_FIELD" if ratio < 0.45 else "STRONG_DISTURBANCE"
                self._disturbed = True
                self._disturbance_reason = reason
            elif out_of_band:
                self._bad_streak += 1
                self._good_streak = 0
                if self._bad_streak >= 3:
                    self._disturbed = True
                    self._disturbance_reason = (
                        "FIELD_JUMP" if step_bad else ("WEAK_FIELD" if ratio < 0.45 else "STRONG_DISTURBANCE")
                    )
            elif in_recover_band:
                self._good_streak += 1
                self._bad_streak = 0
                if self._disturbed and self._good_streak >= 5:
                    self._disturbed = False
                    self._disturbance_reason = ""
            else:
                # Hysteresis deadband between trip and recovery
                self._bad_streak = max(0, self._bad_streak - 1)
            return self._disturbed, self._disturbance_reason

        # Legacy/unverified calibration fallback: detect extreme spikes/collapse using rolling median
        if field_mag_xy < 25.0:
            self._bad_streak += 2
            self._good_streak = 0
            self._disturbed = True
            self._disturbance_reason = "WEAK_FIELD"
            return True, "WEAK_FIELD"

        if len(self._mag_history) >= 5:
            med = statistics.median(self._mag_history)
            ratio = field_mag_xy / max(1.0, med)
            if ratio < 0.40 or ratio > 2.3:
                self._bad_streak += 1
                self._good_streak = 0
                if self._bad_streak >= 3:
                    self._disturbed = True
                    self._disturbance_reason = "STRONG_DISTURBANCE" if ratio > 2.3 else "WEAK_FIELD"
                return self._disturbed, self._disturbance_reason

        self._good_streak += 1
        self._bad_streak = 0
        if not self._disturbed or self._good_streak >= 5:
            self._disturbed = False
            self._disturbance_reason = ""
            self._mag_history.append(field_mag_xy)
            if len(self._mag_history) > 32:
                self._mag_history.pop(0)
        return self._disturbed, self._disturbance_reason

    def assess_sample(self, x: float, y: float, z: float = 0.0) -> Dict[str, object]:
        """Compute calibrated heading + field magnitude + disturbance assessment."""
        vec = self.calibrated_vector(x, y, z)
        if vec is None:
            return {
                "heading_deg": None,
                "is_calibrated": False,
                "corrected": None,
                "field_mag_xy": None,
                "field_mag_3d": None,
                "ref_field_mag": self.ref_field_mag or None,
                "mag_ratio": None,
                "disturbance": True,
                "disturbance_reason": "INVALID_SAMPLE",
                "cal_status": self.cal_status,
                "alignment_verified": self.alignment_verified,
            }
        xc, yc, zc = vec
        mag_xy = math.hypot(xc, yc)
        mag_3d = math.sqrt(xc * xc + yc * yc + zc * zc)
        if mag_xy < 1e-6:
            return {
                "heading_deg": None,
                "is_calibrated": False,
                "corrected": vec,
                "field_mag_xy": 0.0,
                "field_mag_3d": mag_3d,
                "ref_field_mag": self.ref_field_mag or None,
                "mag_ratio": 0.0 if self.ref_field_mag > 0 else None,
                "disturbance": True,
                "disturbance_reason": "NEAR_ZERO_FIELD",
                "cal_status": self.cal_status,
                "alignment_verified": self.alignment_verified,
            }
        heading = (math.degrees(math.atan2(yc, xc)) + self.mounting_offset_deg) % 360.0
        disturbed, reason = self._update_disturbance_state(mag_xy) if self.is_calibrated else (False, "")
        ratio = (mag_xy / self.ref_field_mag) if self.ref_field_mag > 0.0 else None
        return {
            "heading_deg": heading,
            "is_calibrated": self.is_calibrated,
            "corrected": vec,
            "field_mag_xy": mag_xy,
            "field_mag_3d": mag_3d,
            "ref_field_mag": self.ref_field_mag or None,
            "mag_ratio": ratio,
            "disturbance": disturbed,
            "disturbance_reason": reason,
            "cal_status": self.cal_status if self.is_calibrated else "UNCALIBRATED",
            "alignment_verified": bool(self.alignment_verified),
        }

    def measure(self, x: float, y: float, z: float = 0.0) -> Tuple[Optional[float], bool]:
        """Convert raw (x, y, z) reading into (heading_deg, is_calibrated)."""
        vec = self.calibrated_vector(x, y, z)
        if vec is None:
            return None, False
        xc, yc, _ = vec
        if abs(xc) < 1e-6 and abs(yc) < 1e-6:
            return None, False
        heading = (math.degrees(math.atan2(yc, xc)) + self.mounting_offset_deg) % 360.0
        return heading, self.is_calibrated

    def save(self, path: Optional[Path] = None) -> Path:
        target_path = Path(path) if path else self.cal_file
        if not target_path:
            raise ValueError("No calibration path configured")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": 2,
            "sensor": self.sensor,
            "provenance": self.provenance,
            "cal_status": self.cal_status if self.is_calibrated else "UNCALIBRATED",
            "is_calibrated": self.is_calibrated,
            "offset_x": round(self.offset_x, 4),
            "offset_y": round(self.offset_y, 4),
            "offset_z": round(self.offset_z, 4),
            "scale_x": round(self.scale_x, 6),
            "scale_y": round(self.scale_y, 6),
            "scale_z": round(self.scale_z, 6),
            "cross_xy": round(self.cross_xy, 6),
            "mounting_offset_deg": round(self.mounting_offset_deg, 2),
            "reverse_x": bool(self.reverse_x),
            "reverse_y": bool(self.reverse_y),
            "reverse_z": bool(self.reverse_z),
            "swap_xy": bool(self.swap_xy),
            "alignment_verified": bool(self.alignment_verified),
            "ref_field_mag": round(self.ref_field_mag, 2),
            "calibration_quality": dict(self.calibration_quality),
        }
        with tempfile.NamedTemporaryFile(mode="w", dir=target_path.parent, delete=False) as tmp:
            try:
                json.dump(payload, tmp, indent=2)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp_name = tmp.name
            except Exception:
                os.unlink(tmp.name)
                raise
        os.replace(tmp_name, target_path)
        if self.cal_file is None:
            self.cal_file = target_path
        return target_path

    def backup_path(self, path: Optional[Path] = None) -> Optional[Path]:
        target = Path(path) if path else self.cal_file
        if not target:
            return None
        return target.with_name(target.name + ".bak")

    def backup_calibration(self, path: Optional[Path] = None) -> bool:
        bkp = self.backup_path(path)
        src = Path(path) if path else self.cal_file
        if not bkp or not src or not src.is_file():
            return False
        try:
            with tempfile.NamedTemporaryFile(mode="wb", dir=bkp.parent, delete=False) as tmp:
                tmp.write(src.read_bytes())
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp_name = tmp.name
            os.replace(tmp_name, bkp)
            return True
        except OSError:
            return False

    def restore_backup(self, path: Optional[Path] = None) -> Tuple[bool, str]:
        bak = self.backup_path(path)
        if not bak or not bak.is_file():
            return False, "No backup compass calibration found"
        if not self.load(bak):
            return False, "Backup calibration file invalid"
        if self.cal_file:
            self.save(self.cal_file)
        return True, "Restored previous compass calibration"

    def load(self, path: Optional[Path] = None) -> bool:
        target_path = Path(path) if path else self.cal_file
        if not target_path or not target_path.is_file():
            return False
        try:
            data = json.loads(target_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("is_calibrated") is not True:
                return False

            schema = data.get("schema", 1)
            if schema not in (1, 2):
                return False

            if schema == 1:
                min_x, max_x = data["min_x"], data["max_x"]
                min_y, max_y = data["min_y"], data["max_y"]
                min_z, max_z = data.get("min_z", 0.0), data.get("max_z", 0.0)
                if not all(nav.finite_number(v) for v in (min_x, max_x, min_y, max_y, min_z, max_z)):
                    return False
                off_x = data["offset_x"]
                off_y = data["offset_y"]
                off_z = data.get("offset_z", 0.0)
                sc_x = data["scale_x"]
                sc_y = data["scale_y"]
                if not all(nav.finite_number(v) for v in (off_x, off_y, off_z, sc_x, sc_y)):
                    return False
                if sc_x <= 0 or sc_y <= 0:
                    return False
                self.reset()
                self.offset_x = float(off_x)
                self.offset_y = float(off_y)
                self.offset_z = float(off_z)
                self.scale_x = float(sc_x)
                self.scale_y = float(sc_y)
                self.scale_z = float(data.get("scale_z", 1.0)) if nav.finite_number(data.get("scale_z", 1.0)) else 1.0
                self.min_x, self.max_x = float(min_x), float(max_x)
                self.min_y, self.max_y = float(min_y), float(max_y)
                self.min_z, self.max_z = float(min_z), float(max_z)
                self.sample_count = int(data.get("sample_count", 0))
                self.provenance = str(data.get("provenance", "legacy horizontal calibration"))
                self.cal_status = "LEGACY"
                self.alignment_verified = False
                self.is_calibrated = True
                return True

            # Schema 2
            numeric_keys = ("offset_x", "offset_y", "offset_z", "scale_x", "scale_y", "scale_z")
            params = {}
            for k in numeric_keys:
                val = data.get(k, 0.0 if "offset" in k else 1.0)
                if not nav.finite_number(val):
                    return False
                if "scale" in k and val <= 0:
                    return False
                params[k] = float(val)

            cross_xy = data.get("cross_xy", 0.0)
            if not nav.finite_number(cross_xy):
                return False
            ref_mag = data.get("ref_field_mag", 0.0)
            if not nav.finite_number(ref_mag) or float(ref_mag) < 0.0:
                return False

            for k in ("reverse_x", "reverse_y", "reverse_z"):
                val = data.get(k, False)
                if type(val) is not bool:
                    return False
                params[k] = val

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

            provenance = str(data.get("provenance", "calibrated"))
            has_verified_fit = (
                bool(quality)
                and quality.get("sectors_covered") == 8
                and "residual_rms_pct" in quality
                and float(ref_mag or quality.get("ref_field_mag", 0.0)) > 0.0
            )
            cal_status = str(data.get("cal_status", "VERIFIED" if has_verified_fit else "LEGACY"))
            if cal_status not in ("VERIFIED", "LEGACY", "UNVERIFIED"):
                cal_status = "VERIFIED" if has_verified_fit else "LEGACY"

            self.reset()
            self.__dict__.update(
                params,
                cross_xy=float(cross_xy),
                ref_field_mag=float(ref_mag or quality.get("ref_field_mag", 0.0)),
                mounting_offset_deg=float(angle),
                swap_xy=swap_xy,
                alignment_verified=alignment_verified,
                calibration_quality=quality,
                provenance=provenance,
                cal_status=cal_status,
                is_calibrated=True,
            )
            return True
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            self.reset()
            return False

    def diagnostics(self) -> dict:
        span_x = (self.max_x - self.min_x) if self.sample_count > 0 else 0.0
        span_y = (self.max_y - self.min_y) if self.sample_count > 0 else 0.0
        return {
            "is_calibrated": self.is_calibrated,
            "cal_status": self.cal_status if self.is_calibrated else "UNCALIBRATED",
            "provenance": self.provenance,
            "samples": self.sample_count,
            "sectors_covered": len(self.sectors_hit),
            "missing_sectors": self.missing_sectors(),
            "offset": (round(self.offset_x, 1), round(self.offset_y, 1), round(self.offset_z, 1)),
            "scale": (round(self.scale_x, 3), round(self.scale_y, 3)),
            "scale_z": round(self.scale_z, 3),
            "cross_xy": round(self.cross_xy, 4),
            "reverse": (self.reverse_x, self.reverse_y, self.reverse_z),
            "swap_xy": self.swap_xy,
            "mounting_offset_deg": round(self.mounting_offset_deg, 1),
            "alignment_verified": self.alignment_verified,
            "ref_field_mag": round(self.ref_field_mag, 1),
            "disturbed": self._disturbed,
            "disturbance_reason": self._disturbance_reason,
            "calibration_quality": dict(self.calibration_quality),
            "span_x": round(span_x, 1),
            "span_y": round(span_y, 1),
        }
