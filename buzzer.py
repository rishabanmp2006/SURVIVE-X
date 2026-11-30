"""
SURVIVE-X — Audio Feedback Interface & Mock Buzzer
Provides non-blocking sound event dispatch with persistence preference.
Target: PWM/GPIO Buzzer on Arduino UNO Q (mockable / disabled by default).
"""
import os
import tempfile
from enum import Enum, auto
from pathlib import Path
from typing import List, Optional


class SoundEvent(Enum):
    KEYPRESS = auto()
    CONFIRM = auto()
    NAV_START = auto()
    NAV_ARRIVE = auto()
    WARNING = auto()
    FAULT = auto()


class AudioFeedback:
    """
    Non-blocking sound feedback manager.
    Tracks audio events, persists user sound preference, and dispatches buzzer signals.
    """
    def __init__(self, storage_dir: Optional[Path] = None, enabled: bool = False):
        self.storage_dir = Path(storage_dir) if storage_dir else Path.cwd()
        self.pref_file = self.storage_dir / ".survivex-sound"
        self._enabled = enabled
        if not enabled and self.pref_file.exists():
            try:
                content = self.pref_file.read_text().strip()
                self._enabled = "sound_feedback=1" in content or content == "1"
            except Exception:
                # Corrupted or unreadable settings file: safely recover to disabled
                self._enabled = False
        self.event_log: List[SoundEvent] = []

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, val: bool) -> None:
        self.set_enabled(val)

    def set_enabled(self, val: bool) -> bool:
        self._enabled = bool(val)
        try:
            if self._enabled:
                with tempfile.NamedTemporaryFile(dir=self.storage_dir, delete=False) as tmp:
                    tmp.write(b"sound_feedback=1\n")
                    tmp.flush()
                    os.fsync(tmp.fileno())
                os.replace(tmp.name, self.pref_file)
            else:
                self.pref_file.unlink(missing_ok=True)
        except OSError:
            pass
        return self._enabled

    def toggle(self) -> bool:
        return self.set_enabled(not self._enabled)

    def play(self, event: SoundEvent) -> bool:
        """
        Dispatches audio event non-blockingly.
        Records event into log for verification and hardware bridge dispatch.
        """
        self.event_log.append(event)
        if not self._enabled:
            return False
        # Physical buzzer dispatch: on UNO Q Linux side, would write to sysfs pwm/gpio
        return True


# Default singleton instance
buzzer = AudioFeedback()
