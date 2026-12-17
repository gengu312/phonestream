"""A private scrcpy 3.3.4 forward tunnel. Never address a shared server or PID."""

import re
import secrets
import socket
import struct
import subprocess
import threading
import time
from collections import deque
from contextlib import suppress

from . import server


def receive(sock, n):
    data = bytearray()
    while len(data) < n:
        part = sock.recv(n - len(data))
        if not part:
            raise EOFError("scrcpy stream closed")
        data.extend(part)
    return bytes(data)


def touch(action, x, y, w, h):
    return struct.pack(
        ">BBQiiHHHII", 2, action, 0xFFFFFFFFFFFFFFFF, x, y, w, h, 0 if action == 1 else 65535, 0, 0
    )


class ScrcpyTransport:
    def __init__(self, adb):
        self.adb = adb
        self.scid = f"{secrets.randbelow(0x7FFFFFFF) + 1:08x}"
        self.remote = f"/data/local/tmp/phonestream-{self.scid}.jar"
        self.frames = deque(maxlen=3)
        self.ready = threading.Event()
        self.video = self.control = self.proc = self.port = None
        self.error = None

    def start(self):
        if not server.cached():
            raise FileNotFoundError("Run pstream doctor --fetch-server")
        sizes = re.findall(r"(\d+)x(\d+)", self.adb.shell("wm", "size"))
        w, h = sorted(map(int, sizes[-1]))
        max_size = min(h, round(720 * h / w / 8) * 8)
        self.adb.run("push", str(server.JAR), self.remote)
        self.port = int(self.adb.run("forward", "tcp:0", "localabstract:scrcpy_" + self.scid))
        self.proc = subprocess.Popen(
            [
                *self.adb.command,
                "shell",
                "CLASSPATH=" + self.remote,
                "app_process",
                "/",
                "com.genymobile.scrcpy.Server",
                server.VERSION,
                "scid=" + self.scid,
                "tunnel_forward=true",
                "audio=false",
                "control=true",
                "clipboard_autosync=false",
                "cleanup=false",
                "power_on=false",
                "max_fps=20",
                f"max_size={max_size}",
                "video_bit_rate=2000000",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        address = ("127.0.0.1", self.port)
        end = time.monotonic() + 4
        while self.proc.poll() is None and time.monotonic() < end:
            try:
                self.video = socket.create_connection(address, 0.6)
                if receive(self.video, 1) == b"\0":
                    break
            except (EOFError, OSError):
                pass
            if self.video:
                self.video.close()
            time.sleep(0.05)
        else:
            raise ConnectionError("Server handshake failed")
        self.control = socket.create_connection(address, 2)
        self.video.settimeout(4)
        receive(self.video, 64)
        if receive(self.video, 12)[:4] != b"h264":
            raise ConnectionError("Expected H.264")
        self.video.settimeout(None)
        threading.Thread(target=self.decode, daemon=True).start()
        if not self.ready.wait(4) or self.error:
            raise ConnectionError("No video frames")

    def decode(self):
        import av

        try:
            codec = av.CodecContext.create("h264", "r")
            codec.thread_count = 1
            config = b""
            while True:
                flags, length = struct.unpack(">QI", receive(self.video, 12))
                if not 0 < length <= 32 * 1024 * 1024:
                    raise ValueError("Invalid video packet")
                data = receive(self.video, length)
                if flags >> 63:
                    config = data
                    continue
                for frame in codec.decode(av.Packet(config + data)):
                    self.frames.append(frame.to_image())
                    self.ready.set()
                config = b""
        except Exception as exc:
            self.error = exc
            self.ready.set()

    def frame(self):
        if self.error:
            raise ConnectionError("Video disconnected") from self.error
        return self.frames[-1]

    def act(self, kind, points, size):
        if tuple(size) != self.frame().size:
            raise RuntimeError("Display changed")
        if kind == "key":
            for action in (0, 1):
                self.control.sendall(struct.pack(">BBIII", 0, action, points[0], 0, 0))
            return
        x, y = points[:2]
        self.control.sendall(touch(0, x, y, *size))
        try:
            if kind == "swipe":
                a, b = points[2:]
                for i in range(1, 13):
                    time.sleep(0.015)
                    self.control.sendall(
                        touch(2, x + (a - x) * i // 12, y + (b - y) * i // 12, *size)
                    )
                x, y = a, b
        finally:
            self.control.sendall(touch(1, x, y, *size))

    def close(self):
        for sock in (self.video, self.control):
            if sock:
                with suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                sock.close()
        if self.proc and self.proc.poll() is None:
            with suppress(OSError, subprocess.TimeoutExpired):
                self.proc.terminate()
                self.proc.wait(timeout=1)
        if self.port:
            with suppress(Exception):
                self.adb.run("forward", "--remove", f"tcp:{self.port}")
        with suppress(Exception):
            self.adb.shell("rm", "-f", self.remote)
