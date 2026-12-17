import re
import subprocess
import xml.etree.ElementTree as ET


class UiTreeReader:
    def __init__(self, adb):
        self.adb = adb

    def read(self, timeout=6):
        try:
            raw = self.adb.run("exec-out", "uiautomator", "dump", "/dev/tty", timeout=timeout)
            xml = raw[raw.index(b"<hierarchy") : raw.index(b"</hierarchy>") + 12]
            tree = ET.fromstring(xml)
        except (subprocess.TimeoutExpired, RuntimeError, ValueError, ET.ParseError):
            return []
        items = []
        for node in tree.iter("node"):
            text = node.get("text") or node.get("content-desc")
            bounds = list(map(int, re.findall(r"-?\d+", node.get("bounds", ""))))
            if text and len(bounds) == 4 and node.get("password") != "true":
                items.append({"text": text, "bounds": bounds, "id": node.get("resource-id", "")})
        return items
