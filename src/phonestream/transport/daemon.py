"""One authenticated loopback daemon per serial, with bounded idle lifetime."""

import hashlib
import io
import json
import os
import secrets
import socket
import struct
import subprocess
import sys
import time

from filelock import FileLock
from PIL import Image

from phonestream.config import STATE, private

from .adb import Adb
from .scrcpy import ScrcpyTransport, receive


def root_for(serial):
    return private(STATE / hashlib.sha256(serial.encode()).hexdigest()[:24])


def serve(serial):
    root = root_for(serial)
    info = root / "stream.json"
    stream = ScrcpyTransport(Adb(serial))
    with FileLock(str(root / "daemon.lock"), timeout=0), socket.socket() as listener:
        try:
            stream.start()
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(1)
            token = secrets.token_hex(32)
            temp = info.with_suffix(".tmp")
            temp.write_text(json.dumps([listener.getsockname()[1], token]))
            os.replace(temp, info)
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline and not stream.error:
                try:
                    client, _ = listener.accept()
                except TimeoutError:
                    continue
                with client:
                    client.settimeout(2)
                    try:
                        request = client.makefile("rb").readline(1024)
                        auth, kind, points, size = json.loads(request)
                        if not secrets.compare_digest(token, auth):
                            continue
                        deadline = time.monotonic() + 90
                        if kind == "frame":
                            buf = io.BytesIO()
                            stream.frame().save(buf, "JPEG", quality=94)
                            data = buf.getvalue()
                        elif kind in ("tap", "swipe", "key"):
                            stream.act(kind, points, size)
                            data = b"ok"
                        else:
                            continue
                        client.sendall(struct.pack(">I", len(data)) + data)
                    except (TypeError, ValueError, OSError, RuntimeError, struct.error):
                        continue
        finally:
            info.unlink(missing_ok=True)
            stream.close()


class Client:
    def __init__(self, adb):
        self.root = root_for(adb.serial)
        self.info = self.root / "stream.json"
        with FileLock(str(self.root / "spawn.lock"), timeout=16):
            try:
                self.frame()
                return
            except (EOFError, OSError, ValueError):
                pass
            proc = subprocess.Popen(
                [sys.executable, "-m", "phonestream.transport.daemon", adb.serial],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            end = time.monotonic() + 13
            while proc.poll() is None and time.monotonic() < end:
                if self.info.exists():
                    try:
                        self.frame()
                        return
                    except (EOFError, OSError, ValueError):
                        pass
                time.sleep(0.05)
            raise ConnectionError("No scrcpy daemon")

    def request(self, kind, points=(), size=()):
        port, token = json.loads(self.info.read_text())
        with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
            sock.sendall((json.dumps([token, kind, points, size]) + "\n").encode())
            length = struct.unpack(">I", receive(sock, 4))[0]
            if length > 32 * 1024 * 1024:
                raise ValueError("Oversized reply")
            return receive(sock, length)

    def frame(self):
        return Image.open(io.BytesIO(self.request("frame"))).convert("RGB")

    def act(self, *args):
        if self.request(*args) != b"ok":
            raise RuntimeError("Unconfirmed control, refusing replay")


if __name__ == "__main__":
    serve(sys.argv[1])
