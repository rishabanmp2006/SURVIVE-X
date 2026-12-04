"""Bounded host-side sensor ingestion; hardware-specific readers supply samples."""
from dataclasses import replace
import math
import re
import threading
import time

import navigation as nav


class LiveSensors:
    def __init__(self, clock=time.time, monotonic=time.monotonic):
        self.clock = clock
        self.monotonic = monotonic
        self._receiver_monotonic = None
        self.gnss_state = "disconnected"
        self._reacquiring = False
        self.lock = threading.RLock()
        self._gps = None
        self._compass = None
        self._line = bytearray()
        self._overflow = False
        self._receiver_time = None
        self._accuracy_sample = None

    def disconnect_gnss(self):
        with self.lock:
            self._gps = None
            self._accuracy_sample = None
            self._receiver_time = None
            self._receiver_monotonic = None
            self._reacquiring = True
            self.gnss_state = "disconnected"
            self._line.clear()
            self._overflow = False

    def disconnect_compass(self):
        with self.lock:
            self._compass = None

    def gps(self):
        with self.lock:
            return self._gps or nav.GPSReading(0, 0, timestamp=0, has_fix=False,
                                                sensor_mode=nav.SensorMode.LIVE_GNSS)

    def compass(self):
        with self.lock:
            if self._compass and not nav.fresh_sample(self._compass.timestamp, self.clock(), 2.0):
                self._compass = None
            return self._compass

    def compass_age_ms(self):
        with self.lock:
            if not self._compass:
                return None
            return round((self.clock() - self._compass.timestamp) * 1000.0, 1)

    def compass_status(self):
        with self.lock:
            if not self._compass:
                return "UNAVAILABLE"
            if not nav.fresh_sample(self._compass.timestamp, self.clock(), 2.0):
                return "STALE"
            if not self._compass.is_calibrated:
                return "UNCALIBRATED"
            if self._compass.magnetic_disturbance:
                return f"DISTURBED:{self._compass.disturbance_reason or 'FIELD'}"
            return "LIVE"

    def compass_sample(
        self,
        magnetic_heading,
        calibrated,
        timestamp=None,
        *,
        field_mag=None,
        ref_field_mag=None,
        magnetic_disturbance=False,
        disturbance_reason="",
        cal_status="VERIFIED",
        alignment_verified=True,
        sensor_rate_hz=None,
    ):
        # Calibration, axis orientation and level assumption belong to the
        # selected sensor driver. Never assume that a raw vector is a heading.
        stamp = self.clock() if timestamp is None else timestamp
        if (type(calibrated) is not bool or not nav.finite_number(magnetic_heading)
                or not 0 <= magnetic_heading < 360 or not nav.finite_number(stamp)):
            self.disconnect_compass()
            return False
        with self.lock:
            self._compass = nav.CompassReading(
                magnetic_heading,
                stamp,
                calibrated,
                field_mag=field_mag,
                ref_field_mag=ref_field_mag,
                magnetic_disturbance=bool(magnetic_disturbance),
                disturbance_reason=str(disturbance_reason or ""),
                cal_status=str(cal_status or "VERIFIED"),
                alignment_verified=bool(alignment_verified),
                sensor_rate_hz=sensor_rate_hz,
            )
        return True

    def feed_nmea(self, data):
        """Accept bytes from a configured NMEA source. Only checksummed GGA fixes update state."""
        if not isinstance(data, bytes):
            raise TypeError('NMEA input must be bytes')
        with self.lock:
            return self._feed_nmea_locked(data)

    def _feed_nmea_locked(self, data):
        accepted = 0
        for byte in data:
            if byte == 10:
                if not self._overflow:
                    try:
                        if self._parse_gga(bytes(self._line).rstrip(b'\r')):
                            accepted += 1
                    except (ValueError, UnicodeError, IndexError, OverflowError):
                        if bytes(self._line).startswith((b'$GPGGA', b'$GNGGA', b'$GLGGA', b'$GAGGA')):
                            self._gps = None
                self._line.clear()
                self._overflow = False
            elif not self._overflow:
                if len(self._line) >= 127:
                    self._line.clear()
                    self._overflow = True
                else:
                    self._line.append(byte)
        return accepted

    @staticmethod
    def _coordinate(value, hemisphere, degrees):
        if hemisphere not in (('N','S') if degrees==2 else ('E','W')):
            raise ValueError('invalid hemisphere')
        if not re.fullmatch(r'[0-9]{%d}[0-9]{2}\.[0-9]{1,8}' % degrees, value):
            raise ValueError('invalid coordinate')
        degree = int(value[:degrees])
        minutes = float(value[degrees:])
        limit = 90 if degrees==2 else 180
        if not math.isfinite(minutes) or not 0 <= minutes < 60 or degree > limit or (degree == limit and minutes):
            raise ValueError('invalid coordinate')
        result = degree + minutes/60
        return -result if hemisphere in ('S','W') else result

    def _with_receiver_accuracy(self, reading):
        if self._accuracy_sample:
            stamp, lat, lon, accuracy, received = self._accuracy_sample
            if (float(stamp) == float(reading.receiver_utc)
                    and 0 <= self.monotonic()-received <= 1
                    and nav.haversine_distance_m(reading.lat, reading.lon, lat, lon) <= 1.5):
                return replace(reading,accuracy_m=max(accuracy,reading.accuracy_m or 0.))
        return reading

    def _pubx_accuracy(self, fields):
        # u-blox 6 protocol §21.2. The auxiliary message cannot create or refresh a fix.
        if (len(fields) not in (21,22) or fields[20] != '0' or len(fields)==22 and fields[21] != ''
                or fields[8] not in ('G3','D3')
                or not re.fullmatch(r'[0-9]{6}(?:\.[0-9]{1,6})?',fields[2])
                or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?',fields[9])):
            return
        lat = self._coordinate(fields[3],fields[4],2)
        lon = self._coordinate(fields[5],fields[6],3)
        accuracy = float(fields[9])
        if not 0 < accuracy <= 1000000:
            return
        self._accuracy_sample = fields[2],lat,lon,accuracy,self.monotonic()
        if self._gps and self._receiver_monotonic is not None and self.monotonic()-self._receiver_monotonic <= 1:
            self._gps = self._with_receiver_accuracy(self._gps)

    def _parse_gga(self, line):
        text = line.decode('ascii')
        if not text.startswith('$') or text.count('*') != 1:
            raise ValueError('invalid NMEA frame')
        content, checksum = text[1:].split('*')
        if not re.fullmatch(r'[0-9A-Fa-f]{2}', checksum):
            raise ValueError('invalid checksum')
        value = 0
        for ch in content:
            value ^= ord(ch)
        if value != int(checksum, 16):
            raise ValueError('checksum mismatch')
        fields = content.split(',')
        if fields[:2] == ['PUBX','00']:
            self._pubx_accuracy(fields)
            return False
        if len(fields[0]) != 5 or fields[0][2:] != 'GGA':
            return False
        if not re.fullmatch(r'[0-9]', fields[6]):
            raise ValueError('invalid quality')
        quality = int(fields[6])
        # Standard GGA satellite fixes; 6/7/8 are estimated/manual/simulation.
        if quality not in (1, 2, 3, 4, 5):
            self._gps = None
            return False
        stamp = fields[1]
        if not re.fullmatch(r'[0-9]{6}(?:\.[0-9]{1,6})?', stamp):
            raise ValueError('invalid receiver time')
        hour, minute, second = int(stamp[:2]), int(stamp[2:4]), float(stamp[4:])
        if hour > 23 or minute > 59 or not 0 <= second < 60:
            raise ValueError('invalid receiver time')
        receiver_time = round(hour*3600 + minute*60 + second, 3)
        lat = self._coordinate(fields[2],fields[3],2)
        lon = self._coordinate(fields[4],fields[5],3)
        if not re.fullmatch(r'[0-9]{1,2}', fields[7]) or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', fields[8]):
            raise ValueError('invalid satellite count or HDOP')
        satellites = int(fields[7])
        hdop = float(fields[8])
        if satellites is None or satellites < 4 or hdop is None or not math.isfinite(hdop) or not 0 < hdop <= 5:
            self._gps = None
            return False
        altitude_msl = float(fields[9]) if fields[9] and fields[10]=='M' else None
        geoid_sep = float(fields[11]) if len(fields) > 11 and fields[11] and len(fields) > 12 and fields[12]=='M' else None
        altitude_ellipsoid = round(altitude_msl + geoid_sep, 3) if altitude_msl is not None and geoid_sep is not None else altitude_msl
        if satellites is not None and not 0 <= satellites <= 99:
            raise ValueError('invalid satellite count')
        now_mono = self.monotonic()
        if self._receiver_monotonic is not None and now_mono - self._receiver_monotonic > 43200:
            self._receiver_time = None
            self._reacquiring = True
            self._gps = None
        sentence_name = fields[0]
        provenance = "NATIVE_GNGGA" if sentence_name == 'GNGGA' else ("RECONSTRUCTED_GPGGA" if sentence_name == 'GPGGA' else f"NATIVE_{sentence_name}")
        if self._receiver_time is not None:
            progress = (receiver_time - self._receiver_time) % 86400
            if progress < 0.05 or progress > 43200:
                if (progress < 0.05 and provenance == "NATIVE_GNGGA"
                        and self._gps is not None and getattr(self._gps, 'provenance', None) == "RECONSTRUCTED_GPGGA"):
                    reading = nav.GPSReading(
                        lat, lon, altitude_msl, self.clock(), True, self._gps.accuracy_m, hdop, satellites,
                        nav.SensorMode.LIVE_GNSS, stamp, quality,
                        altitude_msl_m=altitude_msl, altitude_ellipsoid_m=altitude_ellipsoid,
                        geoid_sep_m=geoid_sep, provenance=provenance
                    )
                    with self.lock:
                        self._gps = self._with_receiver_accuracy(reading)
                        self._receiver_time = receiver_time
                        self._receiver_monotonic = now_mono
                        self.gnss_state = "valid"
                    return True
                return False
        if self._reacquiring:
            self._receiver_time = receiver_time
            self._receiver_monotonic = now_mono
            self._reacquiring = False
            self.gnss_state = "reacquiring"
            self._gps = None
            return False
        reading = nav.GPSReading(
            lat, lon, altitude_msl, self.clock(), True, None, hdop, satellites,
            nav.SensorMode.LIVE_GNSS, stamp, quality,
            altitude_msl_m=altitude_msl, altitude_ellipsoid_m=altitude_ellipsoid,
            geoid_sep_m=geoid_sep, provenance=provenance
        )
        with self.lock:
            self._gps = self._with_receiver_accuracy(reading)
            self._receiver_time = receiver_time
            self._receiver_monotonic = now_mono
            self.gnss_state = "valid"
        return True


class NMEAReader:
    """Read a user-selected POSIX GNSS serial device without blocking the UI."""
    def __init__(self, sensors, path, baud=9600):
        import termios
        speeds = {4800: termios.B4800, 9600: termios.B9600,
                  19200: termios.B19200, 38400: termios.B38400,
                  115200: termios.B115200}
        if baud not in speeds:
            raise ValueError('unsupported NMEA baud')
        self.sensors, self.path, self.speed = sensors, path, speeds[baud]
        self.stopped = threading.Event()
        self.error = ''
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=2)
        self.sensors.disconnect_gnss()

    def _run(self):
        import os
        import select
        import termios
        while not self.stopped.is_set():
            fd = None
            try:
                path = self.path
                if not path:
                    from pathlib import Path
                    candidates = [p for p in Path('/dev/serial/by-id').glob('*')
                                  if 'u-blox' in p.name.lower() or 'ublox' in p.name.lower()]
                    if len(candidates) != 1:
                        self.error = 'Waiting for a unique GNSS device or configured serial port'
                        self.stopped.wait(1)
                        continue
                    path = candidates[0]
                fd = os.open(path, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
                attrs = termios.tcgetattr(fd)
                attrs[0] = attrs[1] = attrs[3] = 0
                attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
                attrs[4] = attrs[5] = self.speed
                attrs[6][termios.VMIN] = 0
                attrs[6][termios.VTIME] = 0
                termios.tcsetattr(fd, termios.TCSANOW, attrs)
                self.error = ''
                while not self.stopped.is_set():
                    if select.select([fd], [], [], 0.25)[0]:
                        chunk = os.read(fd, 512)
                        if not chunk:
                            raise OSError('GNSS device disconnected')
                        self.sensors.feed_nmea(chunk)
            except OSError as exc:
                self.error = str(exc)[:160]
            finally:
                if fd is not None:
                    os.close(fd)
                self.sensors.disconnect_gnss()
            self.stopped.wait(1)
