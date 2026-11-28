"""Linux host integration, bounded motion input and atomic stride calibration."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import threading
import time

import navigation as nav
from ghost_mode import Mode, Motion, Reconstruction


class StrideStore:
    """Single coalescing writer. Persist only stride windows, never coordinates."""
    def __init__(self, path):
        self.path = Path(path)
        self.error = ""
        self.stored = ()
        self.condition = threading.Condition()
        self.pending = self.worker = None
        self.closed = False

    @staticmethod
    def check(db):
        if db.execute("pragma application_id").fetchone()[0] != 0x53584731:
            raise ValueError("Unknown stride calibration database")

    def load(self):
        if not self.path.exists():
            return ()
        try:
            with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True, timeout=.1)) as db:
                self.check(db)
                rows = [s for s, in db.execute("select metres from strides order by slot limit 13")]
            if len(rows) > 12 or not all(nav.finite_number(s) and .35 <= s <= 1.25 for s in rows):
                raise ValueError("Invalid stride windows")
            self.stored = tuple(rows)
            return self.stored
        except (sqlite3.Error, ValueError, OSError) as exc:
            self.error = str(exc)
            return ()

    def submit(self, values):
        with self.condition:
            if self.closed or self.error:
                return
            self.pending = values
            if self.worker is None:
                self.worker = threading.Thread(target=self._write, name="stride-writer", daemon=True)
                self.worker.start()
            self.condition.notify()

    def _write(self):
        try:
            with closing(sqlite3.connect(self.path, timeout=.5)) as db:
                db.execute("pragma synchronous=FULL")
                while True:
                    with self.condition:
                        self.condition.wait_for(lambda: self.pending is not None or self.closed)
                        values, self.pending = self.pending, None
                        if values is None:
                            return
                    with db:
                        db.execute("begin immediate")
                        if not db.execute("select 1 from sqlite_master limit 1").fetchone() and db.execute("pragma application_id").fetchone()[0] == 0:
                            db.execute("pragma application_id=0x53584731")
                            db.execute("create table strides(slot integer primary key, metres real not null)")
                        self.check(db)
                        existing = tuple(s for s, in db.execute("select metres from strides order by slot limit 13"))
                        if existing != self.stored:
                            raise ValueError("Stride history changed in another session")
                        db.execute("delete from strides")
                        db.executemany("insert into strides values(?,?)", enumerate(values))
                    self.stored = values
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.error = str(exc)

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify()
        if self.worker:
            self.worker.join(timeout=2)


class MotionPipe:
    """Read an explicitly configured local driver FIFO without waiting for a writer."""
    def __init__(self, path):
        self.fd = os.open(path, os.O_NONBLOCK | os.O_RDONLY | os.O_NOFOLLOW)
        if not stat.S_ISFIFO(os.fstat(self.fd).st_mode):
            os.close(self.fd)
            raise ValueError("Motion input must be a local FIFO")
        self.buffer = b""
        self.discard = False

    def poll(self, now, accept, invalidate):
        try:
            chunk = os.read(self.fd, 8192)
        except BlockingIOError:
            return
        if not chunk:
            self.buffer = b""
            self.discard = False
            return
        lines = (self.buffer + chunk).split(b"\n")
        self.buffer = lines.pop()
        for line in lines:
            if self.discard:
                self.discard = False
                continue
            try:
                if len(line) > 512:
                    raise ValueError()
                m = Motion(**json.loads(line))
                if not nav.finite_number(m.t) or not 0 <= now-m.t <= .25:
                    raise ValueError()
                accept(m)
            except (TypeError, ValueError, RecursionError):
                invalidate()
        if len(self.buffer) > 512:
            self.discard = True
            self.buffer = b""
            invalidate()

    def close(self):
        os.close(self.fd)


class GhostRuntime:
    def __init__(self, directory, pipe=None, limit=35., clock=time.monotonic):
        self.clock = clock
        self.store = StrideStore(Path(directory)/"survivex-stride.sqlite")
        self.pipe = MotionPipe(pipe) if pipe else None
        self.limit = limit
        self.engine = Reconstruction(self.store.load(), limit, self.event, self.store.submit)
        self.recorder = None
        self.enabled = False
        self.record_session = None
        self.source_identity = None

    def event(self, kind, **data):
        if self.recorder and not self.recorder.closed:
            self.recorder.emit("ghost", "observation", event=kind, **data)

    def tick(self, ui, wall):
        active = ui.sensor_mode == nav.SensorMode.LIVE_GNSS
        self.recorder = ui.recorder if active else None
        now = self.clock()
        if not active:
            if self.enabled:
                self.engine = Reconstruction(tuple(self.engine.history), self.limit, self.event, self.store.submit)
                self.enabled = False
            return
        self.enabled = True
        rec_id = self.recorder.id if self.recorder and not self.recorder.closed else None
        if rec_id != self.record_session:
            self.record_session = rec_id
            if rec_id:
                self.event("snapshot", mode=self.engine.mode.value)
        ui.live_sensors.gps()
        source = getattr(ui.live_sensors, "selected", None)
        if source is not None and self.source_identity is not None and source != self.source_identity:
            self.engine = Reconstruction(tuple(self.engine.history), self.limit, self.event, self.store.submit)
            self.event("sensor", status="GNSS source changed; reacquiring")
        if source is not None:
            self.source_identity = source
        if self.pipe:
            def invalidate():
                self.engine.gait.invalidate()
                self.engine.forget_alignment()
            self.pipe.poll(now, lambda m: self.engine.motion(m,ui.live_declination),invalidate)
        self.engine.tick(now, wall, ui.live_sensors.gps())

    def compass(self, declination):
        gait = self.engine.gait
        if (not self.enabled or gait.last is None or gait.heading is None
                or not nav.finite_number(declination)):
            return None
        age = self.clock()-gait.last
        if not 0 <= age <= .25:
            return None
        # NavigationState consumes calibrated magnetic azimuth and converts it
        # with the selected local declination. Preserve the measurement's age.
        return nav.CompassReading((gait.heading-declination)%360,time.time()-age,True)

    def gps(self, raw):
        trusted = self.engine.trusted
        if (self.enabled and self.engine.mode == Mode.GNSS_ACTIVE and trusted == raw
                and self.clock()-self.engine.fix_time <= 2.5):
            return raw
        return nav.GPSReading(0.,0.,has_fix=False,sensor_mode=nav.SensorMode.LIVE_GNSS)

    def close(self):
        if self.pipe:
            self.pipe.close()
        self.store.close()


def add_options(parser):
    parser.add_argument("--motion-fifo", help="Local calibrated sensor driver's monotonic JSON-lines FIFO")
    parser.add_argument("--ghost-limit", type=float, default=35., help="Suspend estimated bearings at this model radius in metres (5–200)")
