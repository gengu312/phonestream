import json
import os
import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

CONFIG = Path.home() / ".config/phonestream"
STATE = Path.home() / ".local/state/phonestream"


def private(path):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def local(profile):
    url = urlsplit(profile["base_url"])
    return (
        profile.get("is_local") is True
        and url.hostname in {"127.0.0.1", "localhost", "::1"}
        and url.port != 3425
    )


def load(path=None):
    config = tomllib.loads(Path(__file__).with_suffix(".toml").read_text("utf8"))
    path = path or CONFIG / "config.toml"
    if path.is_file():
        overrides = tomllib.loads(path.read_text("utf8"))
        for section in ("general", "privacy", "decision"):
            config[section].update(overrides.get(section, {}))
        for group in ("profiles", "decision_profiles"):
            for name, values in overrides.get(group, {}).items():
                config[group].setdefault(name, {}).update(values)
    try:
        settings = json.loads((Path.home() / ".omlx/settings.json").read_text("utf8"))
        port = int(settings.get("server", {}).get("port", 8000))
        key = settings.get("auth", {}).get("api_key") or ""
    except (OSError, ValueError, AttributeError, TypeError):
        port, key = 8000, ""
    omlx = f"http://127.0.0.1:{port}/v1"
    for profile in [*config["profiles"].values(), *config["decision_profiles"].values()]:
        if profile["base_url"] == "auto":
            profile["base_url"] = omlx
        url = urlsplit(profile["base_url"])
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError("Invalid profile URL")
        token = profile.get("api_key", "")
        if token == "auto":
            token = key if profile["base_url"] == omlx and local(profile) else ""
        elif match := re.fullmatch(r"\$\{(\w+)\}", token):
            token = os.getenv(match[1], "")
        profile["api_key"] = token
    if config["privacy"]["sensitive_app_policy"] not in {"off", "warn", "enforce_local"}:
        raise ValueError("Invalid sensitive_app_policy")
    if config["general"]["transport"] not in {"auto", "adb", "scrcpy"}:
        raise ValueError("Invalid transport")
    return config


def headers(profile):
    return {"Authorization": "Bearer " + profile["api_key"]} if profile.get("api_key") else {}
