import hashlib
import re
from urllib.parse import urlsplit

from phonestream.perception import ocr
from phonestream.perception.tree import UiTreeReader
from phonestream.transport.device import FrameDiffWatcher, SessionImeManager

from .guard import classify
from .store import snapshot


def center(bounds):
    a, b, c, d = bounds
    return [(a + c) // 2, (b + d) // 2]


class Controls:
    def __init__(self, device, config):
        self.device = device
        self.adb = device.adb
        self.ime = SessionImeManager(self.adb)
        self.reader = UiTreeReader(self.adb)
        self.watcher = FrameDiffWatcher()
        self.timeout = config["general"]["idle_timeout"]

    def tree(self, image, timeout=6):
        nodes = self.reader.read(timeout)
        if nodes:
            physical = self.device.physical(image.size)
            for node in nodes:
                node["bounds"] = [
                    round(value * image.size[i % 2] / physical[i % 2])
                    for i, value in enumerate(node["bounds"])
                ]
        return nodes

    def target(self, text, image, items):
        for source in (
            items,
            self.tree(image, 0.15) if not any(i["text"] == text for i in items) else [],
        ):
            matches = [i for i in source if i["text"] == text]
            if len(matches) > 1:
                raise ValueError("Ambiguous text target")
            if matches:
                return {"kind": "tap", "points": center(matches[0]["bounds"]), "label": text}
        raise ValueError("Text target not found")

    def inject(self, action, image):
        kind = action["kind"]
        text = action.get("text", "")
        if kind in {"tap", "swipe"}:
            points = action["points"]
            if len(points) != (2 if kind == "tap" else 4) or not all(
                type(n) is int and 0 <= n < image.size[i % 2] for i, n in enumerate(points)
            ):
                raise ValueError("Invalid screen coordinates")
            self.device.backend.act(kind, points, image.size)
        elif kind in {"back", "home"}:
            self.device.backend.act("key", [4 if kind == "back" else 3], image.size)
        elif kind == "type":
            self.ime.type(text)
        elif kind == "open-url":
            if urlsplit(text).scheme not in {
                "https",
                "http",
                "openapp.jdmobile",
                "taobao",
                "pinduoduo",
                "weixin",
                "androidamap",
                "imeituan",
            } or re.search(r"[\x00-\x20]", text):
                raise ValueError("Unsupported URI")
            self.intent("-a", "android.intent.action.VIEW", "-d", text)
        elif kind == "intent" and text in {
            "android.settings.SETTINGS",
            "android.settings.BLUETOOTH_SETTINGS",
        }:
            self.intent("-a", text)
        elif kind == "package" and re.fullmatch(r"[A-Za-z][\w.]+", text):
            self.intent(
                "-a",
                "android.intent.action.MAIN",
                "-c",
                "android.intent.category.LAUNCHER",
                "-p",
                text,
            )
        elif kind != "wait":
            raise ValueError("Unsupported action")

    def intent(self, *args):
        output = self.adb.shell("am", "start", *args)
        if "Error" in output or "Exception" in output:
            raise RuntimeError("Android did not resolve intent")

    def apply(self, action, image, items, goal, confirm):
        risk = classify(action, items, goal)
        if risk == "red":
            return "paused_takeover"
        if risk == "yellow" and not confirm:
            return "paused_confirm"
        self.inject(action, image)
        return "completed"

    def primitive(self, sid, action, confirm=False, expected=None):
        image = self.device.frame()
        kind = action["kind"]
        result = {
            "status": "completed",
            "session_id": sid,
            "size": list(image.size),
            "transport": type(self.device.backend).__name__,
        }
        if kind == "frame":
            result["screenshots"] = [snapshot(sid, image, action.get("output"))]
        elif kind == "tree":
            result["items"] = self.tree(image)
        elif kind == "wait-idle":
            _, result["idle"] = self.watcher.wait(self.device, image, self.timeout, False)
        else:
            items = ocr.read(image)
            if kind == "ocr":
                result["items"] = items
            else:
                if kind == "tap-text" and classify(action, items) != "red":
                    action = self.target(action["text"], image, items)
                digest = hashlib.sha256(image.tobytes()).hexdigest()
                if expected and digest != expected:
                    confirm = False
                result["status"] = self.apply(action, image, items, "", confirm)
                if result["status"] != "completed":
                    result["digest"] = digest
                    result["screenshots"] = [snapshot(sid, image)]
                    result["takeover_reason"] = (
                        "Manual action required"
                        if result["status"] == "paused_takeover"
                        else "Confirmation required"
                    )
        return result
