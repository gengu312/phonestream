import threading
import time
from unittest.mock import Mock

import pytest
from PIL import Image

from phonestream.transport import daemon


def test_daemon_frame_control_and_auth(monkeypatch, tmp_path):
    stream = Mock(error=None)
    stream.frame.return_value = Image.new("RGB", (100, 200), "blue")
    monkeypatch.setattr(daemon, "STATE", tmp_path)
    monkeypatch.setattr(daemon, "ScrcpyTransport", lambda _: stream)
    thread = threading.Thread(target=daemon.serve, args=("fake",), daemon=True)
    thread.start()
    try:
        info = daemon.root_for("fake") / "stream.json"
        end = time.monotonic() + 3
        while not info.exists() and time.monotonic() < end:
            time.sleep(0.01)
        assert info.exists()
        client = daemon.Client(Mock(serial="fake"))
        assert client.frame().size == (100, 200)
        client.act("tap", [1, 2], (100, 200))
        stream.act.assert_called_once_with("tap", [1, 2], [100, 200])
        wrong = tmp_path / "invalid.json"
        wrong.write_text(info.read_text().split(",")[0] + ', "invalid"]')
        client.info = wrong
        with pytest.raises((EOFError, OSError)):
            client.act("tap", [1, 2], (100, 200))
        assert stream.act.call_count == 1
    finally:
        stream.error = EOFError()
        thread.join(3)
    assert not thread.is_alive() and not info.exists()
    stream.close.assert_called_once()
