import re
import tomllib
from pathlib import Path
from urllib.parse import quote

from phonestream.config import CONFIG


class DeepLinkRegistry:
    def __init__(self, path=None):
        entries = tomllib.loads(Path(__file__).with_name("deeplinks.toml").read_text("utf8"))
        custom = path or CONFIG / "deeplinks.toml"
        if custom.is_file():
            entries.update(tomllib.loads(custom.read_text("utf8")))
        self.apps = {
            alias.casefold(): spec
            for name, spec in entries.items()
            for alias in (name, *spec.get("aliases", []))
        }

    def resolve(self, goal):
        text = re.sub(r"^(?:请)?(?:打开|进入|启动|open\s+)?", "", goal.strip().casefold()).strip()
        for alias in sorted(self.apps, key=len, reverse=True):
            if not text.startswith(alias):
                continue
            entry = self.apps[alias]
            tail = text[len(alias) :].strip(" ，,。")
            if tail and not re.match(r"^(搜索|搜一下|搜|查找|查看|看|search )", tail):
                continue
            if "intent" in entry:
                return {"kind": "intent", "text": entry["intent"]}
            query = re.match(r"^(?:搜索|搜一下|搜|查找|search )\s*([^，。；,]+)", tail)
            if query and "search" in entry:
                value = goal.strip()[query.start(1) + goal.strip().casefold().find(tail) :][
                    : len(query[1])
                ].strip()
                return {
                    "kind": "open-url",
                    "text": entry["search"].format(query=quote(value, safe="")),
                }
            return {"kind": "package", "text": entry["package"]}
        return None
