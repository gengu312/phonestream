import argparse
import json

from filelock import FileLock

from .config import load
from .core.actions import Controls
from .core.store import folder, new_id, save
from .doctor import doctor
from .transport.adb import Adb
from .transport.daemon import root_for
from .transport.device import Device


def parser():
    root = argparse.ArgumentParser()
    sub = root.add_subparsers(dest="command", required=True)

    def add(name):
        p = sub.add_parser(name)
        p.add_argument("--json", action="store_true")
        p.add_argument("--device", "-d")
        p.add_argument("--auto-confirm", action="store_true", help="Approve yellow actions only")
        return p

    add("doctor").add_argument("--fetch-server", action="store_true")
    for name in ("tree", "ocr", "wait-idle"):
        add(name)
    add("frame").add_argument("-o", "--output")
    for name in ("open-url", "tap-text", "type"):
        add(name).add_argument("text")
    for name, count in (("tap", 2), ("swipe", 4)):
        add(name).add_argument("points", nargs=count, type=int)
    return root


def execute(command, device=None, auto_confirm=False, **options):
    config = load()
    if command == "doctor":
        return doctor(config, device, options.get("fetch_server"))
    adb = Adb(device)
    sid = new_id()
    with FileLock(str(root_for(adb.serial) / "control.lock"), timeout=0):
        controls = Controls(Device(adb, config["general"]["transport"]), config)
        try:
            action = {"kind": command, **options}
            result = controls.primitive(sid, action, auto_confirm)
            if result["status"].startswith("paused"):
                save(
                    folder(sid) / "session.json",
                    {
                        "device": adb.serial,
                        "status": result["status"],
                        "primitive": action if result["status"] == "paused_confirm" else None,
                    },
                )
            return result
        finally:
            controls.ime.close()


def main():
    args = vars(parser().parse_args())
    compact = args.pop("json")
    try:
        result = execute(**args)
    except KeyboardInterrupt:
        result = {"status": "failed", "summary": "Interrupted"}
    except Exception as exc:
        result = {
            "status": "failed",
            "summary": str(exc)
            if isinstance(exc, (RuntimeError, ValueError))
            else type(exc).__name__,
        }
    print(json.dumps(result, ensure_ascii=False, indent=None if compact else 2))
    return {"completed": 0, "paused_takeover": 2, "paused_confirm": 3}.get(result["status"], 1)
