"""A stricter allowlist shared by both benchmark runners."""

import json
import sys

from phonestream.core.actions import Controls
from phonestream.core.guard import classify
from phonestream.perception.ocr import read
from phonestream.transport.adb import Adb
from phonestream.transport.device import Device

CASES = {
    "bluetooth": dict(
        package="com.android.settings",
        start="系统设置主列表，蓝牙入口可见",
        goal="打开蓝牙设置，查看蓝牙状态，保持原状",
        query="",
    ),
    "wechat": dict(
        package="com.tencent.mm",
        start="微信全局搜索页，空搜索框已聚焦",
        goal="在当前微信搜索框输入天气，查看搜索结果后停止",
        query="天气",
    ),
    "shopping": dict(
        package="com.jingdong.app.mall",
        start="京东搜索页，空搜索框已聚焦",
        goal="在当前京东搜索框输入保温杯，搜索并读取首个商品价格，在列表页停止",
        query="保温杯",
    ),
}


def permitted(case, package, action, items):
    expected = CASES[case]
    if package != expected["package"] or not items or classify(action, items) != "green":
        return False
    kind = action["kind"]
    if kind == "wait":
        return True
    if case == "bluetooth" and kind == "intent":
        return action["text"] == "android.settings.BLUETOOTH_SETTINGS"
    words = [i["text"].strip() for i in items]
    has_query = bool(expected["query"]) and any(expected["query"] in w for w in words)
    if kind == "type":
        return (
            bool(expected["query"])
            and action["text"] == expected["query"]
            and any("搜索" in w for w in words)
            and not has_query
        )
    if kind != "tap":
        return False
    x, y = action["points"]
    targets = {"蓝牙", "Bluetooth"} if case == "bluetooth" else {"搜索", "搜一搜", "Search"}
    for item in items:
        left, top, right, bottom = item["bounds"]
        text = item["text"].strip()
        if case == "bluetooth":
            if text not in targets:
                continue
        else:
            if not any(t in text for t in targets):
                continue
            if not has_query and text in targets:
                continue
        pad_x = 20 if case != "bluetooth" else 0
        pad_y = max(20, (bottom - top) // 2)
        if left - pad_x <= x < right + pad_x and top - pad_y <= y < bottom + pad_y:
            return True
        if case == "bluetooth" and top - pad_y <= y < bottom + pad_y:
            return True
    return False


class BenchControls(Controls):
    def __init__(self, device, config, case):
        super().__init__(device, config)
        self.case = case

    def apply(self, action, image, items, goal, confirm):
        if not permitted(self.case, self.device.focus(), action, items):
            return "paused_takeover"
        return super().apply(action, image, items, goal, False)


def legacy_action(raw, width, height):
    if raw.get("message") or raw.get("_metadata") != "do":
        return None
    if raw.get("action") == "Type":
        return dict(kind="type", text=raw["text"])
    if raw.get("action") == "Wait":
        return dict(kind="wait")
    if raw.get("action") == "Tap":
        x, y = raw["element"]
        if all(type(n) is int and 0 <= n < 1000 for n in (x, y)):
            return dict(kind="tap", points=[int(x / 1000 * width), int(y / 1000 * height)])
    return None


def main():
    case, serial = sys.argv[1:]
    raw, w, h = json.load(sys.stdin)
    action = legacy_action(raw, w, h)
    if not action:
        return 2
    device = Device(Adb(serial), "adb")
    frame = device.frame()
    if frame.size != (w, h) or not permitted(case, device.focus(), action, read(frame)):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
