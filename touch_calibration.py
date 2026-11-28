"""Five-point XPT2046 affine calibration and verification in landscape orientation."""
import argparse
import json
import math
import os
import statistics
import tempfile
import time
from pathlib import Path

# Inset target coordinates avoiding physical bezel interference:
# (30, 24), (290, 24), (290, 216), (30, 216), (160, 120)
TARGETS_5 = (
    (30, 24),    # Upper-left
    (290, 24),   # Upper-right
    (290, 216),  # Lower-right
    (30, 216),   # Lower-left
    (160, 120),  # Center
)

TARGET_NAMES_5 = (
    "upper-left (30, 24)",
    "upper-right (290, 24)",
    "lower-right (290, 216)",
    "lower-left (30, 216)",
    "center (160, 120)",
)

# Legacy 3-point targets for backward compatibility
TARGETS_3 = ((0, 0), (319, 0), (0, 239))
TARGETS = TARGETS_5


def solve_affine(targets, samples):
    """Solve least-squares 2D affine transformation u = a0*x + a1*y + a2, v = b0*x + b1*y + b2.
    
    Returns ((a0, a1, a2, b0, b1, b2), rmse).
    Raises ValueError on collinear, degenerate or poor fit.
    """
    if len(targets) != len(samples) or len(targets) < 3:
        raise ValueError("At least 3 point correspondences required for affine transformation")
    
    N = float(len(samples))
    m00 = sum(x * x for x, y in samples)
    m01 = sum(x * y for x, y in samples)
    m02 = sum(x for x, y in samples)
    m10 = m01
    m11 = sum(y * y for x, y in samples)
    m12 = sum(y for x, y in samples)
    m20 = m02
    m21 = m12
    m22 = N

    # Co-factors of 3x3 normal matrix M = A^T * A
    c00 = m11 * m22 - m12 * m21
    c01 = m12 * m20 - m10 * m22
    c02 = m10 * m21 - m11 * m20

    c10 = m02 * m21 - m01 * m22
    c11 = m00 * m22 - m02 * m20
    c12 = m01 * m20 - m00 * m21

    c20 = m01 * m12 - m02 * m11
    c21 = m02 * m10 - m00 * m12
    c22 = m00 * m11 - m01 * m10

    det = m00 * c00 + m01 * c01 + m02 * c02
    if abs(det) < 1e5:
        raise ValueError("Calibration points are collinear or degenerate")

    ru0 = sum(x * u for (x, y), (u, v) in zip(samples, targets))
    ru1 = sum(y * u for (x, y), (u, v) in zip(samples, targets))
    ru2 = sum(u for (x, y), (u, v) in zip(samples, targets))

    rv0 = sum(x * v for (x, y), (u, v) in zip(samples, targets))
    rv1 = sum(y * v for (x, y), (u, v) in zip(samples, targets))
    rv2 = sum(v for (x, y), (u, v) in zip(samples, targets))

    a0 = (c00 * ru0 + c10 * ru1 + c20 * ru2) / det
    a1 = (c01 * ru0 + c11 * ru1 + c21 * ru2) / det
    a2 = (c02 * ru0 + c12 * ru1 + c22 * ru2) / det

    b0 = (c00 * rv0 + c10 * rv1 + c20 * rv2) / det
    b1 = (c01 * rv0 + c11 * rv1 + c21 * rv2) / det
    b2 = (c02 * rv0 + c12 * rv1 + c22 * rv2) / det

    errors = []
    for (x, y), (u, v) in zip(samples, targets):
        pred_u = a0 * x + a1 * y + a2
        pred_v = b0 * x + b1 * y + b2
        err2 = (pred_u - u) ** 2 + (pred_v - v) ** 2
        errors.append(err2)
    rmse = math.sqrt(sum(errors) / len(samples))

    return (a0, a1, a2, b0, b1, b2), rmse


def get_affine_coefficients(profile_or_points):
    """Extract or solve the 6 affine transformation parameters [a0, a1, a2, b0, b1, b2]."""
    if isinstance(profile_or_points, dict):
        if "affine" in profile_or_points:
            aff = profile_or_points["affine"]
            if len(aff) == 6 and all(isinstance(v, (int, float)) for v in aff):
                return [float(v) for v in aff]
        if "points" in profile_or_points:
            pts = profile_or_points["points"]
            tgts = profile_or_points.get("targets", TARGETS_5 if len(pts) == 5 else TARGETS_3)
            (aff, _) = solve_affine(tgts, pts)
            return list(aff)
        raise ValueError("Invalid calibration dictionary structure")

    if isinstance(profile_or_points, (list, tuple)):
        pts = profile_or_points
        if len(pts) == 5:
            (aff, _) = solve_affine(TARGETS_5, pts)
            return list(aff)
        elif len(pts) == 3:
            # Solve exact 3-point affine
            (aff, _) = solve_affine(TARGETS_3, pts)
            return list(aff)

    raise ValueError("Expected calibration profile dict or list of 3/5 coordinate pairs")


def transform(points, x, y):
    """Map raw 12-bit ADC touch coordinates (x, y) to screen pixels (0..319, 0..239).
    
    Supports 5-point least squares, precomputed affine dict, and legacy 3-point profiles.
    """
    if isinstance(points, dict) and "affine" in points:
        a0, a1, a2, b0, b1, b2 = points["affine"]
        u = a0 * x + a1 * y + a2
        v = b0 * x + b1 * y + b2
        return max(0, min(319, round(u))), max(0, min(239, round(v)))

    if isinstance(points, (list, tuple)) and len(points) == 3:
        # Backward compatibility for legacy 3-point profiles
        if any(len(p) != 2 or any(type(v) is not int or not 0 <= v <= 4095 for v in p) for p in points):
            raise ValueError("Expected three raw 12-bit coordinate pairs")
        (ox, oy), (ax, ay), (bx, by) = points
        ax, ay, bx, by = ax - ox, ay - oy, bx - ox, by - oy
        det = ax * by - ay * bx
        if abs(det) < 500000:
            raise ValueError("Calibration points too close or collinear")
        u = ((x - ox) * by - (y - oy) * bx) / det
        v = (ax * (y - oy) - ay * (x - ox)) / det
        return max(0, min(319, round(319 * u))), max(0, min(239, round(239 * v)))

    aff = get_affine_coefficients(points)
    a0, a1, a2, b0, b1, b2 = aff
    u = a0 * x + a1 * y + a2
    v = b0 * x + b1 * y + b2
    return max(0, min(319, round(u))), max(0, min(239, round(v)))


def run_touch_test(bridge, profile_path=None):
    """Interactive touch-test mode reading live raw touch and mapped screen pixels."""
    print("=== SURVIVE-X XPT2046 Live Touch Diagnostic ===")
    profile = None
    if profile_path and Path(profile_path).is_file():
        try:
            profile = json.loads(Path(profile_path).read_text())
            print(f"Loaded calibration profile: {profile_path}")
            if isinstance(profile, dict) and "rmse" in profile:
                print(f"Calibration RMSE: {profile['rmse']:.2f} px")
        except Exception as exc:
            print(f"Warning: could not load profile {profile_path}: {exc}")

    print("Touch the screen with stylus or finger. Press Ctrl+C to exit.\n")
    print(" RAW_X  RAW_Y  ->  SCR_X  SCR_Y   STATUS")
    print("----------------------------------------")
    last_state = "-"
    try:
        while True:
            raw = bridge.call('sx_touch_raw', timeout=0.5)
            if raw and raw != '-':
                parts = [int(p) for p in raw.split(',')]
                rx, ry = parts[0], parts[1]
                if profile:
                    try:
                        sx, sy = transform(profile, rx, ry)
                        map_str = f"{sx:5d}  {sy:5d}"
                    except Exception:
                        map_str = "  ERR    ERR"
                else:
                    map_str = "  N/A    N/A"
                print(f"{rx:6d} {ry:6d}  ->  {map_str}   TOUCHED", flush=True)
                last_state = "TOUCHED"
            else:
                if last_state != "RELEASED":
                    print("     -      -  ->      -      -   RELEASED", flush=True)
                    last_state = "RELEASED"
            time.sleep(0.05)
    except KeyboardInterrupt:
        print("\nTouch test exited.")


def main():
    from arduino.router_bridge import Bridge
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', type=Path, help='Output or target calibration JSON path')
    parser.add_argument('--test', action='store_true', help='Run interactive live touch verification')
    parser.add_argument('--three-point', action='store_true', help='Use legacy 3-point edge calibration')
    parser.add_argument('--rmse-threshold', type=float, default=15.0, help='Max acceptable RMSE in pixels (default: 15.0)')
    args = parser.parse_args()

    bridge = Bridge()
    if not bridge.connect(timeout=2):
        raise SystemExit("Router Bridge unavailable")

    try:
        if args.test:
            run_touch_test(bridge, args.profile)
            return

        targets = TARGETS_3 if args.three_point else TARGETS_5
        target_names = ('upper left (0, 0)', 'upper right (319, 0)', 'lower left (0, 239)') if args.three_point else TARGET_NAMES_5

        print(f"=== SURVIVE-X XPT2046 {'3-Point' if args.three_point else '5-Point'} Calibration ===")
        print("Please use a fine stylus for highest calibration accuracy.")
        print(f"Maximum acceptable residual error (RMSE): {args.rmse_threshold:.1f} pixels\n")

        samples_list = []
        for name in target_names:
            input(f"-> Ensure screen is RELEASED, then press [Enter] and firmly touch: {name}: ")
            collected = []
            deadline = time.monotonic() + 15
            while len(collected) < 12 and time.monotonic() < deadline:
                raw = bridge.call('sx_touch_raw', timeout=0.5)
                time.sleep(0.03)
                if raw and raw != '-':
                    parts = tuple(map(int, raw.split(',')))
                    collected.append(parts)
                else:
                    if len(collected) < 5:
                        collected.clear()
            if len(collected) < 8:
                raise SystemExit(f"Calibration failed: No stable touch detected on target {name}")
            
            med_pt = [round(statistics.median(axis)) for axis in zip(*collected)]
            samples_list.append(med_pt)
            print(f"   Target sampled: raw={med_pt} ({len(collected)} samples)")

        # Solve affine and check RMSE
        affine, rmse = solve_affine(targets, samples_list)
        print(f"\nSolved 2D Affine Transformation: RMSE = {rmse:.2f} pixels")
        if rmse > args.rmse_threshold:
            raise SystemExit(f"Calibration rejected: Residual error {rmse:.2f} px exceeds threshold {args.rmse_threshold:.1f} px. Please retry.")

        # Test transformation against targets
        for tgt, smp in zip(targets, samples_list):
            pred_x, pred_y = transform({"affine": affine}, *smp)
            err = math.hypot(pred_x - tgt[0], pred_y - tgt[1])
            print(f"   Target {tgt} -> Mapped ({pred_x}, {pred_y}) error = {err:.1f} px")

        if args.three_point:
            payload = samples_list
        else:
            payload = {
                "version": 2,
                "points": samples_list,
                "targets": list(targets),
                "affine": list(affine),
                "rmse": round(rmse, 3),
                "timestamp": int(time.time()),
            }

        args.profile.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', dir=args.profile.parent, delete=False) as tmp:
            json.dump(payload, tmp, indent=2)
        os.replace(tmp.name, args.profile)
        print(f"\nCalibration successfully saved to {args.profile}")

    finally:
        bridge.disconnect()


if __name__ == '__main__':
    main()
