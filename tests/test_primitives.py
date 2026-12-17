from unittest.mock import Mock

import pytest
from PIL import Image

from phonestream.config import load
from phonestream.core import actions, store
from phonestream.perception.tree import UiTreeReader


def test_tree():
    adb = Mock()
    adb.run.return_value = '<hierarchy><node text="长文本" bounds="[1,2][3,4]"/><node password="true" text="secret" bounds="[1,2][3,4]"/></hierarchy>done'.encode()
    assert UiTreeReader(adb).read() == [dict(text="长文本", bounds=[1, 2, 3, 4], id="")]


@pytest.mark.parametrize(
    "kind", ["tap", "swipe", "type", "tap-text", "open-url", "ocr", "tree", "frame", "wait-idle"]
)
def test_primitive(kind, monkeypatch, tmp_path):
    monkeypatch.setattr(store, "STATE", tmp_path)
    device = Mock()
    device.frame.return_value = Image.new("RGB", (100, 200))
    device.adb.run.return_value = b""
    device.adb.shell.return_value = ""
    control = actions.Controls(device, load(tmp_path / "config"))
    monkeypatch.setattr(actions.ocr, "read", lambda _: [dict(text="搜索", bounds=[0, 0, 20, 40])])
    params = {
        "text": {"open-url": "https://example.org", "type": "hello"}.get(kind, "搜索"),
        "points": [1, 2, 3, 4] if kind == "swipe" else [1, 2],
    }
    result = control.primitive(store.new_id(), {"kind": kind, **params})
    assert result["status"] == "completed"
    if kind == "tap-text":
        device.backend.act.assert_called_once_with("tap", [10, 20], (100, 200))
    if kind == "frame":
        assert Image.open(result["screenshots"][0]).size == (100, 200)
    if kind == "wait-idle":
        assert result["idle"]
