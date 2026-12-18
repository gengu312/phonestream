import base64
import io
import struct
import threading

import av
import pytest
from PIL import Image

from phonestream.transport import daemon, device, scrcpy, server


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeSocket:
    """In-memory TCP socket stub that blocks on EOF until closed."""

    def __init__(self, incoming=b""):
        self._buf = bytearray(incoming)
        self._cond = threading.Condition()
        self._closed = False
        self.sent = bytearray()
        self.timeout = None

    def settimeout(self, timeout):
        self.timeout = timeout

    def recv(self, size):
        with self._cond:
            while not self._buf and not self._closed:
                self._cond.wait(timeout=0.5)
            if not self._buf:
                return b""
            chunk = bytes(self._buf[:size])
            del self._buf[:size]
            return chunk

    def sendall(self, data):
        self.sent.extend(data)

    def shutdown(self, _how):
        self.close()

    def close(self):
        with self._cond:
            self._closed = True
            self._cond.notify_all()


class FakeProc:
    def __init__(self):
        self.terminated = False
        self.waited = False

    def poll(self):
        return 0 if self.terminated else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        self.waited = True
        return 0


class FakeAdb:
    def __init__(self, serial="emu-5554", png_color=(10, 120, 220)):
        self.serial = serial
        self.command = ["adb", "-s", serial]
        self.run_calls = []
        self.shell_calls = []
        self.wm_size = "Physical size: 1080x2400"
        self.focus_output = "  mCurrentFocus=Window{abc u0 com.example.app/.MainActivity}"
        self.forward_port = 27183
        self.png_color = png_color
        self.ime_current = "com.google.android.inputmethod.latin/.LatinIME"
        self.ime_list = [self.ime_current, device.SessionImeManager.IME]
        self.allow_ime_switch = True

    def _png_bytes(self):
        buf = io.BytesIO()
        Image.new("RGB", (32, 48), self.png_color).save(buf, "PNG")
        return buf.getvalue()

    def run(self, *args, timeout=8):
        self.run_calls.append(args)
        if args[:2] == ("forward", "tcp:0"):
            return f"{self.forward_port}\n".encode()
        if args == ("exec-out", "screencap", "-p"):
            return self._png_bytes()
        return b""

    def shell(self, *args, timeout=8):
        self.shell_calls.append(args)
        if args == ("wm", "size"):
            return self.wm_size
        if args == ("dumpsys", "window", "windows"):
            return self.focus_output
        if args == ("settings", "get", "secure", "default_input_method"):
            return self.ime_current
        if args == ("ime", "list", "-s"):
            return "\n".join(self.ime_list)
        if len(args) == 3 and args[:2] == ("ime", "set"):
            if self.allow_ime_switch:
                self.ime_current = args[2]
            return ""
        return ""


def make_scrcpy_h264_stream(size=(64, 64), color=(220, 30, 30)):
    """Synthesize a real scrcpy video byte stream with PyAV H.264 packets."""
    enc = av.CodecContext.create("libx264", "w")
    enc.width, enc.height = size
    enc.pix_fmt = "yuv420p"
    enc.options = {"tune": "zerolatency", "preset": "ultrafast"}
    enc.open()

    frame = av.VideoFrame.from_image(Image.new("RGB", size, color))
    packets = list(enc.encode(frame)) + list(enc.encode(None))
    raw_packets = [bytes(pkt) for pkt in packets if bytes(pkt)]
    assert raw_packets

    stream = bytearray()
    stream.append(0)  # scrcpy dummy byte
    stream.extend(b"fake-device".ljust(64, b"\0"))  # 64-byte device name
    stream.extend(b"h264" + struct.pack(">II", size[0], size[1]))  # 12-byte codec meta

    if enc.extradata:
        extra = bytes(enc.extradata)
        stream.extend(struct.pack(">QI", 1 << 63, len(extra)))
        stream.extend(extra)
    else:
        # Split Annex-B SPS/PPS from IDR slice so the config-packet branch (flags >> 63) runs
        first = raw_packets[0]
        idr = first.find(b"\x00\x00\x01\x65")
        if idr > 0:
            split = idr - 1 if first[idr - 1 : idr] == b"\x00" else idr
            stream.extend(struct.pack(">QI", 1 << 63, split))
            stream.extend(first[:split])
            raw_packets[0] = first[split:]

    for payload in raw_packets:
        stream.extend(struct.pack(">QI", 0, len(payload)))
        stream.extend(payload)
    return bytes(stream)


# --- ScrcpyTransport ---


def test_scrcpy_random_scid():
    adb = FakeAdb()
    scids = {scrcpy.ScrcpyTransport(adb).scid for _ in range(10)}
    assert len(scids) > 1
    for scid in scids:
        assert len(scid) == 8
        value = int(scid, 16)
        assert 1 <= value <= 0x7FFFFFFF


def test_scrcpy_pyav_decode_control_packets_and_scoped_cleanup(monkeypatch):
    adb = FakeAdb()
    adb.forward_port = 39123
    video_sock = FakeSocket(make_scrcpy_h264_stream((64, 64), (220, 30, 30)))
    control_sock = FakeSocket()
    sockets = iter([video_sock, control_sock])
    spawned = []

    monkeypatch.setattr(server, "cached", lambda: True)
    monkeypatch.setattr(
        scrcpy.socket, "create_connection", lambda addr, timeout=None: next(sockets)
    )
    monkeypatch.setattr(scrcpy.time, "sleep", lambda _s: None)

    def fake_popen(cmd, **kwargs):
        proc = FakeProc()
        spawned.append((cmd, proc))
        return proc

    monkeypatch.setattr(scrcpy.subprocess, "Popen", fake_popen)

    transport = scrcpy.ScrcpyTransport(adb)
    transport.start()
    try:
        # 1. Server launch uses this transport's random scid & private jar path
        assert len(spawned) == 1
        cmd, proc = spawned[0]
        assert f"scid={transport.scid}" in cmd
        assert f"CLASSPATH={transport.remote}" in cmd
        assert ("forward", "tcp:0", f"localabstract:scrcpy_{transport.scid}") in adb.run_calls

        # 2. Real PyAV decode yields expected frame dimensions and dominant red channel
        img = transport.frame()
        assert img.size == (64, 64)
        r, g, b = img.getpixel((32, 32))
        assert r > 180 and g < 80 and b < 80

        # 3. Binary control packets: key, tap, swipe
        transport.act("key", [4], (64, 64))
        key_bytes = bytes(control_sock.sent)
        assert len(key_bytes) == 28
        assert struct.unpack(">BBIII", key_bytes[:14]) == (0, 0, 4, 0, 0)
        assert struct.unpack(">BBIII", key_bytes[14:]) == (0, 1, 4, 0, 0)
        control_sock.sent.clear()

        transport.act("tap", [12, 34], (64, 64))
        tap_bytes = bytes(control_sock.sent)
        assert len(tap_bytes) == 64
        down = struct.unpack(">BBQiiHHHII", tap_bytes[:32])
        up = struct.unpack(">BBQiiHHHII", tap_bytes[32:])
        assert down == (2, 0, 0xFFFFFFFFFFFFFFFF, 12, 34, 64, 64, 65535, 0, 0)
        assert up == (2, 1, 0xFFFFFFFFFFFFFFFF, 12, 34, 64, 64, 0, 0, 0)
        control_sock.sent.clear()

        transport.act("swipe", [0, 0, 24, 48], (64, 64))
        swipe_bytes = bytes(control_sock.sent)
        assert len(swipe_bytes) == 14 * 32  # 1 down + 12 moves + 1 up
        packets = [
            struct.unpack(">BBQiiHHHII", swipe_bytes[i * 32 : (i + 1) * 32]) for i in range(14)
        ]
        assert packets[0][1] == 0 and packets[0][3:5] == (0, 0)
        assert all(p[1] == 2 and p[7] == 65535 for p in packets[1:13])
        assert packets[6][3:5] == (12, 24)
        assert packets[-1][1] == 1 and packets[-1][3:5] == (24, 48) and packets[-1][7] == 0

        # Display size mismatch guard
        with pytest.raises(RuntimeError, match="Display changed"):
            transport.act("tap", [1, 1], (100, 100))
    finally:
        transport.close()

    # 4. Scoped cleanup: only own process, own forward port, own remote jar
    assert proc.terminated and proc.waited
    assert ("forward", "--remove", "tcp:39123") in adb.run_calls
    assert all("--remove-all" not in call for call in adb.run_calls)
    assert ("rm", "-f", transport.remote) in adb.shell_calls
    assert all(call[0] not in ("pkill", "killall", "kill") for call in adb.shell_calls)


# --- Device fallback to in-memory ADB ---


def test_device_falls_back_to_memory_adb_on_init_and_runtime(monkeypatch):
    adb = FakeAdb(png_color=(15, 200, 45))
    monkeypatch.setattr(server, "cached", lambda: True)

    # Fallback during __init__ when daemon.Client fails
    def fail_client(_adb):
        raise ConnectionError("daemon unavailable")

    monkeypatch.setattr(daemon, "Client", fail_client)
    dev = device.Device(adb, mode="auto")
    assert isinstance(dev.backend, device.AdbFastTransport)
    img = dev.frame()
    assert img.size == (32, 48)
    assert img.getpixel((0, 0)) == (15, 200, 45)
    dev.backend.act("tap", [10, 20], (32, 48))
    dev.backend.act("key", [66], (32, 48))
    assert ("input", "tap", 10, 20) in adb.shell_calls
    assert ("input", "keyevent", 66) in adb.shell_calls
    assert dev.focus() == "com.example.app"
    assert dev.physical((32, 48)) == (32, 48)

    # Android 17 / HyperOS: displays reports null virtual displays before the active window
    class DisplayFocusAdb(FakeAdb):
        def shell(self, *args, timeout=8):
            if args == ("dumpsys", "window", "displays"):
                return (
                    "  mCurrentFocus=null\n"
                    "  mFocusedApp=null\n"
                    "  mCurrentFocus=Window{fb21b67 u0 com.android.settings/.MiuiSettings}\n"
                )
            return super().shell(*args, timeout=timeout)

    assert device.Device(DisplayFocusAdb(), mode="adb").focus() == "com.android.settings"

    # Runtime fallback when an active non-ADB backend drops mid-session
    class FailingBackend:
        def frame(self):
            raise EOFError("stream lost")

    monkeypatch.setattr(daemon, "Client", lambda _adb: FailingBackend())
    dev2 = device.Device(adb, mode="auto")
    assert not isinstance(dev2.backend, device.AdbFastTransport)
    assert dev2.physical((48, 32)) == (2400, 1080)  # landscape swaps portrait wm size
    recovered = dev2.frame()
    assert isinstance(dev2.backend, device.AdbFastTransport)
    assert recovered.size == (32, 48)


# --- SessionImeManager Chinese input & restoration ---


def test_session_ime_manager_chinese_input_and_restore():
    adb = FakeAdb()
    orig_ime = adb.ime_current
    ime = device.SessionImeManager(adb)

    # Pure ASCII uses input text directly without touching IME
    ime.type("hello world")
    assert ("input", "text", "hello%sworld") in adb.shell_calls
    assert adb.ime_current == orig_ime

    # Chinese input switches to ADBKeyboard and sends base64 broadcast
    ime.type("你好世界")
    assert adb.ime_current == device.SessionImeManager.IME
    broadcasts = [c for c in adb.shell_calls if c[:2] == ("am", "broadcast")]
    assert len(broadcasts) == 1
    b64_payload = broadcasts[0][-1]
    assert base64.b64decode(b64_payload).decode("utf-8") == "你好世界"

    # Second Chinese call reuses switched IME without redundant ime set
    ime_set_before = [c for c in adb.shell_calls if c[:2] == ("ime", "set")]
    ime.type("再见")
    ime_set_after = [c for c in adb.shell_calls if c[:2] == ("ime", "set")]
    assert len(ime_set_after) == len(ime_set_before) == 1

    # close() restores original IME once (idempotent)
    ime.close()
    assert adb.ime_current == orig_ime
    ime.close()
    assert [c for c in adb.shell_calls if c[:2] == ("ime", "set")] == [
        ("ime", "set", device.SessionImeManager.IME),
        ("ime", "set", orig_ime),
    ]


def test_session_ime_manager_errors():
    adb = FakeAdb()
    ime = device.SessionImeManager(adb)
    with pytest.raises(ValueError):
        ime.type("")

    adb.ime_list = [adb.ime_current]  # ADBKeyboard missing
    with pytest.raises(RuntimeError, match="ADBKeyboard"):
        ime.type("中文")

    adb.ime_list = [adb.ime_current, device.SessionImeManager.IME]
    adb.allow_ime_switch = False
    with pytest.raises(RuntimeError, match="IME switch failed"):
        ime.type("中文")


# --- FrameDiffWatcher static / settled detection ---


def test_frame_diff_watcher_settle_and_timeout(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(device.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(device.time, "sleep", clock.sleep)
    watcher = device.FrameDiffWatcher()

    def solid(val):
        return Image.new("RGB", (64, 96), (val, val, val))

    class SeqStream:
        def __init__(self, frames):
            self._frames = list(frames)
            self._idx = 0

        def frame(self):
            img = self._frames[min(self._idx, len(self._frames) - 1)]
            self._idx += 1
            return img

    # 1. Changes then settles after 2 consecutive static frames
    f_init, f_mid, f_end = solid(0), solid(120), solid(240)
    final, settled = watcher.wait(
        SeqStream([f_mid, f_end, f_end, f_end]), f_init, after_action=True
    )
    assert settled is True
    assert final.getpixel((0, 0)) == (240, 240, 240)

    # 2. Already static with after_action=True waits >= 0.35s before settling
    clock.now = 0.0
    _, settled = watcher.wait(SeqStream([f_init]), f_init, after_action=True)
    assert settled is True
    assert clock.now >= 0.35

    # 3. Already static with after_action=False settles immediately after 2 samples
    clock.now = 0.0
    _, settled = watcher.wait(SeqStream([f_init]), f_init, after_action=False)
    assert settled is True
    assert clock.now < 0.2

    # 4. Continuously changing frames time out with settled=False
    class FlickerStream:
        def __init__(self):
            self.n = 0

        def frame(self):
            self.n += 1
            return solid(0 if self.n % 2 else 255)

    _, settled = watcher.wait(FlickerStream(), f_init, timeout=0.3, after_action=True)
    assert settled is False
