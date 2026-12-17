import platform
import shutil
import subprocess

import httpx

from .config import headers
from .transport import server
from .transport.adb import Adb, devices


def probe(profile):
    try:
        with httpx.Client(timeout=3, trust_env=False) as client:
            response = client.get(
                profile["base_url"].rstrip("/") + "/models", headers=headers(profile)
            )
            if response.status_code != 200:
                return f"HTTP {response.status_code}"
            ids = {m["id"] for m in response.json()["data"]}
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
    models = {k: probe(v) for k, v in config["profiles"].items()}
    checks["model"] = models[config["general"]["default_profile"]] == "ok"
    hints = {
        "adb": "Install Android platform-tools",
        "device": "Authorize a device and select it with --device",
        "adb_keyboard": "Check enabled ADBKeyboard on device",
        "scrcpy": "Run pstream doctor --fetch-server or use adb",
        "ocr": "Reinstall platform OCR dependencies",
        "model": "Check default profile /models and credentials",
    }
    return {
        "status": "completed" if all(checks.values()) else "degraded",
        "checks": checks,
        "profiles": models,
        "hints": [hints[k] for k, v in checks.items() if not v],
    }
