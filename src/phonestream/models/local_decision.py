"""Conservative, read-only System One answers from local evidence."""

import re

# Full matches prevent a read from completing an unfinished multi-action task.
_PRESENT = re.compile(
    r'(?:请)?(?:当前)?(?:屏幕|页面|界面)(?:上|中)?(?:是否有|有没有|能否看到|是否显示)(?:文字)?[「“"]([^」”"\n]{1,64})[」”"]'
)
_SWITCH = re.compile(
    r"(?:请)?(?:(?:打开|进入)(蓝牙|WLAN|Wi-Fi|WiFi|飞行模式)(?:设置)?[,，]?)?"
    r"(?:查看|看看|读取|检查|查询)?(?:(蓝牙|WLAN|Wi-Fi|WiFi|飞行模式)|"
    r'[「“"]([^」”"\n]{1,32})[」”"])(?:开关)?'
    r"(?:当前|现在|目前)?(?:的)?(?:状态|是否已?(?:开启|打开|关闭)|开着吗|开了吗)"
    r"(?:[,，。](?:只读|保持原状|(?:设置页已打开时)?只看开关(?:并直接回答)?|禁止任何操作|"
    r"(?:不要|禁止)(?:点击|操作|修改)(?:或修改)?|直接回答(?:当前状态)?|只回答(?:一个字)?开或关))*",
    re.I,
)
_WIFI = {"wlan", "wi-fi", "wifi"}


def canonical(label):
    label = label.strip().casefold()
    return "WLAN" if label in _WIFI else label


def is_query(goal):
    text = goal.strip().rstrip("。？?!！")
    return bool(_PRESENT.fullmatch(text) or _SWITCH.fullmatch(text))


def resolve(goal, package, items, reader):
    text = goal.strip().rstrip("。？?!！")
    visible = {i["text"].strip() for i in items if i.get("confidence", 0) >= 0.9}
    match = _PRESENT.fullmatch(text)
    if match and match[1] in visible:
        return {
            "kind": "finish",
            "text": f"有，当前可见「{match[1]}」。",
            "data": {"source": "ocr_exact", "visible": True, "label": match[1]},
        }
    if package != "com.android.settings":
        return None
    match = _SWITCH.fullmatch(text)
    if not match:
        return None
    label = canonical(match[2] or match[3])
    if match[1] and canonical(match[1]) != label:
        return None
    labels = {word for word in visible if canonical(word) == label}
    if not labels:
        return None
    enabled = reader.switch_state(package, labels)
    if type(enabled) is not bool:
        return None
    state = "开" if enabled else "关"
    summary = state if text.endswith("开或关") else label + ("已开启" if enabled else "已关闭")
    return {
        "kind": "finish",
        "text": summary,
        "data": {"source": "ui_switch", "label": label, "enabled": enabled},
    }
