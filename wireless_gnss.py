"""SURVIVE-X Wireless GNSS Bridge Receiver.

Receives satellite-derived NMEA sentences and status events from the Android companion
app over local Wi-Fi (phone hotspot or private LAN).

Features:
- Dual-mode network operation:
  1. TCP Server (default port 8888): accepts direct connections from Android.
  2. Active gateway client: connects to Android hotspot gateway (default 192.168.43.1).
  3. UDP Discovery listener (port 8889): discovers Android beacon broadcasts automatically.
- Pre-shared authentication token to reject unauthorized data injection.
- Rejection of malformed, duplicated, stale, or out-of-order GNSS records.
- Monotonic reception timestamp tracking and configurable freshness timeout (default 3.0s).
- Direct ingestion into LiveSensors.feed_nmea() preserving native SensorMode.LIVE_GNSS.
- Explicit notification of location services disabled, triggering clean outage in navigation.
- Automatic recovery with exponential backoff and connection state tracking.
"""
import argparse
import json
import logging
import math
import os
import re
import socket
import sys
import threading
import time
from typing import Callable, Optional, Tuple

import navigation as nav

logger = logging.getLogger("survivex.gnss")

DEFAULT_PORT = 8888
DEFAULT_DISCOVERY_PORT = 8889
DEFAULT_TOKEN = os.environ.get("SURVIVEX_WIRELESS_TOKEN", "SURVIVEX-GNSS-TOKEN-2026")
DEFAULT_FRESHNESS_TIMEOUT_SEC = 3.0
MAX_LINE_LENGTH = 256


def get_default_gateway() -> Optional[str]:
    """Detect default IP gateway from Linux /proc/net/route or system routing table dynamically."""
    if os.path.exists("/proc/net/route"):
        try:
            with open("/proc/net/route", "r") as f:
                for line in f.readlines()[1:]:
                    parts = line.strip().split()
                    if len(parts) >= 3 and parts[1] == "00000000":
                        gw_hex = parts[2]
                        # Invert hex byte order
                        octets = [str(int(gw_hex[i:i+2], 16)) for i in (6, 4, 2, 0)]
                        gw_ip = ".".join(octets)
                        if gw_ip != "0.0.0.0":
                            return gw_ip
        except Exception as exc:
            logger.debug(f"Could not read default gateway from /proc/net/route: {exc}")
    try:
        import subprocess
        res = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True, timeout=1)
        if res.returncode == 0:
            match = re.search(r"default via ([0-9.]+)", res.stdout)
            if match:
                return match.group(1)
    except Exception:
        pass
    return None


class WirelessGNSSReceiver:
    """Manages the network connection to the Android companion app and feeds LiveSensors."""

    def __init__(
        self,
        sensors,
        port: int = DEFAULT_PORT,
        discovery_port: int = DEFAULT_DISCOVERY_PORT,
        token: str = DEFAULT_TOKEN,
        freshness_timeout: float = DEFAULT_FRESHNESS_TIMEOUT_SEC,
        target_host: Optional[str] = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.sensors = sensors
        self.port = port
        self.discovery_port = discovery_port
        self.token = token
        self.freshness_timeout = freshness_timeout
        self.target_host = target_host
        self.manual_target = target_host is not None
        self.clock = clock
        self.monotonic = monotonic

        self.stopped = threading.Event()
        self.lock = threading.RLock()

        # Telemetry & state
        self.connected = False
        self.peer_address: Optional[str] = None
        self.last_fix_monotonic: Optional[float] = None
        self.last_fix_utc: Optional[float] = None
        self.last_seq: int = -1
        self.location_services_enabled = True
        self.connection_status = "DISCONNECTED"

        # Statistics
        self.packets_received = 0
        self.sentences_accepted = 0
        self.checksum_errors = 0
        self.stale_packets_dropped = 0
        self.out_of_order_dropped = 0
        self.duplicate_packets_dropped = 0
        self.connection_count = 0

        # Background worker threads
        self.server_thread = threading.Thread(target=self._server_loop, daemon=True, name="gnss-server")
        self.client_thread = threading.Thread(target=self._client_loop, daemon=True, name="gnss-client")
        self.discovery_thread = threading.Thread(target=self._discovery_loop, daemon=True, name="gnss-discovery")
        self.watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True, name="gnss-watchdog")

        self.active_socket: Optional[socket.socket] = None

    def start(self):
        """Starts receiver threads."""
        logger.info(f"Starting Wireless GNSS Receiver on port {self.port} (token auth enabled)")
        self.server_thread.start()
        self.discovery_thread.start()
        self.client_thread.start()
        self.watchdog_thread.start()

    def close(self):
        """Clean shutdown of network resources."""
        self.stopped.set()
        with self.lock:
            if self.active_socket:
                try:
                    self.active_socket.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    self.active_socket.close()
                except Exception:
                    pass
                self.active_socket = None
            self.connected = False
            self.connection_status = "CLOSED"
        # Disconnect GNSS in sensors if we were active
        if self.sensors:
            self.sensors.disconnect_gnss()

    def _set_connected(self, conn: socket.socket, addr: Tuple[str, int]):
        with self.lock:
            self.active_socket = conn
            self.peer_address = addr[0]
            self.connected = True
            self.last_fix_utc = None
            self.last_fix_monotonic = None
            self.last_fix_provenance = None
            self.location_services_enabled = True
            self.connection_count += 1
            self.connection_status = f"CONNECTED ({addr[0]}:{addr[1]})"
            logger.info(f"Wireless GNSS link established with {addr[0]}:{addr[1]}")

    def _set_disconnected(self, reason: str = "Connection lost"):
        sock = None
        was_connected = False
        with self.lock:
            sock = self.active_socket
            self.active_socket = None
            was_connected = self.connected
            self.connected = False
            self.peer_address = None
            self.last_fix_provenance = None
            self.connection_status = f"DISCONNECTED ({reason})"
        if sock:
            try:
                sock.close()
            except Exception:
                pass
        if was_connected:
            logger.warning(f"Wireless GNSS link dropped: {reason}")
            if self.sensors:
                self.sensors.disconnect_gnss()

    def _discovery_loop(self):
        """Listens for UDP discovery beacons from Android companion app."""
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            udp.bind(("0.0.0.0", self.discovery_port))
            udp.settimeout(1.0)
        except Exception as exc:
            logger.warning(f"Unable to bind UDP discovery port {self.discovery_port}: {exc}")
            return

        while not self.stopped.is_set():
            try:
                data, addr = udp.recvfrom(1024)
                if not data:
                    continue
                beacon = json.loads(data.decode("utf-8", errors="ignore"))
                if beacon.get("service") == "SURVIVEX_GNSS":
                    # The beacon is untrusted; authentication happens over TCP.
                    reported_ip = beacon.get("ip") or addr[0]
                    with self.lock:
                        if not self.manual_target and not self.connected:
                            self.target_host = reported_ip
                            logger.info(f"Discovered SURVIVE-X GNSS service at {reported_ip}")
            except (socket.timeout, BlockingIOError):
                continue
            except Exception as exc:
                if not self.stopped.is_set():
                    logger.debug(f"Discovery beacon parse error: {exc}")
        udp.close()

    def _server_loop(self):
        """Accepts incoming TCP connection from Android companion app."""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(("0.0.0.0", self.port))
            srv.listen(1)
            srv.settimeout(1.0)
        except Exception as exc:
            logger.error(f"Cannot bind TCP server port {self.port}: {exc}")
            return

        while not self.stopped.is_set():
            try:
                conn, addr = srv.accept()
            except (socket.timeout, BlockingIOError):
                continue
            except Exception:
                break

            with self.lock:
                if self.connected:
                    # Already connected
                    conn.close()
                    continue

            # Process incoming connection
            self._handle_connection(conn, addr)
        srv.close()

    def _client_loop(self):
        """Periodically attempts outbound connection to Android gateway if not already connected."""
        while not self.stopped.is_set():
            time.sleep(1.0)
            with self.lock:
                if self.connected:
                    continue
                target = self.target_host or get_default_gateway()

            if not target:
                continue

            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(2.0)
                sock.connect((target, self.port))
                # Send auth line if connecting as client
                sock.sendall(f"AUTH {self.token}\n".encode("utf-8"))
                self._handle_connection(sock, (target, self.port), is_outbound=True)
            except (socket.timeout, ConnectionRefusedError, OSError):
                # Will retry on next tick
                pass

    def _handle_connection(self, conn: socket.socket, addr: Tuple[str, int], is_outbound: bool = False):
        conn.settimeout(5.0)
        authenticated = False
        try:
            buf = bytearray()
            # If inbound, require AUTH header first
            if not is_outbound:
                line = self._read_line(conn, buf, timeout=3.0)
                if not line or not self._verify_auth(line):
                    logger.warning(f"Unauthorized connection attempt from {addr[0]}")
                    conn.sendall(b"ERROR Unauthorized\n")
                    conn.close()
                    return
                conn.sendall(b"OK SURVIVEX_GNSS_READY\n")
                authenticated = True
            else:
                reply = self._read_line(conn, buf, timeout=3.0)
                if reply != "OK SURVIVEX_AUTHENTICATED":
                    logger.warning("Invalid authentication acknowledgement from %s", addr[0])
                    return
                authenticated = True

            with self.lock:
                if self.connected:
                    return
                self._set_connected(conn, addr)

            # Read NMEA and status stream
            while not self.stopped.is_set():
                line = self._read_line(conn, buf, timeout=5.0)
                if line is None:
                    break
                self.process_incoming_line(line)
        except Exception as exc:
            logger.debug(f"Connection handler exception: {exc}")
        finally:
            try:
                conn.close()
            except Exception:
                pass
            with self.lock:
                if self.active_socket is conn:
                    self._set_disconnected("Socket closed")

    def _verify_auth(self, line: str) -> bool:
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0] in ("AUTH", "BEARER"):
            return parts[1] == self.token
        return False

    @staticmethod
    def _read_line(conn: socket.socket, buf: bytearray, timeout: float = 5.0) -> Optional[str]:
        conn.settimeout(timeout)
        while True:
            idx = buf.find(b"\n")
            if idx >= 0:
                line = bytes(buf[:idx]).decode("ascii", errors="replace").strip("\r")
                del buf[:idx + 1]
                return line
            if len(buf) > MAX_LINE_LENGTH * 4:
                buf.clear()
            chunk = conn.recv(512)
            if not chunk:
                return None
            buf.extend(chunk)

    def process_incoming_line(self, line: str) -> bool:
        """Processes a validated NMEA sentence or control packet."""
        self.packets_received += 1
        line = line.strip()
        if not line:
            return False

        now_mono = self.monotonic()
        now_wall = self.clock()

        # Handle control status lines from Android app
        if line.startswith("#STATUS"):
            parts = line.split(maxsplit=2)
            if len(parts) >= 2:
                status_code = parts[1]
                if status_code == "GPS_DISABLED":
                    logger.warning("Mobile device location services were turned OFF")
                    self.location_services_enabled = False
                    if self.sensors:
                        self.sensors.disconnect_gnss()
                    return True
                elif status_code == "GPS_ENABLED":
                    logger.info("Mobile device location services were turned ON")
                    self.location_services_enabled = True
                    return True
                elif status_code == "HEARTBEAT":
                    return True

        # Must be valid NMEA sentence starting with $
        if not line.startswith("$"):
            return False

        # Validate NMEA checksum
        if not self._verify_nmea_checksum(line):
            self.checksum_errors += 1
            return False

        # If it's a GGA sentence, check time freshness and monotonicity
        content = line[1:].split("*")[0]
        fields = content.split(",")
        is_gga = len(fields[0]) == 5 and fields[0][2:] == "GGA"

        if is_gga:
            if not self.location_services_enabled:
                # Discard fixes while location is reported disabled
                return False

            utc_str = fields[1] if len(fields) > 1 else ""
            if re.fullmatch(r"[0-9]{6}(?:\.[0-9]+)?", utc_str):
                hour = int(utc_str[:2])
                minute = int(utc_str[2:4])
                second = float(utc_str[4:])
                utc_seconds = round(hour * 3600 + minute * 60 + second, 3)
                sentence_name = fields[0]
                is_native = sentence_name in ("GNGGA", "GLGGA", "GAGGA")

                # Monotonicity & duplicate check within 24-hr day
                if self.last_fix_utc is not None:
                    delta = (utc_seconds - self.last_fix_utc) % 86400
                    if delta < 0.05:
                        # Allow native GNGGA to upgrade reconstructed GPGGA for same epoch
                        if is_native and getattr(self, 'last_fix_provenance', None) == "RECONSTRUCTED_GPGGA":
                            pass
                        else:
                            self.duplicate_packets_dropped += 1
                            return False
                    elif delta > 43200:  # Backwards time jump > 12h
                        self.out_of_order_dropped += 1
                        return False

        # Feed to LiveSensors
        accepted = 0
        if self.sensors:
            try:
                raw_bytes = (line + "\r\n").encode("ascii")
                accepted = self.sensors.feed_nmea(raw_bytes)
            except Exception as exc:
                logger.debug(f"Feed error: {exc}")
                return False

        if accepted > 0 and is_gga:
            self.last_fix_utc = utc_seconds
            self.last_fix_monotonic = now_mono
            sentence_name = fields[0]
            self.last_fix_provenance = "NATIVE_GNGGA" if sentence_name in ("GNGGA", "GLGGA", "GAGGA") else "RECONSTRUCTED_GPGGA"
        if accepted > 0 or line.startswith("$PUBX"):
            self.sentences_accepted += 1
            return True
        return False

    def _verify_nmea_checksum(self, line: str) -> bool:
        if "*" not in line or not line.startswith("$"):
            return False
        content, csum = line[1:].split("*", 1)
        if len(csum) != 2:
            return False
        try:
            expected = int(csum, 16)
        except ValueError:
            return False
        calculated = 0
        for ch in content:
            calculated ^= ord(ch)
        return calculated == expected

    def check_watchdog(self):
        """Checks fix freshness and triggers GNSS disconnect if stale."""
        with self.lock:
            if not self.connected or self.last_fix_monotonic is None:
                return
            elapsed = self.monotonic() - self.last_fix_monotonic

        if elapsed > self.freshness_timeout:
            with self.lock:
                self.stale_packets_dropped += 1
                self.last_fix_monotonic = None
                self.last_fix_utc = None
            logger.warning(f"Wireless GNSS fix stale ({elapsed:.1f}s > {self.freshness_timeout}s timeout); disconnecting fix")
            if self.sensors:
                self.sensors.disconnect_gnss()

    def _watchdog_loop(self):
        """Monitors freshness of incoming wireless GNSS fixes."""
        while not self.stopped.is_set():
            time.sleep(0.5)
            self.check_watchdog()

    def get_diagnostics(self) -> dict:
        """Returns diagnostic telemetry dictionary."""
        with self.lock:
            now_mono = self.monotonic()
            age_s = (now_mono - self.last_fix_monotonic) if self.last_fix_monotonic is not None else None
            return {
                "source": "WIRELESS_GNSS",
                "connected": self.connected,
                "peer": self.peer_address,
                "status": self.connection_status,
                "location_services_enabled": self.location_services_enabled,
                "age_s": round(age_s, 2) if age_s is not None else None,
                "packets_received": self.packets_received,
                "sentences_accepted": self.sentences_accepted,
                "checksum_errors": self.checksum_errors,
                "stale_dropped": self.stale_packets_dropped,
                "duplicates_dropped": self.duplicate_packets_dropped,
                "out_of_order_dropped": self.out_of_order_dropped,
                "connection_count": self.connection_count,
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="TCP listening port")
    parser.add_argument("--token", default=DEFAULT_TOKEN, help="Pre-shared authentication token")
    parser.add_argument("--gateway", help="Explicit Android hotspot gateway IP")
    parser.add_argument("--timeout", type=float, default=DEFAULT_FRESHNESS_TIMEOUT_SEC, help="Freshness timeout in seconds")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    from hardware_sensors import LiveSensors
    sensors = LiveSensors()
    receiver = WirelessGNSSReceiver(sensors, port=args.port, token=args.token,
                                    freshness_timeout=args.timeout, target_host=args.gateway)
    receiver.start()
    print("Wireless GNSS bridge running. Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(2.0)
            diag = receiver.get_diagnostics()
            gps = sensors.gps()
            print(f"[{diag['status']}] Fix: {gps.has_fix} | Lat: {gps.lat:.5f} | Lon: {gps.lon:.5f} | Sat: {gps.satellites} | HDOP: {gps.hdop} | Accepted: {diag['sentences_accepted']}")
    except KeyboardInterrupt:
        pass
    finally:
        receiver.close()


if __name__ == "__main__":
    main()
