import asyncio
import json
from unittest.mock import AsyncMock, Mock

import httpx
from PIL import Image

from phonestream import cli, server
from phonestream.config import load
from phonestream.core import store
from phonestream.core.actions import Controls
from phonestream.core.events import ControlEvent, EventBus
from phonestream.core.session import Session
from phonestream.models import client
from phonestream.perception import ocr
from phonestream.transport.touch import is_touch_down, parse_touch_device


def test_parse_touch_device_ignores_watch_and_power_keys():
    sample = """
add device 1: /dev/input/event8
  name:     "Xiaomi Smart Band 10 Pro"
  events:
    KEY (0001): 0072 0073
  input props:
    <none>
add device 2: /dev/input/event7
  name:     "Xiaomi_Touch_Input_0"
  events:
    KEY (0001): 014a
    ABS (0003): 0035  : value 0, min 0, max 119999
                0036  : value 0, min 0, max 260799
                0039  : value 0, min 0, max 65535
  input props:
    INPUT_PROP_DIRECT
"""
    assert parse_touch_device(sample) == "/dev/input/event7"
    assert parse_touch_device("add device 1: /dev/input/event2\n  name: \"pwrkey\"\n") is None
    assert is_touch_down("EV_KEY       BTN_TOUCH            DOWN")
    assert is_touch_down("EV_ABS       ABS_MT_TRACKING_ID   0000001a")
    assert not is_touch_down("EV_ABS       ABS_MT_TRACKING_ID   ffffffff")
    assert not is_touch_down("EV_KEY       BTN_TOUCH            UP")


def test_guide_only_plans_without_injecting(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "STATE", tmp_path)
    config = load(tmp_path / "empty")
    device = Mock()
    device.adb.serial = "fake"
    device.focus.return_value = "com.example.app"
    device.frame.return_value = Image.new("RGB", (100, 200), "white")
    monkeypatch.setattr(ocr, "read", Mock(return_value=[dict(text="搜索", bounds=[5, 20, 35, 40])]))
    monkeypatch.setattr(
        client, "predict", AsyncMock(return_value={"kind": "tap", "points": [20, 30]})
    )

    bus = EventBus()
    q = bus.subscribe()
    session = Session(
        store.new_id(),
        Controls(device, config),
        config,
        {"goal": "点搜索", "guide_only": True},
        bus=bus,
    )
    res = asyncio.run(session.run())
    assert res["status"] == "completed"
    assert res["extracted_data"]["guide_only"] is True
    assert res["extracted_data"]["action"] == {"kind": "tap", "points": [20, 30]}
    assert res["extracted_data"]["frame_size"] == [100, 200]
    device.backend.act.assert_not_called()
    kinds = [q.get_nowait().kind for _ in range(q.qsize())]
    assert "ActionPlanned" in kinds and "GuideAnnotation" in kinds


def test_human_touch_takeover_pauses_in_flight_prediction(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "STATE", tmp_path)
    config = load(tmp_path / "empty")
    device = Mock()
    device.adb.serial = "fake"
    device.focus.return_value = "com.example.app"
    device.frame.return_value = Image.new("RGB", (100, 200), "white")
    monkeypatch.setattr(ocr, "read", Mock(return_value=[dict(text="搜索", bounds=[5, 20, 35, 40])]))

    bus = EventBus()

    async def slow_predict(*args):
        bus.submit(ControlEvent("HumanTouchTakeover", "/dev/input/event7"))
        await asyncio.sleep(30)

    monkeypatch.setattr(client, "predict", slow_predict)
    session = Session(store.new_id(), Controls(device, config), config, {"goal": "浏览"}, bus=bus)
    res = asyncio.run(asyncio.wait_for(session.run(), 2))
    assert res["status"] == "paused_takeover"
    assert "Human touched screen" in res["summary"]
    assert (store.folder(res["session_id"]) / "session.json").is_file()
    device.backend.act.assert_not_called()


def test_loopback_event_server_auth_sse_and_override(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "STATE", tmp_path)
    config = load(tmp_path / "empty")
    device = Mock()
    device.adb.serial = "fake"
    device.focus.return_value = "com.example.app"
    image = Image.new("RGB", (100, 200), "white")
    device.frame.return_value = image
    monkeypatch.setattr(server, "load", lambda: config)
    monkeypatch.setattr(server, "Adb", lambda _: device.adb)
    monkeypatch.setattr(server, "Device", lambda *args: device)
    monkeypatch.setattr(server, "root_for", lambda _: tmp_path)
    monkeypatch.setattr(ocr, "read", Mock(return_value=[dict(text="搜索", bounds=[5, 20, 35, 40])]))
    monkeypatch.setattr(
        client, "predict", AsyncMock(return_value={"kind": "tap", "points": [20, 30]})
    )

    async def exercise():
        srv = server.LoopbackEventServer(token="secret-token")
        port = await srv.start(0)
        base = f"http://127.0.0.1:{port}"
        try:
            async with httpx.AsyncClient(trust_env=False) as http:
                unauth = await http.get(f"{base}/health")
                assert unauth.status_code == 401

                headers = {"Authorization": "Bearer secret-token"}
                health = await http.get(f"{base}/health", headers=headers)
                assert health.status_code == 200
                assert health.json()["status"] == "ok"

                started = await http.post(
                    f"{base}/sessions",
                    headers=headers,
                    json={"goal": "点搜索", "guide_only": True},
                )
                assert started.status_code == 202
                sid = started.json()["session_id"]

                events = []
                async with http.stream(
                    "GET", f"{base}/sessions/{sid}/events?token=secret-token"
                ) as stream:
                    assert stream.status_code == 200
                    async for line in stream.aiter_lines():
                        if line.startswith("data: "):
                            events.append(json.loads(line[6:]))
                kinds = [e["kind"] for e in events]
                assert "GuideAnnotation" in kinds
                assert "SessionFinished" in kinds

                st = await http.get(f"{base}/sessions/{sid}", headers=headers)
                assert st.status_code == 200
                assert st.json()["status"] == "completed"

                ui = await http.get(f"{base}/ui?token=secret-token")
                assert ui.status_code == 200
                assert "PhoneStream Live HUD" in ui.text

                frame = await http.get(f"{base}/sessions/{sid}/frame.jpg?token=secret-token")
                assert frame.status_code == 200
                assert frame.headers["content-type"] == "image/jpeg"
                assert frame.content[:2] == b"\xff\xd8"
        finally:
            await srv.close()

    asyncio.run(exercise())


def test_voice_transcript_overrides_running_session(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "STATE", tmp_path)
    config = load(tmp_path / "empty")
    device = Mock()
    device.adb.serial = "fake"
    device.focus.return_value = "com.example.app"
    device.frame.return_value = Image.new("RGB", (100, 200), "white")
    monkeypatch.setattr(ocr, "read", Mock(return_value=[dict(text="搜索", bounds=[5, 20, 35, 40])]))
    bus = EventBus()

    async def slow_predict(*args):
        bus.submit(ControlEvent("VoiceTranscriptChunk", "点击搜索"))
        await asyncio.sleep(30)

    monkeypatch.setattr(client, "predict", slow_predict)
    session = Session(store.new_id(), Controls(device, config), config, {"goal": "浏览"}, bus=bus)
    res = asyncio.run(asyncio.wait_for(session.run(), 2))
    assert res["status"] == "completed"
    device.backend.act.assert_called_once()


def test_cli_parser_accepts_optional_m51_flags():
    p = cli.parser()
    args = p.parse_args(["run", "测试", "--guide-only", "--touch-takeover", "--json"])
    assert args.guide_only is True
    assert args.touch_takeover is True
    srv_args = p.parse_args(["serve", "--port", "9001", "--open"])
    assert srv_args.command == "serve" and srv_args.port == 9001 and srv_args.open is True
