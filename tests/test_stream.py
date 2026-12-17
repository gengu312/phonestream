"""Exercise real TCP handshake, PyAV decoding and control without a phone."""

import socket
import struct
import threading
from unittest.mock import Mock

import av
from PIL import Image

from phonestream.transport import scrcpy


def test_loopback_stream(monkeypatch):
    adb = Mock(command=["adb"])
    adb.shell.return_value = "Physical size: 1080x2400"
    proc = Mock()
    proc.poll.return_value = None
    monkeypatch.setattr(scrcpy.server, "cached", lambda: True)
    monkeypatch.setattr(scrcpy.subprocess, "Popen", lambda *a, **kw: proc)
    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height = 64, 128
    encoder.pix_fmt = "yuv420p"
    encoder.options = {"tune": "zerolatency", "bf": "0"}
    frame = av.VideoFrame.from_image(Image.new("RGB", (64, 128), "blue"))
    payload = bytes((encoder.encode(frame) + encoder.encode(None))[0])
    received = []
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(5)
        port = listener.getsockname()[1]
        adb.run.return_value = str(port).encode()

        def peer():
            with listener.accept()[0] as video:
                video.sendall(b"\0")
                with listener.accept()[0] as control:
                    control.settimeout(4)
                    video.sendall(
                        bytes(64)
                        + struct.pack(">4sIIQI", b"h264", 64, 128, 1 << 62, len(payload))
                        + payload
                    )
                    received.append(scrcpy.receive(control, 64))

        thread = threading.Thread(target=peer, daemon=True)
        thread.start()
        stream = scrcpy.ScrcpyTransport(adb)
        try:
            stream.start()
            assert stream.frame().getpixel((1, 1))[2] > 220
            stream.act("tap", [10, 20], (64, 128))
            thread.join(4)
            assert received == [scrcpy.touch(0, 10, 20, 64, 128) + scrcpy.touch(1, 10, 20, 64, 128)]
        finally:
            stream.close()
        adb.run.assert_called_with("forward", "--remove", f"tcp:{port}")
