import base64
import io
import re
import time
from typing import Protocol

from PIL import Image, ImageChops, ImageStat

from . import daemon, server


class FrameStream(Protocol):
    def frame(self) -> Image.Image: ...


class ControlStream(Protocol):
    def act(self, kind, points, size) -> None: ...


def scaled(image, edge):
    ratio = min(1, edge / min(image.size))
    return (
        image.resize(tuple(round(x * ratio) for x in image.size), Image.Resampling.BILINEAR)
        if ratio < 1
        else image
    )


def jpeg(image, quality=80):
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


class AdbFastTransport:
    def __init__(self, adb):
        self.adb = adb

    def frame(self):
        raw = self.adb.run("exec-out", "screencap", "-p")
        return Image.open(io.BytesIO(raw)).convert("RGB")

    def act(self, kind, points, size):
        self.adb.shell("input", "keyevent" if kind == "key" else kind, *points)


class Device:
    def __init__(self, adb, mode):
        self.adb = adb
        self.backend = AdbFastTransport(adb)
        if mode != "adb" and server.cached():
            try:
                self.backend = daemon.Client(adb)
            except (OSError, EOFError, ValueError):
                pass

    def frame(self):
        try:
            return self.backend.frame()
        except (OSError, EOFError, ValueError):
            if isinstance(self.backend, AdbFastTransport):
                raise
            self.backend = AdbFastTransport(self.adb)
            return self.backend.frame()

    def focus(self):
        for subcommand in ("displays", "windows"):
            output = self.adb.shell("dumpsys", "window", subcommand)
            for pattern in (
                r"mCurrentFocus=Window\{[^}]*\s([\w.]+)/",
                r"mFocusedApp=ActivityRecord\{[^}]*\s([\w.]+)/",
            ):
                match = re.search(pattern, output)
                if match:
                    return match[1]
        return ""

    def physical(self, size):
        if isinstance(self.backend, AdbFastTransport):
            return size
        w, h = map(int, re.findall(r"(\d+)x(\d+)", self.adb.shell("wm", "size"))[-1])
        return (h, w) if (w > h) != (size[0] > size[1]) else (w, h)


class SessionImeManager:
    IME = "com.android.adbkeyboard/.AdbIME"

    def __init__(self, adb):
        self.adb = adb
        self.old = None

    def type(self, text):
        if not text:
            raise ValueError("Empty input")
        if text.isascii() and text.isprintable() and "%s" not in text:
            self.adb.shell("input", "text", text.replace(" ", "%s"))
            return
        if self.old is None:
            old = self.adb.shell("settings", "get", "secure", "default_input_method")
            if "/" not in old or self.IME not in self.adb.shell("ime", "list", "-s").splitlines():
                raise RuntimeError("Enabled ADBKeyboard and a restorable IME required")
            self.old = old
            if old != self.IME:
                self.adb.shell("ime", "set", self.IME)
                if self.adb.shell("settings", "get", "secure", "default_input_method") != self.IME:
                    raise RuntimeError("IME switch failed")
        self.adb.shell(
            "am",
            "broadcast",
            "-a",
            "ADB_INPUT_B64",
            "-p",
            "com.android.adbkeyboard",
            "--es",
            "msg",
            base64.b64encode(text.encode()).decode(),
        )

    def close(self):
        if self.old and self.old != self.IME:
            self.adb.shell("ime", "set", self.old)
        self.old = None


class FrameDiffWatcher:
    @staticmethod
    def sample(frame):
        return frame.convert("L").resize((64, 96))

    @staticmethod
    def difference(a, b):
        return ImageStat.Stat(ImageChops.difference(a, b)).mean[0]

    @staticmethod
    def same_frame(a, b, rms_threshold=1.5):
        if a.size != b.size:
            return False
        if a is b:
            return True
        sa = a.convert("L").resize((180, 320))
        sb = b.convert("L").resize((180, 320))
        return ImageStat.Stat(ImageChops.difference(sa, sb)).rms[0] <= rms_threshold

    def wait(self, stream, initial, timeout=2.5, after_action=True, min_settle=0.85):
        end = time.monotonic() + timeout
        previous = self.sample(initial)
        frame = initial
        changed = False
        stable = 0
        start = time.monotonic()
        needed = 4 if after_action else 2
        while time.monotonic() < end:
            time.sleep(0.05)
            frame = stream.frame()
            current = self.sample(frame)
            if self.difference(previous, current) > 1.1:
                changed = True
                stable = 0
            else:
                stable += 1
            elapsed = time.monotonic() - start
            if stable >= needed and (
                not after_action
                or (elapsed >= min_settle and (changed or elapsed >= min_settle + 0.1))
            ):
                return frame, True
            previous = current
        return frame, False
