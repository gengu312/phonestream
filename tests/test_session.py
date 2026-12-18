import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from phonestream import cli
from phonestream.config import load
from phonestream.core import store
from phonestream.core.actions import Controls
from phonestream.core.events import ControlEvent, EventBus
from phonestream.core.guard import classify
from phonestream.core.session import Session
from phonestream.core.state import StateFingerprinter
from phonestream.models import client, decision
from phonestream.perception import ocr
from phonestream.router.registry import DeepLinkRegistry


@pytest.fixture
def rig(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "STATE", tmp_path)
    config = load(tmp_path / "empty")
    device = Mock()
    device.adb.serial = "fake"
    device.focus.return_value = "com.example.app"
    image = Image.new("RGB", (100, 200), "white")
    device.frame.return_value = image
    monkeypatch.setattr(ocr, "read", Mock(return_value=[dict(text="搜索", bounds=[5, 20, 35, 40])]))
    monkeypatch.setattr(cli, "load", lambda: config)
    monkeypatch.setattr(cli, "Adb", lambda _: device.adb)
    monkeypatch.setattr(cli, "Device", lambda *args: device)
    monkeypatch.setattr(cli, "root_for", lambda _: tmp_path)
    monkeypatch.setattr(
        "phonestream.transport.device.FrameDiffWatcher.wait", lambda *a: (image, True)
    )
    monkeypatch.setattr(
        client, "predict", AsyncMock(return_value={"kind": "finish", "text": "done"})
    )
    monkeypatch.setattr(decision.SystemOneDecisionClient, "ask", AsyncMock())
    return device, config


@pytest.mark.parametrize(
    "term",
    [
        "支付",
        "转 账",
        "转帐",
        "付款",
        "订单结算",
        "立即购买",
        "提 交 订 单",
        "密码",
        "验证码",
        "生物识别",
        "刷脸",
        "授权",
        "允许",
        "高危权限",
        "PAY NOW",
        "Place Order",
        "checkout",
        "Passcode",
        "fingerprint",
        "OTP",
        "permission",
        "%E6%94%AF%E4%BB%98",
    ],
)
def test_red_never_injects(rig, term):
    device, _ = rig
    ocr.read.return_value = [dict(text=term, bounds=[0, 0, 20, 20])]
    result = cli.execute("tap", points=[1, 2], auto_confirm=True)
    assert result["status"] == "paused_takeover"
    assert Image.open(result["screenshots"][0]).size == (100, 200)
    resumed = cli.execute("resume", session_id=result["session_id"], auto_confirm=True)
    assert resumed["status"] == "completed"
    device.backend.act.assert_not_called()


def test_red_goal_before_cloud_and_resume(rig):
    device, config = rig
    config["decision"]["profile"] = "laya"
    ocr.read.return_value = [dict(text="支付", bounds=[0, 0, 20, 20])]
    result = cli.execute("run", goal="查价格", auto_confirm=True)
    assert result["status"] == "paused_takeover"
    client.predict.assert_not_awaited()
    decision.SystemOneDecisionClient.ask.assert_not_awaited()
    ocr.read.return_value = [dict(text="搜索", bounds=[0, 0, 30, 20])]
    decision.SystemOneDecisionClient.ask.side_effect = TimeoutError
    resumed = cli.execute("resume", session_id=result["session_id"])
    assert resumed["status"] == "completed"
    device.backend.act.assert_not_called()


def test_yellow_needs_approval_and_rechecks_red(rig):
    device, _ = rig
    ocr.read.return_value = [dict(text="删除", bounds=[1, 2, 30, 40])]
    result = cli.execute("run", goal="点击删除")
    assert result["status"] == "paused_confirm"
    assert cli.execute("resume", session_id=result["session_id"])["status"] == "paused_confirm"
    ocr.read.return_value = [dict(text="立即付款", bounds=[1, 2, 30, 40])]
    assert (
        cli.execute("resume", session_id=result["session_id"], auto_confirm=True)["status"]
        == "paused_takeover"
    )
    device.backend.act.assert_not_called()


@pytest.mark.parametrize(
    "confidence,red,taps,vlm,status",
    [
        (0.85, 0.2, 1, 0, "max_steps"),
        (0.84, 0.2, 0, 1, "completed"),
        (0.99, 0.70, 0, 0, "paused_takeover"),
    ],
)
def test_decision_in_session(rig, confidence, red, taps, vlm, status):
    device, config = rig
    config["decision"]["profile"] = "laya"
    decision.SystemOneDecisionClient.ask.return_value = dict(
        safety_red={"noul": red},
        goal_done={"noul": 0},
        next_element={"choice": "e0", "confidence": confidence},
    )
    result = cli.execute("run", goal="找到搜索框", max_steps=1, auto_confirm=True)
    assert result["status"] == status
    assert result["route_breakdown"]["decision_fast"] == 1 - vlm
    assert device.backend.act.call_count == taps
    assert client.predict.await_count == vlm


def test_escalation_privacy_and_trajectory(rig):
    device, config = rig
    config["general"]["trajectory"] = True
    config["decision"]["profile"] = "decider"
    config["decision_profiles"]["decider"]["api_key"] = "test"
    device.focus.return_value = "com.tencent.mm"
    client.predict.side_effect = [
        {"kind": "tap", "points": [1, 2]},
        {"kind": "wait"},
        {"kind": "finish", "text": "found"},
    ]
    result = cli.execute("run", goal="查找目标", profile="magpie_gemini")
    assert result["status"] == "completed"
    decision.SystemOneDecisionClient.ask.assert_not_awaited()
    assert [call.args[1] for call in client.predict.await_args_list] == [
        "vlm_fast",
        "vlm_fast",
        "vlm_strong",
    ]
    assert all(call.args[0]["is_local"] for call in client.predict.await_args_list)
    assert not (store.folder(result["session_id"]) / "trajectory.jsonl").exists()


def test_trajectory_and_deterministic_text(rig):
    device, config = rig
    config["general"]["trajectory"] = True
    result = cli.execute("run", goal='tap-text("搜索")')
    device.backend.act.assert_called_once_with("tap", [20, 30], (100, 200))
    assert result["route_breakdown"]["ocr_fast"] == 1
    record = (store.folder(result["session_id"]) / "trajectory.jsonl").read_text()
    assert len(json.loads(record)) == 4 and "搜索" not in record
    client.predict.assert_not_awaited()


def test_interrupt_cancels_prediction(rig):
    device, config = rig
    bus = EventBus()
    events = bus.subscribe()

    async def slow(*args):
        bus.submit(ControlEvent("StepOverride", "点击搜索"))
        await asyncio.sleep(30)

    client.predict.side_effect = slow
    session = Session(store.new_id(), Controls(device, config), config, {"goal": "浏览"}, bus)
    result = asyncio.run(asyncio.wait_for(session.run(), 1))
    assert result["status"] == "completed"
    assert [events.get_nowait().kind for _ in range(events.qsize())][-1] == "SessionFinished"
    device.backend.act.assert_called_once()


def test_fingerprint_avoids_carousel():
    encoder = StateFingerprinter()
    items = [dict(text="商品列表", bounds=[1, 20, 90, 40]), dict(text="搜索", bounds=[1, 50, 90, 70])]
    a = encoder.encode(Image.new("RGB", (100, 200), "black"), items)
    b = encoder.encode(Image.new("RGB", (100, 200), "white"), items)
    assert not a.progressed(b)
    assert not a.drifted(b)
    # Minor banner/placeholder jitter should not be treated as page drift
    c = encoder.encode(
        Image.new("RGB", (100, 200), "white"),
        [*items, dict(text="今日热搜", bounds=[1, 80, 90, 100])],
    )
    assert not a.drifted(c)
    navigated = encoder.encode(
        Image.new("RGB", (100, 200)), [dict(text="购物车", bounds=[1, 20, 90, 40])]
    )
    assert a.progressed(navigated)
    assert a.drifted(navigated)


def test_links_and_goal_red():
    links = DeepLinkRegistry()
    assert links.resolve("打开系统设置蓝牙")["text"] == "android.settings.BLUETOOTH_SETTINGS"
    assert links.resolve("打开京东搜索ABC & 水，查看价格")["text"].endswith("ABC%20%26%20%E6%B0%B4")
    assert classify({"kind": "open-url", "text": "https://example.org/checkout"}, []) == "red"
    assert classify({"kind": "tap", "points": [10, 20]}, [dict(text="蓝牙", bounds=[0, 0, 20, 20]), dict(text="已开启＞", bounds=[30, 0, 80, 20])]) == "green"
    assert classify({"kind": "tap", "points": [10, 20]}, [dict(text="开启蓝牙", bounds=[0, 0, 40, 20])]) == "yellow"
    assert classify({"kind": "type", "text": "天气"}, [dict(text="可按住提问 找人或发消息", bounds=[0, 0, 40, 20])]) == "green"
    assert classify({"kind": "type", "text": "你好"}, [dict(text="发消息", bounds=[0, 0, 40, 20])]) == "yellow"


def test_post_plan_skips_redundant_ocr_when_frame_unchanged_and_rechecks_when_changed(rig):
    device, config = rig
    img1 = Image.new("RGB", (100, 200), "white")
    img2 = Image.new("RGB", (100, 200), "white")
    # Unchanged frame: 1st observe + post-action observe = 2 OCR calls (not 3!)
    device.frame.side_effect = [img1, img2, img2]
    client.predict.side_effect = [{"kind": "tap", "points": [10, 20]}, {"kind": "finish", "text": "ok"}]
    res = cli.execute("run", goal="测试快路径", max_steps=2)
    assert res["status"] == "completed"
    assert ocr.read.call_count == 2

    # Changed frame during VLM planning triggers fresh OCR and red-guard interception
    ocr.read.reset_mock()
    img1 = Image.new("RGB", (720, 1568), "white")
    changed = img1.copy()
    # A small local change can be lost in a whole-screen grayscale average.
    changed.paste("#bbbbbb", (5, 20, 85, 24))
    device.frame.side_effect = [img1, changed]
    ocr.read.side_effect = [
        [dict(text="搜索", bounds=[5, 20, 35, 40])],
        [dict(text="支付确认", bounds=[5, 20, 35, 40])],
    ]
    client.predict.side_effect = [{"kind": "tap", "points": [10, 20]}]
    blocked = cli.execute("run", goal="测试红屏突发", max_steps=2)
    assert blocked["status"] == "paused_takeover"
    assert ocr.read.call_count == 2


def test_read_only_decision_tap_falls_through_to_vision(rig):
    device, config = rig
    config["decision"]["profile"] = "laya"
    decision.SystemOneDecisionClient.ask.return_value = dict(
        safety_red={"noul": 0}, goal_done={"noul": 0},
        next_element={"choice": "e0", "confidence": 1},
    )
    result = cli.execute("run", goal="查看状态，禁止任何操作", max_steps=1)
    assert result["status"] == "completed"
    assert result["route_breakdown"]["vlm_fast"] == 1
    device.backend.act.assert_not_called()


@pytest.mark.parametrize("bad", ["tap", "invalid"])
def test_fast_retry_once_and_reject_second_wrong_action(rig, bad):
    device, config = rig
    config["profiles"]["local"]["strong_model"] = "other"
    tap = {"kind": "tap", "points": [10, 20]}
    client.predict.side_effect = [tap if bad == "tap" else client.InvalidAction(), tap]
    result = cli.execute("run", goal="只读，禁止点击", max_steps=1)
    assert result["status"] == "paused_takeover"
    assert [c.args[1] for c in client.predict.await_args_list] == ["vlm_fast", "vlm_strong"]
    device.backend.act.assert_not_called()


def test_invalid_fast_response_can_finish_with_strong_model(rig):
    device, config = rig
    config["profiles"]["local"]["strong_model"] = "other"
    client.predict.side_effect = [client.InvalidAction(), {"kind": "finish", "text": "开启"}]
    result = cli.execute("run", goal="只读状态", max_steps=1)
    assert result["status"] == "completed" and result["summary"] == "开启"
    assert result["route_breakdown"]["vlm_strong"] == 1
    assert all(call.args[0]["is_local"] for call in client.predict.await_args_list)
    device.backend.act.assert_not_called()


@pytest.mark.parametrize("action", [
    {"kind": "takeover"},
    {"kind": "type", "text": "123456"},
])
def test_read_only_never_retries_sensitive_actions(rig, action):
    device, config = rig
    config["profiles"]["local"]["strong_model"] = "other"
    client.predict.return_value = action
    result = cli.execute("run", goal="只读状态")
    assert result["status"] == "paused_takeover"
    client.predict.assert_awaited_once()
    device.backend.act.assert_not_called()


def test_read_only_conflict_without_other_model_stops(rig):
    device, _ = rig
    client.predict.return_value = {"kind": "tap", "points": [10, 20]}
    result = cli.execute("run", goal="read-only status", auto_confirm=True)
    assert result["status"] == "paused_takeover"
    client.predict.assert_awaited_once()
    device.backend.act.assert_not_called()


def test_voice_hold_question_and_resume_keep_history(rig):
    device, config = rig
    bus = EventBus()
    events = bus.subscribe()
    session = Session(store.new_id(), Controls(device, config), config,
                      {"goal": "浏览", "max_steps": 1}, bus)
    session.history.append({"kind": "back"})
    calls = []

    async def predict(profile, tier, goal, history, *args):
        calls.append((goal, history.copy()))
        if len(calls) == 1:
            bus.submit(ControlEvent("SpeechStarted"))
            await asyncio.sleep(30)
        if len(calls) == 2:
            return {"kind": "tap", "points": [10, 10]}
        return {"kind": "finish", "text": "done"}

    client.predict.side_effect = predict

    async def exercise():
        task = asyncio.create_task(session.run())
        while (await events.get()).kind != "VoiceHeld":
            pass
        bus.submit(ControlEvent("VoiceTranscriptChunk", "问一下现在是什么页面"))
        while (await events.get()).kind != "VoiceAnswer":
            pass
        assert not task.done()
        bus.submit(ControlEvent("VoiceTranscriptChunk", "继续。"))
        return await task

    assert asyncio.run(asyncio.wait_for(exercise(), 2))["status"] == "completed"
    assert calls[0] == calls[2] == ("浏览", [{"kind": "back"}])
    assert calls[1][1] == []
    device.backend.act.assert_not_called()


def test_duplex_cancels_on_screen_change(rig):
    device, config = rig
    cancelled = []

    async def predict(*args):
        if not cancelled:
            device.frame.return_value = Image.new("RGB", (100, 200), "black")
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.append(True)
        return {"kind": "finish", "text": "new"}

    client.predict.side_effect = predict
    result = cli.execute("run", goal="浏览", duplex=True)
    assert result["summary"] == "new" and cancelled == [True]
    assert result["duplex"]["stale"] == 1
    device.backend.act.assert_not_called()


@pytest.mark.parametrize("change", ["none", "shift", "red", "timeout", "override"])
def test_duplex_revalidates_before_reuse(rig, change):
    import threading

    device, config = rig
    controls = Controls(device, config)
    controls.inject = Mock()
    bus = EventBus()
    started = threading.Event()
    session = Session(store.new_id(), controls, config, {"goal": "打开蓝牙", "duplex": True}, bus)

    def wait(*args, on_stable):
        on_stable()
        assert started.wait(2)
        if change == "override":
            bus.submit(ControlEvent("StepOverride", "新任务"))
        if change in {"shift", "red"}:
            device.frame.return_value = Image.new("RGB", (100, 200), "black")
            if change == "red":
                ocr.read.return_value = [dict(text="密码", bounds=[1, 1, 5, 5])]
        return device.frame(), change != "timeout"

    controls.watcher.wait = wait

    async def predict(*args):
        if not started.is_set():
            started.set()
            return {"kind": "finish", "text": "early"}
        return {"kind": "finish", "text": "fresh"}

    client.predict.side_effect = predict
    result = asyncio.run(asyncio.wait_for(session.run(), 3))
    assert result["duplex"]["attempted"] == 1
    assert result["duplex"]["reused"] == int(change == "none")
    if change == "red":
        assert result["status"] == "paused_takeover"
    else:
        assert result["summary"] == ("early" if change == "none" else "fresh")
    controls.inject.assert_called_once()


def test_negative_budget_never_executes(rig):
    device, config = rig
    session = Session(store.new_id(), Controls(device, config), config,
                      {"goal": "浏览", "max_steps": -1, "duplex": True})
    assert asyncio.run(session.run())["status"] == "max_steps"
    device.frame.assert_not_called()


def test_no_second_prefetch_after_miss(rig):
    device, config = rig
    controls = Controls(device, config)
    controls.watcher.wait = Mock(return_value=(device.frame(), True))
    session = Session(store.new_id(), controls, config, {"goal": "浏览", "duplex": True})
    session.metrics["attempted"] = 1
    asyncio.run(session.settle(device.frame(), None, {"kind": "tap"}, True))
    assert "on_stable" not in controls.watcher.wait.call_args.kwargs
    client.predict.assert_not_awaited()


@pytest.mark.parametrize("checked, expected", [("true", "开"), ("false", "关")])
def test_system_one_switch_skips_both_models(rig, checked, expected):
    device, config = rig
    config["decision"]["profile"] = "laya"
    device.focus.return_value = "com.android.settings"
    ocr.read.return_value = [dict(text="蓝牙", bounds=[5, 20, 35, 40], confidence=0.99)]
    device.adb.run.return_value = f"""<hierarchy>
        <node text="蓝牙" package="com.android.settings" bounds="[8,20][60,40]"/>
        <node class="android.widget.Switch" package="com.android.settings"
              checkable="true" enabled="true" checked="{checked}" bounds="[70,15][99,45]"/>
        </hierarchy>""".encode()
    result = cli.execute("run", goal="查看蓝牙当前状态，只读，禁止点击或修改，只回答一个字开或关")
    assert result["summary"] == expected
    assert result["model_calls"] == {"decision": 0, "vision": 0}
    assert result["route_breakdown"]["decision_fast"] == 1
    assert result["extracted_data"]["enabled"] is (checked == "true")
    decision.SystemOneDecisionClient.ask.assert_not_awaited()
    client.predict.assert_not_awaited()
    device.backend.act.assert_not_called()


@pytest.mark.parametrize("goal,confidence,enabled,hit", [
    ("屏幕上有没有「搜索」？", 0.99, True, True),
    ("页面是否显示文字“搜索”", 0.99, True, True),
    ("屏幕上有没有「搜索」？", 0.8, True, False),
    ("屏幕上有没有「搜」？", 0.99, True, False),
    ("屏幕上有没有「搜索」？", 0.99, False, False),
    ("屏幕上有没有「搜索」，然后返回", 0.99, True, False),
])
def test_system_one_exact_evidence(rig, goal, confidence, enabled, hit):
    _, config = rig
    config["decision"]["local_rules"] = enabled
    ocr.read.return_value[0]["confidence"] = confidence
    result = cli.execute("run", goal=goal)
    assert result["model_calls"]["vision"] == int(not hit)
    assert result["route_breakdown"]["decision_fast"] == int(hit)


def test_system_one_ambiguous_switch_does_not_infer_or_tap(rig):
    device, config = rig
    config["decision"]["profile"] = "laya"
    device.focus.return_value = "com.android.settings"
    ocr.read.return_value = [dict(text="蓝牙", bounds=[5, 20, 35, 40], confidence=1)]
    node = ('<node class="android.widget.Switch" text="蓝牙" package="com.android.settings" '
            'checkable="true" checked="true" enabled="true" bounds="[5,20][35,40]"/>')
    device.adb.run.return_value = ("<hierarchy>" + node * 2 + "</hierarchy>").encode()
    decision.SystemOneDecisionClient.ask.return_value = dict(
        safety_red={"noul": 0}, goal_done={"noul": 0},
        next_element={"choice": "e0", "confidence": 1},
    )
    client.predict.return_value = {"kind": "tap", "points": [10, 20]}
    result = cli.execute("run", goal="查看蓝牙状态")
    assert result["model_calls"] == {"decision": 1, "vision": 1}
    assert result["status"] == "paused_takeover"
    device.backend.act.assert_not_called()


@pytest.mark.parametrize("goal,hit", [
    ("查看「自动旋转」开关状态", True),
    ("查看「自动旋转」开关状态，然后返回", False),
    ("查看「自动旋转」开关状态，并关闭它", False),
    ("查看「自动」开关状态", False),
])
def test_named_switch_requires_complete_read_goal(rig, goal, hit):
    device, _ = rig
    device.focus.return_value = "com.android.settings"
    ocr.read.return_value = [dict(text="自动旋转", bounds=[5, 20, 35, 40], confidence=1)]
    device.adb.run.return_value = """<hierarchy>
        <node class="android.widget.Switch" content-desc="自动旋转" package="com.android.settings"
              enabled="true" checked="false" checkable="true" bounds="[5,20][35,40]"/>
        </hierarchy>""".encode()
    result = cli.execute("run", goal=goal)
    assert result["model_calls"]["vision"] == int(not hit)
    if hit:
        assert result["summary"] == "自动旋转已关闭"
    device.backend.act.assert_not_called()
