"""Software application lifecycle. Hardware adapters supply debounced button edges."""
import time


class DeviceSession:
    def __init__(self):
        self.state = "OFF"
        self.pressed_at = None

    def start(self):
        if self.state != "OFF":
            return False
        self.state = "ACTIVE"
        return True

    def shutdown(self):
        if self.state != "ACTIVE":
            return False
        self.state = "STOPPING"
        self.pressed_at = None
        return True

    def button(self, down, now=None):
        now = time.monotonic() if now is None else now
        if down:
            if self.pressed_at is None:
                self.pressed_at = now
            return False
        started, self.pressed_at = self.pressed_at, None
        if started is None or now-started < 2:
            return False
        return self.start() if self.state == "OFF" else self.shutdown()

    def stopped(self):
        self.state = "OFF"
        self.pressed_at = None
