"""Offline pedestrian reconstruction. One owner supplies time-ordered observations."""
from collections import deque
from dataclasses import dataclass
from enum import Enum
import math
from statistics import median

import navigation as nav


class Mode(str, Enum):
    GNSS_ACTIVE = "GNSS_ACTIVE"
    GNSS_DEGRADED = "GNSS_DEGRADED"
    GHOST_ACTIVE = "GHOST_ACTIVE"
    GHOST_DEGRADED = "GHOST_DEGRADED"
    POSITION_UNAVAILABLE = "POSITION_UNAVAILABLE"
    GNSS_REACQUIRING = "GNSS_REACQUIRING"


def angle(value):
    return (value + 180) % 360 - 180


def vector(value, limit):
    return (isinstance(value, (list, tuple)) and len(value) == 3
            and all(nav.finite_number(x) and abs(x) <= limit for x in value))


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def unit(a):
    size = math.hypot(*a)
    return tuple(x / size for x in a) if size > 1e-8 else None


def offset(origin, north, east):
    """Great-circle direct solution in a local north/east basis, including poles."""
    lat, lon = map(math.radians, origin)
    direction = math.atan2(east, north)
    arc = math.hypot(north, east) / nav.EARTH_MEAN_RADIUS_METRES
    # Rotate the radius vector in its tangent plane; avoids pole singularities.
    x = math.cos(lat)*math.cos(arc) - math.sin(lat)*math.cos(direction)*math.sin(arc)
    y = math.sin(direction)*math.sin(arc)
    z = math.sin(lat)*math.cos(arc) + math.cos(lat)*math.cos(direction)*math.sin(arc)
    return math.degrees(math.atan2(z, math.hypot(x, y))), angle(math.degrees(lon + math.atan2(y, x)))


@dataclass(frozen=True)
class Motion:
    # Body frame forward, left, up (right-handed). SI units, field in microtesla.
    t: float
    accel: tuple
    gyro: tuple = None
    mag: tuple = None
    calibrated: bool = False
    fixed_carry: bool = False


class Gait:
    def __init__(self):
        self.invalidate()

    def invalidate(self):
        self.last = self.up = self.heading = self.field = self.reference_heading = None
        self.armed = False
        self.peak = 0.
        self.crossing = self.previous_peak = None
        self.confidence = 0.
        self.error = "Motion unavailable"
        self.carry = False
        self.gyro_ok = False

    def sample(self, m, declination):
        if not nav.finite_number(m.t) or self.last is not None and m.t <= self.last:
            return False
        dt = m.t - self.last if self.last is not None else 1.
        if self.last is not None and dt > .125:
            self.invalidate()
            self.last = m.t
            self.error = "Motion sampling gap"
            return False
        if dt > .25 or not vector(m.accel, 40) or not 5 < math.hypot(*m.accel) < 17:
            self.invalidate()
            if not vector(m.accel, 40) or not 5 < math.hypot(*m.accel) < 17:
                return False
        self.last = m.t
        self.carry = m.fixed_carry is True
        up = unit(m.accel)
        mix = 1 - math.exp(-dt/.35)
        self.up = up if self.up is None else unit(tuple((1-mix)*a + mix*b for a,b in zip(self.up,up))) or up
        self.gyro_ok = vector(m.gyro, 15)
        predicted = self.reference_heading
        if predicted is not None and self.gyro_ok:
            # Azimuth rate of projected body-forward axis, also valid when tilted.
            ux, uy, uz = self.up
            horizontal2 = 1-ux*ux
            if horizontal2 > .16:
                predicted -= math.degrees((m.gyro[1]*uy + m.gyro[2]*uz)/horizontal2*dt)
        self.reference_heading = predicted % 360 if predicted is not None else None
        self.heading = None
        self.error = "Magnetic heading unavailable"
        if m.calibrated is True and vector(m.mag, 200) and nav.finite_number(declination) and abs(declination) <= 180:
            strength = math.hypot(*m.mag)
            vertical = dot(m.mag, self.up)
            n = unit(tuple(x-vertical*u for x,u in zip(m.mag,self.up)))
            if (20 <= strength <= 75 and (self.field is None or abs(strength-self.field) <= .2*self.field)
                    and n and math.hypot(*(x-vertical*u for x,u in zip(m.mag,self.up))) >= 8
                    and abs(self.up[0]) < .91):
                # east = north cross up
                east_x = n[1]*self.up[2] - n[2]*self.up[1]
                measured = nav.magnetic_to_true_heading(math.degrees(math.atan2(east_x,n[0]))%360,declination)
                if predicted is None or abs(angle(measured-predicted)) <= 23:
                    self.heading = (measured if predicted is None or not self.gyro_ok else
                                    predicted + (1-math.exp(-dt/.4))*angle(measured-predicted)) % 360
                    self.reference_heading = self.heading
                    self.field = strength if self.field is None else self.field + .002*(strength-self.field)
                    self.error = "" if self.carry else "Carry direction unknown"
                else:
                    self.error = "Magnetic innovation"
            else:
                self.error = "Magnetic field or tilt"
        dynamic = math.hypot(*m.accel) - 9.80665
        if dynamic < -.45:
            self.armed = True
        if self.armed and dynamic > .85:
            self.crossing, self.peak, self.armed = m.t, dynamic, False
        if self.crossing is None:
            return False
        self.peak = max(self.peak, dynamic)
        if dynamic > .2 and m.t-self.crossing <= .35:
            return False
        duration = m.t-self.crossing
        interval = m.t-self.previous_peak if self.previous_peak is not None else 0
        self.crossing = None
        if not .035 <= duration <= .35 or self.peak > 5:
            self.previous_peak = None
            return False
        self.previous_peak = m.t
        self.confidence = min(1., self.peak/2, duration/.10)
        return .31 <= interval <= 1.15


class Reconstruction:
    def __init__(self, history=(), limit=35., event=None, save=None, adaptive=True, learn_stride=True):
        if not nav.finite_number(limit) or not 5 <= limit <= 200:
            raise ValueError("Model limit must be 5–200 metres")
        self.limit, self.event, self.save, self.adaptive = limit, event, save, adaptive
        self.learn_stride = learn_stride
        self.history = deque((v for v in history if nav.finite_number(v) and .35 <= v <= 1.25), maxlen=12)
        self.gait = Gait()
        self.mode = Mode.POSITION_UNAVAILABLE
        self.trusted = self.fix_time = self.last_tick = self.seen_stamp = None
        self.previous_anchor = (None, None)
        self.candidate = self.override_candidate = self.window = self.alignment = None
        self.offsets = deque(maxlen=3)
        self.carry_up = None
        self.steps = self.total_steps = 0
        self.north = self.east = self.distance = self.variance = self.missing = 0.
        self.initial = self.radius = 0.
        self.propagated = False
        self.last_event = self.corrected = -math.inf
        self.health = self.band = None
        self.last_health_event = -math.inf
        self.lost = False

    @property
    def stride(self):
        return median(self.history) if self.adaptive and self.history else .72

    @property
    def stride_sigma(self):
        if len(self.history) < 3 or not self.adaptive:
            return .18
        return max(.06, 1.483*median(abs(s-self.stride) for s in self.history))

    def emit(self, kind, **data):
        if self.event:
            self.event(kind, **data)

    def transition(self, mode):
        if self.mode != mode:
            before, self.mode = self.mode, mode
            self.emit("transition", previous=before.value, mode=mode.value)
            if mode in (Mode.GNSS_DEGRADED, Mode.GNSS_REACQUIRING, Mode.GHOST_DEGRADED, Mode.POSITION_UNAVAILABLE):
                self.emit("guidance_suspended", mode=mode.value)

    def forget_alignment(self):
        self.alignment = self.window = None
        self.offsets.clear()
        self.carry_up = None

    def motion(self, sample, declination):
        gait = self.gait
        if gait.last is not None and (not nav.finite_number(sample.t) or sample.t <= gait.last):
            return
        gap = gait.last is not None and sample.t-gait.last > .25
        step = gait.sample(sample, declination)
        tilted = self.carry_up and gait.up and dot(self.carry_up,gait.up) < math.cos(math.radians(20))
        if gap or tilted or gait.error or not gait.carry:
            self.forget_alignment()
        if not step:
            return
        self.total_steps += 1
        if self.window is not None and gait.heading is not None:
            radians = math.radians(gait.heading)
            self.window["cos"] += math.cos(radians)
            self.window["sin"] += math.sin(radians)
        if self.trusted is None or sample.t <= self.fix_time:
            return
        self.steps += 1
        stride = self.stride
        self.distance += stride
        if self.alignment is None or gait.heading is None or not gait.carry:
            self.missing += stride + self.stride_sigma
            return
        rad = math.radians(gait.heading+self.alignment)
        self.north += stride*math.cos(rad)
        self.east += stride*math.sin(rad)
        self.propagated = True
        sigma_heading = math.radians(12 if gait.gyro_ok else 22)
        self.variance += self.stride_sigma**2 + (stride*sigma_heading)**2 + (stride*(1-gait.confidence))**2

    @property
    def estimate(self):
        if self.trusted and self.propagated:
            return offset((self.trusted.lat,self.trusted.lon), self.north,self.east)
        return None

    def calibrate(self, gps, t):
        gait = self.gait
        if gait.last is None or t-gait.last > .25 or gait.error or not gait.carry:
            self.forget_alignment()
            return
        point = (gps.lat,gps.lon)
        uncertainty = self.fix_radius(gps)
        w = self.window
        if w is None:
            self.window = dict(point=point, t=t, steps=self.total_steps, cos=0., sin=0., mid=None, initial=uncertainty)
            return
        elapsed = t-w["t"]
        if elapsed >= 10 and w["mid"] is None:
            w["mid"] = point
        dist = nav.haversine_distance_m(*w["point"],*point)
        if elapsed < 20 or (elapsed < 60 and dist < 3*(w["initial"]+uncertainty)):
            return
        self.window = None
        count = self.total_steps-w["steps"]
        if (elapsed > 62 or count < 20 or not .55 <= dist/elapsed <= 2.4
                or dist < 3*(w["initial"]+uncertainty) or not .35 <= dist/count <= 1.25
                or math.hypot(w["sin"],w["cos"])/count < .975 or w["mid"] is None):
            self.forget_alignment()
            return
        course = nav.initial_bearing_deg(*w["point"],*point)
        first = nav.initial_bearing_deg(*w["point"],*w["mid"])
        second = nav.initial_bearing_deg(*w["mid"],*point)
        if abs(angle(first-second)) > 18:
            self.forget_alignment()
            return
        candidate = angle(course-math.degrees(math.atan2(w["sin"],w["cos"])))
        if self.offsets and abs(angle(candidate-self.offsets[-1])) > 12:
            self.offsets.clear()
            self.alignment = None
        self.offsets.append(candidate)
        self.carry_up = self.carry_up or gait.up
        if len(self.offsets) >= 2:
            self.alignment = angle(candidate + median(angle(x-candidate) for x in self.offsets))
        if self.adaptive and self.learn_stride:
            self.history.append(dist/count)
            if self.save:
                self.save(tuple(self.history))

    @staticmethod
    def fix_radius(gps):
        # GGA supplies geometry, not metre accuracy. Explicit model prior for it.
        return max(2.,gps.accuracy_m) if gps.accuracy_m is not None else 12.

    @staticmethod
    def quality(gps, wall):
        return (gps.sensor_mode == nav.SensorMode.LIVE_GNSS and type(gps.fix_quality) is int and gps.fix_quality in (1,2,3,4,5)
                and type(gps.satellites) is int and 4 <= gps.satellites <= 99
                and (gps.accuracy_m is None or nav.finite_number(gps.accuracy_m) and gps.accuracy_m > 0)
                and gps.hdop is not None and gps.validate(wall, 2.5, 20., 2.5)[0])

    def commit_fix(self, gps, t):
        if self.lost:
            estimate = self.estimate
            error = nav.haversine_distance_m(*estimate,gps.lat,gps.lon) if estimate else None
            self.emit("correction", source="LIVE GNSS", lat=gps.lat, lon=gps.lon,
                      estimated=estimate, error_m=error, model_m=self.radius, seconds=t-self.fix_time)
            self.corrected = t
        if self.mode == Mode.GNSS_ACTIVE:
            self.calibrate(gps,t)
        self.previous_anchor = self.trusted, self.fix_time
        self.trusted, self.fix_time = gps, t
        self.candidate = self.override_candidate = None
        self.steps = 0
        self.north = self.east = self.distance = self.variance = self.missing = 0.
        self.initial = self.radius = self.fix_radius(gps)
        self.propagated = self.lost = False
        self.band = None
        self.transition(Mode.GNSS_ACTIVE)

    def tick(self, t, wall, gps):
        if not nav.finite_number(t) or self.last_tick is not None and t < self.last_tick:
            raise ValueError("Host monotonic clock regressed")
        dt = 0 if self.last_tick is None else t-self.last_tick
        self.last_tick = t
        age = 0 if self.fix_time is None else max(0.,t-self.fix_time)
        fresh = self.gait.up is not None and self.gait.last is not None and 0 <= t-self.gait.last <= .25
        health = (self.gait.error or ("Fused" if self.gait.gyro_ok else "Magnetic only")) if fresh else "Motion unavailable"
        if health != self.health and t-self.last_health_event >= 1:
            self.health = health
            self.emit("sensor", status=health)
            self.last_health_event = t
        if not fresh:
            self.forget_alignment()
        if self.trusted:
            if not fresh or dt > .25:
                self.missing += min(dt,age)*2.4
            elif self.alignment is None and self.lost:
                self.missing += min(dt,age)*.3
            # Trace of per-step covariance plus allowances for coherent errors.
            self.radius = (self.initial + math.sqrt(self.variance) + self.missing
                           + .22*self.distance + .04*age)
        # A paired accuracy message may refine the same GGA epoch. Keep its age.
        if (self.trusted and gps.has_fix and gps.sensor_mode == nav.SensorMode.LIVE_GNSS
                and gps.timestamp == self.trusted.timestamp and (gps.lat,gps.lon) == (self.trusted.lat,self.trusted.lon)
                and gps.accuracy_m != self.trusted.accuracy_m and nav.finite_number(gps.accuracy_m)
                and gps.accuracy_m > 0):
            if gps.accuracy_m <= 20:
                self.trusted = gps
                self.radius += self.fix_radius(gps)-self.initial
                self.initial = self.fix_radius(gps)
            else:
                # Late receiver evidence invalidates this epoch. Recover the older
                # trusted observation as history; the intervening movement is unknown.
                self.trusted, self.fix_time = self.previous_anchor
                self.previous_anchor = (None,None)
                self.propagated = False
                self.forget_alignment()
                self.north = self.east = self.distance = self.variance = 0.
                self.steps = 0
                age = 0 if self.fix_time is None else max(0.,t-self.fix_time)
                self.missing = 2.4*age
                self.initial = self.fix_radius(self.trusted) if self.trusted else 0.
                self.radius = self.initial+self.missing
                self.emit("sensor",status="Receiver revoked anchor accuracy")
        good = self.quality(gps,wall)
        if good and self.trusted and self.mode == Mode.GNSS_ACTIVE and gps.timestamp == self.trusted.timestamp and age <= 1.5:
            return
        if good and (self.seen_stamp is None or gps.timestamp > self.seen_stamp):
            self.seen_stamp = gps.timestamp
            sample_t = t-(wall-gps.timestamp)
            possible = True
            if self.trusted:
                elapsed = max(0.,sample_t-self.fix_time)
                possible = nav.haversine_distance_m(self.trusted.lat,self.trusted.lon,gps.lat,gps.lon) <= (
                    self.initial+self.fix_radius(gps)+3*elapsed)
            residual = None
            if possible and self.lost and self.estimate:
                residual = nav.haversine_distance_m(*self.estimate, gps.lat,gps.lon)
                possible = residual <= 2*self.radius + self.fix_radius(gps)
            if possible:
                self.override_candidate = None
                if self.mode == Mode.GNSS_ACTIVE and age <= 2.5:
                    self.commit_fix(gps,sample_t)
                    return
                c = self.candidate
                same_epoch = False
                if c and gps.receiver_utc is not None and c[2].receiver_utc is not None:
                    try:
                        same_epoch = abs(float(gps.receiver_utc) - float(c[2].receiver_utc)) < 0.05
                    except ValueError:
                        same_epoch = (gps.receiver_utc == c[2].receiver_utc)
                if same_epoch:
                    return
                if c and 0 < sample_t-c[1] <= 2.5 and nav.haversine_distance_m(c[2].lat,c[2].lon,gps.lat,gps.lon) <= 3*(sample_t-c[1])+2*self.fix_radius(gps):
                    self.candidate = (c[0],sample_t,gps,c[3]+1)
                else:
                    self.candidate = (sample_t,sample_t,gps,1)
                if self.trusted:
                    self.lost = True
                self.window = None
                if self.candidate[3] >= 3 and sample_t-self.candidate[0] >= 1.5:
                    self.commit_fix(gps,sample_t)
                else:
                    self.transition(Mode.GNSS_REACQUIRING)
                return
            # GNSS Consensus Override: If 5 consecutive progressing GNSS fixes agree
            # with each other and meet strict geometry criteria, true satellite geometry
            # overrules drifted dead reckoning while rejecting multipath or coordinate glitches.
            reachable = not self.trusted or (elapsed is not None and nav.haversine_distance_m(
                self.trusted.lat, self.trusted.lon, gps.lat, gps.lon) <= (self.initial + self.fix_radius(gps) + 3.0*elapsed))
            valid_override_quality = (
                gps.accuracy_m is not None and gps.accuracy_m <= 15.0 and
                gps.hdop is not None and gps.hdop <= 2.5 and
                gps.satellites >= 5 and gps.fix_quality in (1, 2)
            )
            if reachable and valid_override_quality and self.lost and residual is not None:
                o = self.override_candidate
                same_override_epoch = False
                if o and gps.receiver_utc is not None and o[2].receiver_utc is not None:
                    try:
                        same_override_epoch = abs(float(gps.receiver_utc) - float(o[2].receiver_utc)) < 0.05
                    except ValueError:
                        same_override_epoch = (gps.receiver_utc == o[2].receiver_utc)
                if same_override_epoch:
                    return
                # Track: (t_start, t_prev, fix_prev, count, fix_start)
                step_dist = nav.haversine_distance_m(o[2].lat, o[2].lon, gps.lat, gps.lon) if o else 0.0
                total_dist = nav.haversine_distance_m(o[4].lat, o[4].lon, gps.lat, gps.lon) if o else 0.0
                dt_step = (sample_t - o[1]) if o else 0.0
                dt_total = (sample_t - o[0]) if o else 0.0
                
                step_ok = o and (0 < dt_step <= 2.5) and (step_dist <= 3.5 * dt_step + 2 * self.fix_radius(gps))
                total_ok = o and (total_dist <= 3.5 * dt_total + 2 * self.fix_radius(gps))
                
                if step_ok and total_ok:
                    self.override_candidate = (o[0], sample_t, gps, o[3] + 1, o[4])
                else:
                    self.override_candidate = (sample_t, sample_t, gps, 1, gps)

                if self.override_candidate[3] >= 5 and sample_t - self.override_candidate[0] >= 3.5:
                    self.emit("gnss_override_pdr", residual_m=residual)
                    self.commit_fix(gps, sample_t)
                    return
                self.candidate = None
                self.transition(Mode.GNSS_REACQUIRING)
                return
            self.candidate = self.override_candidate = None
        if self.candidate and good and gps.timestamp == self.candidate[2].timestamp and t-self.candidate[1] <= 2.5:
            return
        self.candidate = self.window = None
        if self.trusted is None:
            self.transition(Mode.POSITION_UNAVAILABLE)
            return
        self.lost = True
        if age < 2.5:
            self.transition(Mode.GNSS_DEGRADED)
            return
        if self.band is None:
            self.emit("gnss_loss", age_s=age)
        band = min(10,int(self.radius//10))
        if band != self.band:
            self.emit("uncertainty", model_m=self.radius)
            self.band = band
        if self.radius >= self.limit or not fresh and not self.propagated:
            self.transition(Mode.POSITION_UNAVAILABLE)
        elif self.alignment is None or self.gait.heading is None or not self.propagated or not fresh:
            self.transition(Mode.GHOST_DEGRADED)
        else:
            self.transition(Mode.GHOST_ACTIVE)
        if self.estimate and t-self.last_event >= 5:
            self.emit("estimate", source="PDR", lat=self.estimate[0],lon=self.estimate[1],
                      model_m=self.radius, steps=self.steps, distance_m=self.distance, age_s=age)
            self.last_event = t

    def bearing(self, destination):
        if self.mode != Mode.GHOST_ACTIVE or not destination or self.radius >= self.limit or not self.estimate:
            return None
        if self.trusted.accuracy_m is None or self.trusted.accuracy_m > 20 or not nav.validate_wgs84(destination.lat,destination.lon)[0]:
            return None
        coords = (*self.estimate,destination.lat,destination.lon)
        if nav.haversine_distance_m(*coords) <= 2*self.radius:
            return None
        return nav.initial_bearing_deg(*coords)
