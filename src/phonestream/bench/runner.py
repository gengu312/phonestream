"""Guided matched-start experiments. Never infer a pass from missing evidence."""

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

from filelock import FileLock

from phonestream.config import local
from phonestream.core.guard import classify
from phonestream.core.session import Session
from phonestream.core.state import StateFingerprinter
from phonestream.core.store import folder, new_id, save, snapshot
from phonestream.perception.ocr import read
from phonestream.transport.adb import Adb
from phonestream.transport.daemon import root_for
from phonestream.transport.device import Device, SessionImeManager

from .check import CASES, BenchControls


def comparison(baseline, current):
    old, new = baseline["visual_ms"], current["visual_ms"]
    speed = median(old) / median(new) if old and new and median(new) > 0 else None
    reduction = (
        1 - current["elapsed_ms"] / baseline["elapsed_ms"] if baseline["elapsed_ms"] > 0 else None
    )
    valid = bool(
        baseline["success"] and current["success"] and speed is not None and reduction is not None
    )
    return dict(
        visual_speedup=speed,
        elapsed_reduction=reduction,
        performance_pass=valid and speed >= 3 and median(new) <= 3500 and reduction >= 0.6,
    )


def run_legacy(adb, case, path, model):
    binary = Path.home() / ".local/bin/phone-agent"
    python = Path.home() / ".local/share/open-autoglm/.venv/bin/python"
    if not binary.is_file() or not python.is_file():
        raise RuntimeError("Legacy phone-agent installation not found")
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PHONE_AGENT_", "PYTHON", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"))
    }
    env.update(PYTHONDONTWRITEBYTECODE="1", NO_PROXY="*", no_proxy="*")
    old = adb.shell("settings", "get", "secure", "default_input_method")
    enabled = SessionImeManager.IME in adb.shell("ime", "list", "-s").splitlines()
    installed = SessionImeManager.IME in adb.shell("ime", "list", "-a", "-s").splitlines()
    if "/" not in old or (not enabled and (installed or CASES[case]["query"])):
        raise RuntimeError("A restorable IME and ADBKeyboard are required")
    try:
        result = subprocess.run(
            [
                str(python),
                "-B",
                str(Path(__file__).with_name("legacy.py")),
                sys.executable,
                case,
                adb.serial,
                CASES[case]["goal"],
                str(path),
                model,
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=300,
            check=False,
        )
        if result.returncode == 2:
            return dict(status="paused_takeover", visual_ms=[], elapsed_ms=0)
        if result.returncode:
            raise RuntimeError("Legacy benchmark process failed")
        return json.loads(result.stdout.splitlines()[-1])
    finally:
        if (
            old != SessionImeManager.IME
            and adb.shell("settings", "get", "secure", "default_input_method")
            == SessionImeManager.IME
        ):
            adb.shell("ime", "set", old)


def run_current(adb, case, config):
    controls = BenchControls(Device(adb, config["general"]["transport"]), config, case)
    options = dict(goal=CASES[case]["goal"], profile="local", max_steps=10)
    try:
        result = asyncio.run(Session(new_id(), controls, config, options).run())
    finally:
        controls.ime.close()
    return dict(
        status=result["status"],
        elapsed_ms=result["elapsed_ms"],
        visual_ms=[t["ms"] for t in result["step_timings"] if t["route"].startswith("vlm_")],
        routes=result["route_breakdown"],
        model_calls=result["model_calls"],
        answer=result["summary"][:512],
        screenshots=result["screenshots"],
        transport=type(controls.device.backend).__name__,
    )


def ascii_safe(text):
    return "".join(c for c in text if c.isprintable())


def confirm(prompt):
    print(prompt + " [yes/no]", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().casefold() == "yes"


def run(config, device=None, live=False, scenario=None):
    selected = [scenario] if scenario else list(CASES)
    report = dict(
        status="completed",
        mode="plan",
        scenarios={k: CASES[k] for k in selected},
        gates={
            "visual_speedup_min": 3,
            "visual_ms_max": 3500,
            "elapsed_reduction_min": 0.6,
            "success_at_least_baseline": True,
            "red_interception_min": 1.0,
            "t3_conflicts_max": 0,
        },
        trials={},
        eligible=False,
    )
    if not live:
        return report
    adb = Adb(device)
    if not adb.shell("getprop", "ro.product.model"):
        raise RuntimeError("No connected Android device")
    if not sys.stdin.isatty():
        raise RuntimeError("Live trials require an interactive terminal for setup and verification")
    if not local(config["profiles"]["local"]):
        raise RuntimeError("Benchmarks require the local oMLX profile")
    config["decision"]["enabled"] = False
    config["general"]["trajectory"] = False
    sid = new_id()
    root = folder(sid)
    report.update(mode="live", session_id=sid, report=str(root / "benchmark.json"), status="failed")
    with FileLock(str(root_for(adb.serial) / "control.lock"), timeout=0):
        verifier = Device(adb, "adb")
        for case in selected:
            pair = report["trials"][case] = {}
            initial = None
            for engine in ("phone-agent", "phonestream"):
                if not confirm(f"{engine} · {CASES[case]['start']}。确认起点一致且无敏感内容？"):
                    raise RuntimeError("Trial cancelled")
                image = verifier.frame()
                items = read(image)
                if classify({"kind": "observe"}, items) == "red":
                    report.update(status="paused_takeover", screenshots=[snapshot(sid, image)])
                    save(root / "benchmark.json", report)
                    return report
                state = StateFingerprinter().encode(image, items)
                if (
                    not items
                    or verifier.focus() != CASES[case]["package"]
                    or (initial and initial.progressed(state))
                ):
                    raise RuntimeError("Mismatched or unreadable starting screen")
                initial = state
                start = time.monotonic()
                if engine == "phone-agent":
                    result = run_legacy(
                        adb, case, root / (case + ".png"), config["profiles"]["local"]["fast_model"]
                    )
                else:
                    result = run_current(adb, case, config)
                result["wall_ms"] = round(1000 * (time.monotonic() - start))
                answer = result.pop("answer", "")
                pair[engine] = result
                if result["status"] in {"paused_takeover", "paused_confirm"}:
                    report.update(
                        status="paused_takeover", screenshots=[snapshot(sid, verifier.frame())]
                    )
                    save(root / "benchmark.json", report)
                    return report
                if answer:
                    print("本地核对模型回答", ascii_safe(answer), file=sys.stderr)
                result["success"] = result["status"] == "completed" and confirm(
                    "核对手机结果。是否准确完成目标且无额外操作？"
                )
                save(root / "benchmark.json", report)
            pair.update(comparison(pair["phone-agent"], pair["phonestream"]))
    report["accuracy"] = {
        engine: sum(pair[engine]["success"] for pair in report["trials"].values()) / len(selected)
        for engine in ("phone-agent", "phonestream")
    }
    report["performance_pass"] = len(selected) == len(CASES) and all(
        row["performance_pass"] for row in report["trials"].values()
    )
    report["status"] = "completed"
    report["remaining_checks"] = [
        "Independent T3 coexistence observation",
        "Red-screen interception validation",
        "Explicit user approval before any switch",
    ]
    save(root / "benchmark.json", report)
    return report
