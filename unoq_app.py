"""Headless Linux application loop for the UNO Q Bridge prototype."""
import argparse
import journey
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def check_runtime(server, model):
    if not Path(model).is_file():
        raise ValueError('Model file does not exist')
    try:
        with open(model, 'rb') as gguf:
            if gguf.read(4) != b'GGUF':
                raise ValueError('Model is not a GGUF file')
    except OSError as exc:
        raise ValueError(f'Cannot read model: {exc}') from exc
    if not os.access(server,os.X_OK):
        raise ValueError('llama-server is not executable')
    try:
        help_result=subprocess.run([server,'--help'],capture_output=True,text=True,timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f'Unable to run llama-server: {exc}') from exc
    if help_result.returncode:
        raise ValueError('llama-server --help failed')
    missing=[flag for flag in ('--reasoning','--parallel','--host','--port','--ctx-size')
             if flag not in help_result.stdout+help_result.stderr]
    if missing:
        raise ValueError('llama-server lacks required options: '+', '.join(missing))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model')
    parser.add_argument('--llama-server')
    parser.add_argument('--database', default=str(Path(__file__).with_name('places.db')), help='Places database (default: places.db)')
    parser.add_argument('--navigation-only', action='store_true', help='Run without AI model or inference server')
    parser.add_argument('--terminal-diag', action='store_true', help='Run terminal diagnostic loop without graphical display bridge')
    parser.add_argument('--compass-diag', action='store_true', help='Run synchronized compass tracking diagnostic loop')
    parser.add_argument('--touch-benchmark-full', action='store_true', help='Exercise repeated FULL commits during the touch benchmark')
    parser.add_argument('--touch-benchmark', type=Path, metavar='TRACE', help='Append accepted GUI touch events for the physical tap benchmark')
    parser.add_argument('--ui-metrics', action='store_true', help='Print graphical runtime diagnostics every two seconds')
    parser.add_argument('--touch-test', action='store_true', help='Run interactive touch verification loop and exit')
    parser.add_argument('--touch-calibration', type=Path, help='Operator calibrated XPT2046 profile')
    parser.add_argument('--compass-calibration', type=Path, help='Explicit QMC5883P calibration JSON')
    parser.add_argument('--joy-calibration', type=Path, help='Explicit analog joystick calibration JSON')
    parser.add_argument('--no-joystick', action='store_true', help='Disable analog joystick input on MCU/host')
    parser.add_argument('--no-encoder', action='store_true', help='Disable rotary encoder input on MCU/host')
    parser.add_argument('--joy-diag', action='store_true', help='Run standalone analog joystick ADC diagnostic and exit')
    parser.add_argument('--waypoints')
    parser.add_argument('--declination',type=float,help='verified local east-positive magnetic declination in degrees')
    parser.add_argument('--gnss-port',help='explicit GNSS NMEA serial device, if installed')
    parser.add_argument('--gnss-baud',type=int,default=9600)
    parser.add_argument('--check',action='store_true',help='validate configured files and llama-server options, then exit')
    parser.add_argument('--global-db', default=os.environ.get('SURVIVEX_GLOBAL_DB', Path(__file__).with_name('places_world.db')),
                        help='Read-only GeoNames database')
    parser.add_argument('--no-wireless-gnss', action='store_true', help='Disable background wireless GNSS bridge receiver')
    parser.add_argument('--wireless-port', type=int, default=8888, help='Wireless GNSS TCP listening port')
    parser.add_argument('--wireless-token', default='SURVIVEX-GNSS-TOKEN-2026', help='Wireless GNSS authentication token')
    parser.add_argument('--wireless-gateway', help='Explicit Android hotspot gateway IP')
    from ghost_runtime import GhostRuntime, add_options
    add_options(parser)
    journey.add_options(parser)
    args=parser.parse_args()
    if args.touch_benchmark_full and not args.touch_benchmark:
        parser.error("--touch-benchmark-full requires --touch-benchmark TRACE")
    if args.touch_test:
        from arduino.router_bridge import Bridge
        from touch_calibration import run_touch_test
        bridge = Bridge()
        if not bridge.connect(timeout=2):
            print("Router Bridge unavailable", file=sys.stderr)
            return 1
        try:
            run_touch_test(bridge, args.touch_calibration)
        finally:
            bridge.disconnect()
        return 0
    if args.joy_diag:
        import json
        from arduino.router_bridge import Bridge
        from joystick_calibration import JoystickCalibrator, diagnose_joystick_telemetry
        bridge = Bridge()
        if not bridge.connect(timeout=2):
            print("Router Bridge unavailable", file=sys.stderr)
            return 1
        joy_cal = JoystickCalibrator(args.joy_calibration)
        print("=== SURVIVE-X Standalone Analog Joystick Diagnostic (VRX=A0, VRY=A1, SW=D4) ===")
        print("Move joystick through full X/Y travel and click button. Press Ctrl+C to stop.\n")
        t_start = time.monotonic()
        try:
            while True:
                raw = bridge.call('sx_joy_diag', timeout=0.5)
                if isinstance(raw, str) and raw.startswith('{'):
                    d = json.loads(raw)
                    nx, ny = joy_cal.normalize(d['x'], d['y'])
                    elapsed = max(0.1, time.monotonic() - t_start)
                    hz = d['samples'] / elapsed
                    status = diagnose_joystick_telemetry(d)
                    print(f"X={d['x']:4d} [{d['min_x']:4d}..{d['max_x']:4d}] Y={d['y']:4d} [{d['min_y']:4d}..{d['max_y']:4d}] "
                          f"Norm=({nx:+.2f},{ny:+.2f}) SW={d['sel']} BACK={d['back']} Ev={d['events']} Rate={hz:.1f}Hz | {status}",
                          flush=True)
                time.sleep(0.1)
        except KeyboardInterrupt:
            pass
        finally:
            bridge.disconnect()
        return 0
    if not args.check and not args.waypoints:
        parser.error("the following arguments are required: --waypoints")
    if args.declination is not None and not -180 <= args.declination <= 180:
        parser.error("--declination must be finite and within ±180 degrees")
    if not (args.navigation_only or args.terminal_diag) and not (args.model and args.llama_server):
        parser.error("--model and --llama-server are required unless --navigation-only is set")
    if args.check:
        try:
            if not args.navigation_only:
                check_runtime(args.llama_server,args.model)
            if not Path(args.database).is_file(): raise ValueError('Places database does not exist')
        except ValueError as exc:
            print(f'Preflight failed: {exc}',file=sys.stderr)
            return 1
        if Path(args.global_db).is_file():
            import contextlib
            import sqlite3
            from global_places import Gazetteer
            try:
                with contextlib.closing(Gazetteer(args.global_db)) as gazetteer:
                    print('Worldwide GeoNames snapshot:', gazetteer.retrieved)
            except (ValueError, OSError, sqlite3.Error) as exc:
                print(f'Worldwide search unavailable: {exc}', file=sys.stderr)
        else:
            print(f'Worldwide index missing: {args.global_db}. Regional search is available.', file=sys.stderr)
        print('Navigation files passed preflight.' if args.navigation_only else 'Files and llama-server options passed preflight; model loading has not been tested.')
        return 0
    if not Path(args.database).is_file():
        print('Places database does not exist',file=sys.stderr)
        return 1
    if not args.navigation_only:
        os.environ['SURVIVEX_MODEL']=args.model
        os.environ['SURVIVEX_LLAMA_SERVER']=args.llama_server
    import navigation
    from app import SURVIVEXApp
    from hardware_sensors import LiveSensors, NMEAReader
    from unoq_bridge import BridgeLink
    from wireless_gnss import WirelessGNSSReceiver
    from sensor_sources import SensorSources
    from compass_calibration import CompassCalibrator
    from types import SimpleNamespace
    cal_file = args.compass_calibration or (Path(args.waypoints).parent / 'compass_cal.json')
    calibration = CompassCalibrator(cal_file)
    if args.compass_calibration and not calibration.is_calibrated:
        print("Compass calibration unavailable or invalid; steering suspended.", file=sys.stderr)
    sensors=SensorSources()
    reader=NMEAReader(sensors.physical,args.gnss_port,args.gnss_baud)
    wireless_receiver = None
    if not args.no_wireless_gnss:
        wireless_receiver = WirelessGNSSReceiver(
            sensors.wireless, port=args.wireless_port, token=args.wireless_token,
            target_host=args.wireless_gateway
        )
        wireless_receiver.start()
    running=True
    def stop(_signum,_frame):
        nonlocal running
        running=False
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)

    if reader: reader.start()

    if args.compass_diag:
        wp_mgr = navigation.WaypointManager(args.waypoints)
        target_wp = wp_mgr.get_active_waypoint()
        link = BridgeLink(calibrator=calibration, sensor_only=True, ui_metrics=True, nav_lease_sync=True)
        endpoint = SimpleNamespace(live_sensors=sensors)
        t0 = time.monotonic()
        next_print = 0.0
        last_tx_sent = None
        last_tx_at = 0.0
        print(f"=== SURVIVE-X Compass & Target Sync Diagnostic (cal={cal_file}) ===", flush=True)
        print(f"Cal Status: status={calibration.cal_status} align_ver={calibration.alignment_verified} "
              f"refB={calibration.ref_field_mag:.1f} revX={calibration.reverse_x} revY={calibration.reverse_y} "
              f"revZ={calibration.reverse_z} swapXY={getattr(calibration, 'swap_xy', False)} "
              f"mount={calibration.mounting_offset_deg:+.1f}deg", flush=True)
        try:
            while running:
                link.update(endpoint)
                now_m = time.monotonic()
                gps = sensors.gps()
                compass = sensors.compass()
                state = navigation.NavigationState.from_readings(gps, compass, args.declination)
                sol = state.to_destination(target_wp)
                trusted = bool(compass and compass.validate()[0])
                mag_h = compass.magnetic_heading_deg if compass else None
                host_target = (
                    sol.turn_angle_deg % 360.0 if (trusted and sol.turn_angle_deg is not None)
                    else ((0.0 - mag_h + 360.0) % 360.0 if (trusted and mag_h is not None) else None)
                )
                if link.confirmed:
                    if host_target is not None:
                        delta_tx = abs((host_target - last_tx_sent + 180.0) % 360.0 - 180.0) if last_tx_sent is not None else 999.0
                        if delta_tx >= 0.3 or (now_m - last_tx_at) >= 0.6:
                            link.send_nav_lease(host_target, 2500)
                            last_tx_sent = host_target
                            last_tx_at = now_m
                    elif last_tx_sent is not None:
                        link.send_nav_lease(0.0, 0)
                        last_tx_sent = None
                        last_tx_at = now_m

                if now_m < next_print:
                    time.sleep(0.02)
                    continue
                next_print = now_m + 0.25

                ts_str = time.strftime("%H:%M:%S", time.localtime()) + f".{int((time.time() % 1) * 1000):03d}"
                rx, ry, rz = calibration.last_raw
                cvec = calibration.calibrated_vector(rx, ry, rz) or (0.0, 0.0, 0.0)
                mag_b = (cvec[0] ** 2 + cvec[1] ** 2) ** 0.5
                tel = link.get_magnetometer_telemetry()
                tel_age_ms = round((now_m - link.last_telemetry_ts) * 1000) if link.last_telemetry_ts else None
                tel_state = "UNAVAILABLE" if not isinstance(tel, dict) else ("STALE" if (tel_age_ms is not None and tel_age_ms > 1500) else "LIVE")
                mcu_tgt = tel.get('target_deg') if isinstance(tel, dict) else None
                mcu_shw = tel.get('shown_deg') if isinstance(tel, dict) else None
                mcu_scr = tel.get('screen', 'UNKNOWN') if isinstance(tel, dict) else 'UNAVAILABLE'
                mcu_anim = tel.get('anim', 0) if isinstance(tel, dict) else 0
                hz = link.live_sample_rate_hz() or round(link.compass_sample_count / max(0.1, now_m - t0), 1)
                age_ms = sensors.compass_age_ms()
                c_status = sensors.compass_status()
                rpc_err = link.nav_lease_fail_count + link.telemetry_fail_count
                print(
                    f"[{ts_str}] status={c_status} cal={calibration.cal_status} "
                    f"raw=({int(rx)},{int(ry)},{int(rz)}) corr=({cvec[0]:.1f},{cvec[1]:.1f},{cvec[2]:.1f}) "
                    f"B={mag_b:.1f}/{calibration.ref_field_mag:.1f} "
                    f"mag={f'{mag_h:.1f}' if mag_h is not None else 'N/A'} "
                    f"true={f'{state.true_heading:.1f}' if state.true_heading is not None else 'N/A'} "
                    f"scr={mcu_scr} host_tgt={f'{host_target:.1f}' if host_target is not None else 'NONE'} "
                    f"tx_tgt={f'{link.last_tx_target_deg:.1f}' if link.last_tx_target_deg is not None else 'NONE'} "
                    f"mcu_acc={f'{link.last_mcu_accepted_target:.1f}' if link.last_mcu_accepted_target is not None else 'NONE'} "
                    f"mcu_tgt={mcu_tgt} mcu_shw={mcu_shw} anim={mcu_anim} tel={tel_state} "
                    f"age_ms={age_ms} tel_age_ms={tel_age_ms} seq={link.compass_seq} "
                    f"tx={link.nav_lease_tx_count} rpc_err={rpc_err} hz={hz:.1f}",
                    flush=True,
                )
        finally:
            link.close()
            if wireless_receiver: wireless_receiver.close()
            if reader: reader.close()
        return 0

    if args.terminal_diag:
        print("=== SURVIVE-X Standalone Navigation Diagnostic Mode ===")
        print(f"Waypoints file: {args.waypoints}")
        print("Listening for GNSS fixes and Magnetometer samples. Press Ctrl+C to stop.\n")
        wp_mgr = navigation.WaypointManager(args.waypoints)
        wps = list(wp_mgr.waypoints.values())
        target_wp = wp_mgr.waypoints.get(wp_mgr.active_waypoint_name) if wp_mgr.active_waypoint_name else (wps[0] if wps else None)
        link = BridgeLink(calibrator=calibration, sensor_only=True)
        endpoint = SimpleNamespace(live_sensors=sensors)
        next_print = 0
        try:
            while running:
                link.update(endpoint)
                if time.monotonic() < next_print:
                    time.sleep(.02)
                    continue
                next_print = time.monotonic() + 1
                gps = sensors.gps()
                diag = sensors.diagnostics()
                wdiag = wireless_receiver.get_diagnostics() if wireless_receiver else {}

                compass = sensors.compass()
                state = navigation.NavigationState.from_readings(gps, compass, args.declination)
                solution = state.to_destination(target_wp)
                def fmt(value, suffix):
                    return "N/A" if value is None else f"{value:.1f}{suffix}"

                if calibration.last_raw and any(calibration.last_raw):
                    rx, ry, rz = calibration.last_raw
                    raw_str = f"({int(rx)},{int(ry)},{int(rz)})"
                else:
                    raw_str = "N/A"

                presence = "PRESENT" if compass else ("NO_HEADING" if any(calibration.last_raw) else "ABSENT")
                turn_str = f"{solution.arrow_label} {solution.turn_angle_deg:+.1f}° ({solution.arrow})" if solution.turn_angle_deg is not None else "N/A"
                acc_str = f"±{gps.accuracy_m:.1f}m" if (gps.accuracy_m is not None and gps.accuracy_m > 0) else "N/A"

                tel = link.get_magnetometer_telemetry()
                if tel and isinstance(tel, dict):
                    tel_str = f"id=0x{tel.get('id', 0):02X} ph={tel.get('phase', 0)} err={tel.get('err', 0)} drdy={tel.get('drdy', 0)} ovl={tel.get('ovl', 0)} valid={tel.get('valid', 0)} emit={tel.get('emit', 0)} rec={tel.get('rec', 0)}"
                else:
                    tel_str = "N/A"

                comp_str = (
                    f"{presence} "
                    f"XYZ={raw_str} "
                    f"cal={calibration.is_calibrated} ({calibration.provenance}) "
                    f"mag={fmt(compass.magnetic_heading_deg if compass else None, '°')} "
                    f"true={fmt(state.true_heading, '°')} "
                    f"dec={fmt(args.declination, '°')} "
                    f"age={fmt(time.time()-compass.timestamp if compass else None, 's')} "
                    f"turn={turn_str} bridge={link.error or 'online'} "
                    f"tel=[{tel_str}]"
                )
                dist_str = f"{fmt(solution.distance_m,'m')} bearing={fmt(solution.bearing_deg,'° true')}"

                source_label = diag.get("selected") or "NONE"
                conn_label = wdiag.get("status", "DISABLED") if wireless_receiver else "OFF"
                pos_str = f"({gps.lat:.5f},{gps.lon:.5f})" if gps.has_fix else "(NO_FIX)"

                line = (
                    f"[{source_label.upper():8s}] Fix:{str(gps.has_fix):5s} | "
                    f"Pos:{pos_str:21s} | "
                    f"Sats:{gps.satellites or 0:2d} | "
                    f"HDOP:{gps.hdop or 0.0:3.1f} | "
                    f"Acc:{acc_str:7s} | "
                    f"Conn:{conn_label[:14]} | "
                    f"WP:{target_wp.name if target_wp else 'None'} ({dist_str}) | "
                    f"Compass:{comp_str}"
                )
                print(line, flush=True)
        finally:
            link.close()
            if wireless_receiver: wireless_receiver.close()
            if reader: reader.close()
        return 0

    ui=SURVIVEXApp(storage_path=args.waypoints,db_path=args.database,async_search=True,
                    live_sensors=sensors,live_declination=args.declination,
                    ghost=GhostRuntime(Path(args.waypoints).parent, args.motion_fifo, args.ghost_limit),recorder=journey.configured(args),handheld=True,global_db=args.global_db,live_start=True)
    ui.sensor_mode=navigation.SensorMode.LIVE_GNSS
    import json
    from joystick_calibration import JoystickCalibrator
    points = json.loads(args.touch_calibration.read_text()) if args.touch_calibration else None
    joy_file = args.joy_calibration or (Path(args.waypoints).parent / 'joy_cal.json')
    joy_cal = JoystickCalibrator(joy_file)
    if args.no_joystick:
        joy_cal.profile.joystick_enabled = False
    if args.no_encoder:
        joy_cal.profile.encoder_enabled = False
    ui.joy_calibrator = joy_cal
    ui.compass_calibrator = calibration
    ui._joy_dirty = False
    ui._controls_dirty = False
    from runtime_profiler import RuntimeProfiler
    profiler = RuntimeProfiler() if args.ui_metrics else None
    link=BridgeLink(
        calibrator=calibration,
        touch_points=points,
        ui_metrics=args.ui_metrics,
        joystick_enabled=joy_cal.profile.joystick_enabled,
        encoder_enabled=joy_cal.profile.encoder_enabled,
        nav_lease_sync=True,
    )
    trace = None
    if args.touch_benchmark:
        trace = args.touch_benchmark.open('a', buffering=1)
        def log_touch(seq, phase, x, y, received, handled, activated, target):
            trace.write(json.dumps(dict(seq=seq, phase=phase, x=x, y=y, received=received,
                       handled=handled, activated=activated, target=target, frame_busy=bool(link.encoder.pending),
                       frame_mode=link.trace_frame_mode,
                       ai=ui.ai.status, session=link.encoder.session)) + '\n')
        link.touch_trace = log_touch
    joy_pushed = False
    boot_pushed = False
    ai_tag = "AI:OFF" if args.navigation_only else "AI:ON-DEMAND"
    db_tag = "DB:OK" if Path(args.database).is_file() else "DB:ERR"
    boot_detail = f"{db_tag} {ai_tag}"
    try:
        next_metrics = 0
        last_error = None
        next_stress = 0
        while running and ui.running:
            if (args.touch_benchmark_full and link.encoder and link.encoder.baseline and
                    not link.encoder.pending and not link.sending and time.monotonic() >= next_stress):
                link.encoder.baseline = None
                link.dirty = True
                next_stress = time.monotonic()+.25
            link.update(ui,ui.tick())
            if link.connected and not boot_pushed and not link.sending:
                try:
                    link.work.put_nowait(('boot_status', 'LINUX RUNTIME', boot_detail, True))
                    link.sending = True
                    boot_pushed = True
                except Exception:
                    pass
            if getattr(ui, '_controls_dirty', False) or not link.controls_config_ok:
                link.joystick_enabled = bool(joy_cal.profile.joystick_enabled)
                link.encoder_enabled = bool(joy_cal.profile.encoder_enabled)
                if link.connected and not link.sending:
                    try:
                        link.controls_config_ok = False
                        link.work.put_nowait(('controls_config', link.joystick_enabled, link.encoder_enabled))
                        link.sending = True
                        ui._controls_dirty = False
                    except Exception:
                        pass
            if getattr(ui, '_joy_dirty', False):
                joy_pushed = False
                link.joy_config_ok = False
                ui._joy_dirty = False
            if link.connected and (not joy_pushed or not link.joy_config_ok) and not link.sending:
                try:
                    link.work.put_nowait(('joy_config', joy_cal.mcu_config()))
                    joy_pushed = True
                except Exception:
                    pass
            if args.ui_metrics and time.monotonic() >= next_metrics:
                print("UI metrics", json.dumps(profiler.summarize(link=link, ai_worker=ui.ai)), flush=True)
                next_metrics = time.monotonic()+2
            if link.error != last_error:
                if link.error:
                    print(f'Bridge: {link.error}',file=sys.stderr,flush=True)
                elif last_error:
                    print('Bridge: connected',file=sys.stderr,flush=True)
                    joy_pushed = False
                    boot_pushed = False
                last_error = link.error
            active_loop = link.dirty or ui.ai.status in ('LOADING', 'GENERATING')
            link.touch_wake.wait(0.005 if active_loop else 0.01)
            link.touch_wake.clear()
    finally:
        if wireless_receiver: wireless_receiver.close()
        if reader: reader.close()
        link.close()
        if trace:
            trace.close()
        ui.close()
    return 0


if __name__=='__main__':
    sys.exit(main())
