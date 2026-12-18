"""Optional physical touchscreen watcher for human-in-the-loop takeover.

Reads hardware `/dev/input/eventX` via `adb shell getevent -l`. Synthetic scrcpy
injections go through Android's InputManager and do not emit hardware evdev
touch events, so physical finger presses trigger an instant takeover pause.
"""

import re
import subprocess
import threading
from contextlib import suppress

from phonestream.core.events import ControlEvent

_TOUCH_DOWN = re.compile(
    r"(?:BTN_TOUCH\s+DOWN|ABS_MT_TRACKING_ID\s+(?!ffffffff\b)[0-9a-fA-F]{1,8}\b)"
)


def parse_touch_device(getevent_output: str) -> str | None:
    blocks = re.split(r"(?=^add device \d+:)", getevent_output, flags=re.M)
    for block in blocks:
        match = re.search(r"^add device \d+:\s*(/dev/input/event\d+)", block, re.M)
        if not match:
            continue
        has_direct = "INPUT_PROP_DIRECT" in block
        has_mt_x = bool(re.search(r"\b(?:0035|ABS_MT_POSITION_X)\b", block))
        if has_direct and has_mt_x:
            return match.group(1)
    return None


def find_touch_device(adb) -> str | None:
    try:
        output = adb.shell("getevent", "-p", timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_touch_device(output)


def is_touch_down(line: str) -> bool:
    return bool(_TOUCH_DOWN.search(line))


class TouchTakeoverWatcher:
    def __init__(self, adb, bus, device_path: str | None = None):
        self.adb = adb
        self.bus = bus
        self.device_path = device_path
        self._proc = None
        self._thread = None
        self._stop = threading.Event()
        self._triggered = False

    def start(self) -> bool:
        path = self.device_path or find_touch_device(self.adb)
        if not path:
            return False
        self.device_path = path
        try:
            self._proc = subprocess.Popen(
                [*self.adb.command, "shell", "getevent", "-l", path],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                errors="ignore",
            )
        except OSError:
            return False
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()
        return True

    def _watch(self):
        proc = self._proc
        if not proc or not proc.stdout:
            return
        try:
            for line in proc.stdout:
                if self._stop.is_set():
                    break
                if not self._triggered and is_touch_down(line):
                    self._triggered = True
                    self.bus.submit(ControlEvent("HumanTouchTakeover", self.device_path or ""))
                    break
        except (OSError, ValueError):
            pass

    def close(self):
        self._stop.set()
        proc = self._proc
        self._proc = None
        if proc:
            with suppress(OSError):
                proc.terminate()
            with suppress(OSError, subprocess.SubprocessError):
                proc.wait(timeout=1)
            with suppress(OSError):
                if proc.poll() is None:
                    proc.kill()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1)
        self._thread = None
