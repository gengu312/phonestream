import platform
import shutil
import subprocess

import httpx

from .config import headers, local
from .transport import server
from .transport.adb import Adb, devices


def probe(profile, *, dynamic=False):
    try:
        with httpx.Client(timeout=3, trust_env=False) as client:
            response = client.get(
                profile["base_url"].rstrip("/") + "/models", headers=headers(profile)
            )
            if dynamic and response.status_code in (404, 405, 501):
                return "not probed"
            if response.status_code != 200:
                return f"HTTP {response.status_code}"
            ids = {m["id"] for m in response.json()["data"]}
            if dynamic and {profile["fast_model"], profile["strong_model"]} & ids:
                return "ok"
            return (
                "ok" if {profile["fast_model"], profile["strong_model"]} <= ids else "model missing"
            )
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        return "unavailable"


def doctor(config, device=None, fetch=False):
    if fetch:
        server.install()
    checks = dict(
        adb=bool(shutil.which("adb")), device=False, adb_keyboard=False, scrcpy=server.cached()
    )
    try:
        adb = Adb(device)
        checks["device"] = adb.serial in devices()
        checks["adb_keyboard"] = "com.android.adbkeyboard/.AdbIME" in adb.shell("ime", "list", "-s")
    except (RuntimeError, OSError, subprocess.SubprocessError):
        pass
    try:
        if platform.system() == "Darwin":
            from Vision import VNRecognizeTextRequest

            checks["ocr"] = bool(VNRecognizeTextRequest)
        else:
            from rapidocr_onnxruntime import RapidOCR

            checks["ocr"] = bool(RapidOCR)
    except ImportError:
        checks["ocr"] = False
    routing = config.get("routing", {})
    if routing.get("enabled"):
        models = {}
        for name in routing["profiles"]:
            profile = config["profiles"][name]
            if routing["local_only"] and not local(profile):
                continue
            models[name] = (
                probe(profile, dynamic=True)
                if profile.get("discover", routing["discover"])
                else "not probed"
            )
        checks["model"] = "ok" in models.values()
    else:
        models = {k: probe(v) for k, v in config["profiles"].items()}
        checks["model"] = models[config["general"]["default_profile"]] == "ok"
    hints = {
        "adb": "Install Android platform-tools",
        "device": "Authorize a device and select it with --device",
        "adb_keyboard": "Check enabled ADBKeyboard on device",
        "scrcpy": "Run pstream doctor --fetch-server or use adb",
        "ocr": "Reinstall platform OCR dependencies",
        "model": "Check profile discovery, /models and credentials",
    }
    return {
        "status": "completed" if all(checks.values()) else "degraded",
        "checks": checks,
        "profiles": models,
        "hints": [hints[k] for k, v in checks.items() if not v],
    }
