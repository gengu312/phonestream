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
        for section in ("general", "privacy", "decision", "routing"):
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
    validate_routing(config)
    return config


def validate_routing(config):
    routing = config["routing"]
    for key in ("enabled", "local_only", "discover"):
        if type(routing[key]) is not bool:
            raise ValueError(f"routing.{key} must be true or false")
    if not routing["enabled"]:
        return
    names = routing["profiles"]
    if (
        not isinstance(names, list)
        or not 1 <= len(names) <= 16
        or not all(isinstance(n, str) and n in config["profiles"] for n in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("routing.profiles requires 1–16 distinct existing profiles")
    for key, limit in (
        ("max_attempts", 8),
        ("timeout_ms", 120000),
        ("discovery_timeout_ms", 10000),
        ("cooldown_s", 3600),
        ("escalate_after_stalls", 20),
    ):
        if type(routing[key]) is not int or not 1 <= routing[key] <= limit:
            raise ValueError(f"routing.{key} must be an integer in 1..{limit}")
    for name in names:
        profile = config["profiles"][name]
        for key in ("fast_model", "strong_model"):
            if not isinstance(profile.get(key), str) or not profile[key].strip():
                raise ValueError(f"Missing {key} in profile {name}")
        if profile.get("adapter") not in {"generic_openai", "autoglm", "qwen_vl"}:
            raise ValueError(f"Unsupported adapter in profile {name}")
        if type(profile.get("discover", True)) is not bool:
            raise ValueError(f"Invalid discover flag in profile {name}")
        extra = profile.get("extra_body", {})
        if not isinstance(extra, dict) or {"model", "messages", "stream"} & extra.keys():
            raise ValueError(f"Invalid routing extra_body in profile {name}")
        url = urlsplit(profile["base_url"])
        if url.scheme != "https" and url.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Routing requires HTTPS outside loopback")


def headers(profile):
    return {"Authorization": "Bearer " + profile["api_key"]} if profile.get("api_key") else {}
