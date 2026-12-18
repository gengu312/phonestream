import json
from unittest.mock import Mock

import pytest
from PIL import Image

from phonestream.bench import runner
from phonestream.bench.check import CASES, legacy_action, permitted
from phonestream.config import load
from phonestream.core import store


def test_plan_is_inert(monkeypatch):
    monkeypatch.setattr(runner, "Adb", Mock(side_effect=AssertionError))
    plan = runner.run({})
    assert set(plan["scenarios"]) == {"bluetooth", "wechat", "shopping"}
    assert not plan["eligible"] and plan["trials"] == {}


@pytest.mark.parametrize(
    "label", ["下单", "支付", "转账", "发送", "立即购买", "确认订单", "付款", "授权", "加入购物车"]
)
def test_bench_rejects_unrelated_targets(label):
    action = legacy_action({"_metadata": "do", "action": "Tap", "element": [500, 500]}, 100, 200)
    for case, spec in CASES.items():
        assert not permitted(
            case, spec["package"], action, [dict(text=label, bounds=[1, 1, 99, 199])]
        )


def test_bench_allowlist():
    package = CASES["wechat"]["package"]
    items = [dict(text="搜索", bounds=[1, 1, 50, 20])]
    assert permitted("wechat", package, dict(kind="type", text="天气"), items)
    assert not permitted("wechat", package, dict(kind="type", text="其他"), items)
    assert not permitted("wechat", "com.example", dict(kind="type", text="天气"), items)
    assert not permitted("wechat", package, dict(kind="tap", points=[15, 10]), items)
    assert permitted(
        "wechat",
        package,
        dict(kind="tap", points=[55, 10]),
        [dict(text="Q 搜索本地或网络结果", bounds=[40, 0, 140, 20])],
    )
    assert permitted(
        "wechat",
        package,
        dict(kind="tap", points=[15, 10]),
        [dict(text="Q天气", bounds=[40, 0, 140, 20]), dict(text="搜索", bounds=[1, 1, 50, 20])],
    )
    assert legacy_action(dict(_metadata="do", action="Launch", app="微信"), 100, 200) is None
    bt_items = [
        dict(text="WLAN", bounds=[212, 1144, 376, 1204]),
        dict(text="蓝牙", bounds=[212, 1308, 320, 1368]),
        dict(text="移动网络", bounds=[212, 1476, 424, 1536]),
    ]
    assert permitted("bluetooth", CASES["bluetooth"]["package"], dict(kind="tap", points=[598, 1337]), bt_items)
    assert not permitted("bluetooth", CASES["bluetooth"]["package"], dict(kind="tap", points=[598, 1170]), bt_items)


def test_missing_or_inaccurate_runs_cannot_pass():
    baseline = dict(visual_ms=[11000, 13000], elapsed_ms=24000, success=True)
    current = dict(visual_ms=[2500], elapsed_ms=9200, success=True)
    assert runner.comparison(baseline, current)["performance_pass"]
    assert not runner.comparison(baseline, dict(current, success=False))["performance_pass"]
    assert not runner.comparison(baseline, dict(current, visual_ms=[]))["performance_pass"]
    assert not runner.comparison(baseline, dict(current, elapsed_ms=10000))["performance_pass"]


def test_paired_runner(monkeypatch, tmp_path):
    config = load(tmp_path / "missing")
    monkeypatch.setattr(store, "STATE", tmp_path)
    monkeypatch.setattr(runner, "root_for", lambda _: tmp_path)
    monkeypatch.setattr(runner.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(runner, "confirm", lambda prompt: True)
    adb = Mock(serial="test")
    monkeypatch.setattr(runner, "Adb", lambda _: adb)
    device = Mock()
    device.frame.return_value = Image.new("RGB", (100, 200), "white")
    device.focus.side_effect = [case["package"] for case in CASES.values() for _ in range(2)]
    monkeypatch.setattr(runner, "Device", lambda *args: device)
    monkeypatch.setattr(runner, "read", lambda img: [dict(text="搜索", bounds=[0, 25, 20, 40])])
    monkeypatch.setattr(
        runner,
        "run_legacy",
        lambda *args: dict(status="completed", elapsed_ms=24000, visual_ms=[12000, 12000]),
    )
    monkeypatch.setattr(
        runner,
        "run_current",
        lambda *args: dict(status="completed", elapsed_ms=6000, visual_ms=[2000, 2000]),
    )
    report = runner.run(config, live=True)
    assert report["accuracy"] == {"phone-agent": 1.0, "phonestream": 1.0}
    assert report["performance_pass"] and not report["eligible"]
    assert json.loads((tmp_path / report["session_id"] / "benchmark.json").read_text()) == report
