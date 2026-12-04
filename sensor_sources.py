"""Independent GNSS receiver stores and deterministic physical-first selection."""
import threading
import time
import navigation as nav
from hardware_sensors import LiveSensors


class SensorSources:
    def __init__(self, clock=time.time, monotonic=time.monotonic, max_age=3.0):
        self.clock, self.monotonic, self.max_age = clock, monotonic, max_age
        self.physical = LiveSensors(clock=clock, monotonic=monotonic)
        self.wireless = LiveSensors(clock=clock, monotonic=monotonic)
        self.lock = threading.RLock()
        self.selected = None
        self.generation = 0

    def gps(self):
        with self.lock:
            selected = None
            reading = None
            for name in ("physical", "wireless"):
                source = getattr(self, name)
                candidate = source.gps()
                if (candidate.validate(current_time=self.clock(), max_staleness_sec=self.max_age)[0]
                        and source._receiver_monotonic is not None
                        and 0 <= self.monotonic() - source._receiver_monotonic <= self.max_age):
                    selected, reading = name, candidate
                    break
            if selected != self.selected:
                self.selected = selected
                self.generation += 1
            return reading or nav.GPSReading(0, 0, timestamp=0, has_fix=False,
                                             sensor_mode=nav.SensorMode.LIVE_GNSS)

    @property
    def gnss_state(self):
        self.gps()
        return getattr(self, self.selected).gnss_state if self.selected else "disconnected"

    def diagnostics(self):
        curr_gps = self.gps()
        now_mono = self.monotonic()

        def source_info(s):
            g = s.gps()
            age = (now_mono - s._receiver_monotonic) if s._receiver_monotonic is not None else None
            return {
                "state": s.gnss_state,
                "has_fix": g.has_fix,
                "lat": round(g.lat, 6) if g.has_fix else None,
                "lon": round(g.lon, 6) if g.has_fix else None,
                "satellites": g.satellites,
                "hdop": g.hdop,
                "accuracy_m": g.accuracy_m,
                "provenance": getattr(g, 'provenance', None),
                "age_s": round(age, 2) if age is not None else None,
            }

        comp = self.compass()
        return {
            "selected": self.selected,
            "generation": self.generation,
            "has_fix": curr_gps.has_fix,
            "physical": source_info(self.physical),
            "wireless": source_info(self.wireless),
            "compass": {
                "present": comp is not None,
                "calibrated": comp.is_calibrated if comp else False,
                "heading_deg": round(comp.magnetic_heading_deg, 1) if comp else None,
            },
        }

    def compass(self):
        return self.physical.compass()

    def compass_age_ms(self):
        return self.physical.compass_age_ms()

    def compass_status(self):
        return self.physical.compass_status()

    def compass_sample(self, *args, **kwargs):
        return self.physical.compass_sample(*args, **kwargs)

    def disconnect_compass(self):
        return self.physical.disconnect_compass()
