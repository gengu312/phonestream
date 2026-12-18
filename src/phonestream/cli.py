import argparse
import asyncio
import json
import sys

from filelock import FileLock

from .config import STATE, load
from .core.actions import Controls
from .core.store import folder, new_id, save
from .doctor import doctor
from .transport.adb import Adb
from .transport.daemon import root_for
from .transport.device import Device


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if "--json" in sys.argv:
            raise ValueError("Invalid arguments. See --help")
        super().error(message)


def parser():
    root = Parser()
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
    run = add("run")
    run.add_argument("goal")
    run.add_argument("--profile")
    run.add_argument("--max-steps", type=int, default=20)
    run.add_argument("--allow-cloud-sensitive", action="store_true")
    run.add_argument("--no-deeplink", action="store_true")
    run.add_argument("--duplex", action="store_true", help="Watch for stale plans and prefetch one step during settling")
    run.add_argument("--guide-only", action="store_true", help="Plan and emit coordinates without injecting actions")
    run.add_argument("--touch-takeover", action="store_true", help="Pause for takeover on physical touchscreen press")
    add("resume").add_argument("session_id")
    stop = add("interrupt")
    stop.add_argument("session_id")
    stop.add_argument("--goal")
    bench = add("bench")
    bench.add_argument("--live", action="store_true")
    bench.add_argument("--scenario", choices=["bluetooth", "wechat", "shopping"])
    add("sessions")
    srv = sub.add_parser("serve", help="Start optional loopback HTTP/SSE event server")
    srv.add_argument("--port", type=int, default=8765)
    srv.add_argument("--device", "-d", help="Default Android device serial for live preview")
    srv.add_argument("--open", action="store_true", help="Open the local HUD overlay page in browser")
    voice = sub.add_parser(
        "voice", help="Optional companion voice override client for `pstream serve`"
    )
    voice.add_argument("--url", default="http://127.0.0.1:8765", help="Loopback server base URL")
    voice.add_argument("--token", help="Bearer token printed by `pstream serve`")
    voice.add_argument("--session", dest="session_id", help="Target session ID (default: active)")
    voice.add_argument(
        "--backend",
        choices=["auto", "faster-whisper", "openai", "command"],
        default="auto",
        help="ASR backend",
    )
    voice.add_argument("--model", default="small", help="ASR model name")
    voice.add_argument("--realtime-port", type=int, help="Read-only voice Q&A on local Realtime WebSocket port (requires --model)")
    voice.add_argument("--language", default="zh", help="ASR language hint")
    voice.add_argument("--asr-url", help="OpenAI-compatible /v1 or /audio/transcriptions URL")
    voice.add_argument("--asr-key", default="", help="Optional API key for --asr-url")
    voice.add_argument("--asr-cmd", help="Local CLI command receiving WAV path (or {wav})")
    voice.add_argument("--wav", dest="wav_path", help="Transcribe a single WAV file and push")
    voice.add_argument("--stdin", dest="use_stdin", action="store_true", help="Push transcripts from stdin")
    voice.add_argument("--vad-threshold", type=float, help="Fixed RMS threshold (default: adaptive)")
    voice.add_argument("--no-stop-words", action="store_true", help="Disable voice stop-keyword interrupt")
    sub.add_parser("mcp", help="Start the stdio MCP server")
    return root


def execute(command, device=None, auto_confirm=False, **options):
    config = load()
    if command == "bench":
        from .bench.runner import run

        return run(config, device, **options)
    if command == "doctor":
        return doctor(config, device, options.get("fetch_server"))
    from .core.session import Session, interrupt

    if command == "sessions":
        active = []
        for root in STATE.glob("ps_*"):
            if (root / "running").is_file():
                active.append({"session_id": root.name, "status": "running"})
            elif (root / "session.json").is_file():
                active.append({"session_id": root.name, "status": "paused"})
        return dict(status="completed", sessions=active)
    if command == "interrupt":
        return interrupt(options["session_id"], options.get("goal"))
    previous = None
    sid = new_id()
    if command == "resume":
        sid = options["session_id"]
        path = folder(sid) / "session.json"
        previous = json.loads(path.read_text("utf8"))
        if device and device != previous["device"]:
            raise ValueError("Cannot resume on another device")
        device = previous["device"]
        if previous["status"] == "paused_confirm" and not auto_confirm:
            return dict(
                session_id=sid,
                status="paused_confirm",
                summary="Use --auto-confirm to authorize yellow actions",
            )
    adb = Adb(device)
    with FileLock(str(root_for(adb.serial) / "control.lock"), timeout=0):
        if previous:
            if json.loads(path.read_text("utf8")) != previous:
                raise RuntimeError("Session changed")
            if "primitive" in previous and previous["status"] == "paused_takeover":
                path.unlink()
                return dict(
                    session_id=sid,
                    status="completed",
                    summary="Manual takeover acknowledged. No action replayed.",
                )
        controls = Controls(Device(adb, config["general"]["transport"]), config)
        try:
            if command == "run" or (previous and "primitive" not in previous):
                if previous:
                    options = previous["options"]
                if not options["goal"].strip() or options.get("max_steps", 20) < 1:
                    raise ValueError("Goal and positive step budget required")
                options["auto_confirm"] = auto_confirm
                session = Session(sid, controls, config, options, previous=previous)
                watcher = None
                if options.get("touch_takeover"):
                    from .transport.touch import TouchTakeoverWatcher

                    watcher = TouchTakeoverWatcher(adb, session.bus)
                    watcher.start()
                if previous:
                    path.unlink()
                if sys.stderr.isatty():
                    print(f"Session {sid}", file=sys.stderr, flush=True)
                try:
                    return asyncio.run(session.run())
                finally:
                    if watcher:
                        watcher.close()
            action = previous["primitive"] if previous else {"kind": command, **options}
            if previous:
                path.unlink()
            result = controls.primitive(
                sid, action, auto_confirm, previous.get("digest") if previous else None
            )
            if result["status"].startswith("paused"):
                save(
                    folder(sid) / "session.json",
                    dict(
                        device=adb.serial,
                        status=result["status"],
                        primitive=action if result["status"] == "paused_confirm" else None,
                        digest=result.pop("digest", None),
                    ),
                )
            return result
        finally:
            controls.ime.close()


def invoke(**args):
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
    return result


def main():
    try:
        args = vars(parser().parse_args())
    except ValueError as exc:
        print(json.dumps(dict(status="failed", summary=str(exc))))
        return 1
    if args["command"] == "serve":
        from .server import serve

        serve(port=args["port"], open_ui=args["open"], device=args.get("device"))
        return 0
    if args["command"] == "voice":
        from .voice import run_cli

        return run_cli(
            url=args["url"],
            token=args["token"],
            session_id=args["session_id"],
            backend=args["backend"],
            model=args["model"],
            language=args["language"],
            asr_url=args["asr_url"],
            asr_key=args["asr_key"],
            asr_cmd=args["asr_cmd"],
            wav_path=args["wav_path"],
            use_stdin=args["use_stdin"],
            vad_threshold=args["vad_threshold"],
            stop_words=not args["no_stop_words"],
            realtime_port=args["realtime_port"],
        )
    if args["command"] == "mcp":
        from .mcp_server import mcp

        mcp.run(transport="stdio")
        return 0
    compact = args.pop("json")
    result = invoke(**args)
    print(json.dumps(result, ensure_ascii=False, indent=None if compact else 2))
    return {"completed": 0, "paused_takeover": 2, "paused_confirm": 3}.get(result["status"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
