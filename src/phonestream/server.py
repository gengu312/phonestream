"""Optional loopback HTTP/SSE event broadcaster and async session manager.

Binds strictly to 127.0.0.1 with a per-process random bearer token so external
HUD overlays, voice frontends, or agents can subscribe to live EventBus updates
and issue StepOverride/resume commands without blocking.
"""

import asyncio
import hmac
import json
import secrets
import sys
from collections import deque
from contextlib import suppress
from urllib.parse import parse_qs, urlsplit

from filelock import FileLock

from .config import load
from .core.actions import Controls
from .core.events import ControlEvent, EventBus
from .core.session import Session
from .core.store import folder, new_id
from .hud import HUD_HTML
from .transport.adb import Adb
from .transport.daemon import root_for
from .transport.device import Device, jpeg, scaled
from .transport.touch import TouchTakeoverWatcher


def serialize_event(event) -> dict:
    payload = {}
    for key, value in event.data.items():
        if key == "frame":
            continue
        payload[key] = value
    return {"kind": event.kind, "data": payload}


class ManagedRun:
    def __init__(self, sid: str, bus: EventBus):
        self.sid = sid
        self.bus = bus
        self.status = "running"
        self.result = None
        self.latest_jpeg: bytes | None = None
        self.events: deque[dict] = deque(maxlen=64)
        self.task: asyncio.Task | None = None


class AsyncSessionManager:
    """Runs non-blocking PhoneStream sessions and fans out serialized EventBus events."""

    def __init__(self):
        self.runs: dict[str, ManagedRun] = {}

    def active_session_id(self) -> str | None:
        for sid, run in self.runs.items():
            if run.status == "running":
                return sid
        return None

    async def start(self, options: dict, device: str | None = None, previous=None, sid=None) -> str:
        if self.active_session_id():
            raise RuntimeError("Another session is already running")
        config = load()
        sid = sid or new_id()
        bus = EventBus()
        run = ManagedRun(sid, bus)
        self.runs[sid] = run
        queue = bus.subscribe()

        async def collect():
            try:
                while True:
                    event = await queue.get()
                    if event.kind == "FrameUpdated" and event.data.get("frame") is not None:
                        with suppress(Exception):
                            run.latest_jpeg = jpeg(scaled(event.data["frame"], 540), 75)
                    run.events.append(serialize_event(event))
                    if event.kind == "SessionFinished":
                        break
            finally:
                bus.unsubscribe(queue)

        async def runner():
            collector = asyncio.create_task(collect())
            watcher = None
            controls = None
            try:
                adb = Adb(device)
                with FileLock(str(root_for(adb.serial) / "control.lock"), timeout=0):
                    controls = Controls(Device(adb, config["general"]["transport"]), config)
                    if options.get("touch_takeover"):
                        watcher = TouchTakeoverWatcher(adb, bus)
                        watcher.start()
                    session = Session(sid, controls, config, dict(options), bus=bus, previous=previous)
                    result = await session.run()
                    run.result = result
                    run.status = result["status"]
            except Exception as exc:
                run.status = "failed"
                run.result = {
                    "session_id": sid,
                    "status": "failed",
                    "summary": str(exc) if isinstance(exc, (RuntimeError, ValueError)) else type(exc).__name__,
                }
                bus.publish("SessionFinished", status="failed", summary=run.result["summary"])
            finally:
                if watcher:
                    watcher.close()
                if controls:
                    controls.ime.close()
                with suppress(asyncio.CancelledError, asyncio.TimeoutError):
                    await asyncio.wait_for(collector, timeout=1.0)

        run.task = asyncio.create_task(runner())
        return sid

    async def resume(self, sid: str, auto_confirm: bool = False) -> str:
        path = folder(sid) / "session.json"
        if not path.is_file():
            raise ValueError("Paused session not found")
        previous = json.loads(path.read_text("utf8"))
        if previous["status"] == "paused_confirm" and not auto_confirm:
            raise ValueError("Use auto_confirm=true to authorize yellow actions")
        if "primitive" in previous:
            raise ValueError("Primitive sessions must be resumed via CLI/MCP resume")
        options = dict(previous["options"])
        options["auto_confirm"] = auto_confirm
        path.unlink(missing_ok=True)
        return await self.start(options, device=previous["device"], previous=previous, sid=sid)

    def override(self, sid: str, goal: str | None = None) -> dict:
        run = self.runs.get(sid)
        if not run or run.status != "running":
            raise ValueError("Session is not running")
        run.bus.submit(ControlEvent("StepOverride" if goal else "UserInterrupt", goal or ""))
        return {"status": "completed", "session_id": sid, "summary": "Override queued" if goal else "Interrupt queued"}

    def voice(self, sid: str, transcript: str) -> dict:
        run = self.runs.get(sid)
        if not run or run.status != "running":
            raise ValueError("Session is not running")
        text = transcript.strip()
        if not text:
            raise ValueError("Empty voice transcript")
        run.bus.submit(ControlEvent("VoiceTranscriptChunk", text))
        return {"status": "completed", "session_id": sid, "summary": "Voice override queued"}

    def status(self, sid: str) -> dict:
        run = self.runs.get(sid)
        if not run:
            raise ValueError("Session not found")
        return {
            "session_id": sid,
            "status": run.status,
            "result": run.result,
            "recent_events": list(run.events)[-20:],
        }


class LoopbackEventServer:
    """Minimal stdlib asyncio HTTP + SSE server bound strictly to 127.0.0.1."""

    def __init__(self, manager: AsyncSessionManager | None = None, token: str | None = None):
        self.manager = manager or AsyncSessionManager()
        self.token = token or secrets.token_urlsafe(24)
        self.server = None
        self.port = 0

    def _authorized(self, headers: dict[str, str], query: dict[str, list[str]]) -> bool:
        auth = headers.get("authorization", "")
        supplied = auth[7:].strip() if auth.startswith("Bearer ") else (query.get("token") or [""])[0]
        return bool(supplied) and hmac.compare_digest(supplied, self.token)

    @staticmethod
    async def _send_bytes(writer, code: int, reason: str, content_type: str, raw: bytes):
        head = (
            f"HTTP/1.1 {code} {reason}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(raw)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(head + raw)
        await writer.drain()

    @staticmethod
    async def _send_json(writer, code: int, reason: str, body: dict):
        raw = json.dumps(body, ensure_ascii=False).encode("utf8")
        await LoopbackEventServer._send_bytes(
            writer, code, reason, "application/json; charset=utf-8", raw
        )

    async def _stream_sse(self, writer, sid: str):
        run = self.manager.runs.get(sid)
        if not run:
            await self._send_json(writer, 404, "Not Found", {"error": "Session not found"})
            return
        writer.write(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/event-stream; charset=utf-8\r\n"
            b"Cache-Control: no-cache\r\n"
            b"Connection: keep-alive\r\n\r\n"
        )
        await writer.drain()
        for past in list(run.events):
            writer.write(f"event: {past['kind']}\ndata: {json.dumps(past, ensure_ascii=False)}\n\n".encode("utf8"))
        await writer.drain()
        if run.status != "running":
            return
        queue = run.bus.subscribe()
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    writer.write(b": keepalive\n\n")
                    await writer.drain()
                    if run.status != "running":
                        break
                    continue
                payload = serialize_event(event)
                writer.write(
                    f"event: {payload['kind']}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf8")
                )
                await writer.drain()
                if event.kind == "SessionFinished":
                    break
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            run.bus.unsubscribe(queue)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=10)
            if not request_line:
                return
            parts = request_line.decode("ascii", errors="ignore").strip().split()
            if len(parts) < 2:
                await self._send_json(writer, 400, "Bad Request", {"error": "Malformed request"})
                return
            method, target = parts[0].upper(), parts[1]
            headers = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=10)
                if not line or line in (b"\r\n", b"\n"):
                    break
                if b":" in line:
                    k, v = line.decode("latin1").split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            length = int(headers.get("content-length") or 0)
            if length > 256 * 1024:
                await self._send_json(writer, 413, "Payload Too Large", {"error": "Body too large"})
                return
            raw_body = await asyncio.wait_for(reader.readexactly(length), timeout=10) if length else b""
            parsed = urlsplit(target)
            query = parse_qs(parsed.query)
            if not self._authorized(headers, query):
                await self._send_json(writer, 401, "Unauthorized", {"error": "Invalid bearer token"})
                return
            path = parsed.path.rstrip("/") or "/"
            body = json.loads(raw_body.decode("utf8")) if raw_body else {}

            if method == "GET" and path == "/health":
                await self._send_json(
                    writer,
                    200,
                    "OK",
                    {"status": "ok", "active_session": self.manager.active_session_id()},
                )
            elif method == "GET" and path in {"/", "/ui"}:
                await self._send_bytes(
                    writer, 200, "OK", "text/html; charset=utf-8", HUD_HTML.encode("utf8")
                )
            elif method == "POST" and path == "/sessions":
                goal = str(body.get("goal") or "").strip()
                if not goal:
                    await self._send_json(writer, 400, "Bad Request", {"error": "goal is required"})
                    return
                options = {
                    "goal": goal,
                    "profile": body.get("profile"),
                    "max_steps": int(body.get("max_steps", 20)),
                    "no_deeplink": bool(body.get("no_deeplink", False)),
                    "allow_cloud_sensitive": bool(body.get("allow_cloud_sensitive", False)),
                    "auto_confirm": bool(body.get("auto_confirm", False)),
                    "guide_only": bool(body.get("guide_only", False)),
                    "touch_takeover": bool(body.get("touch_takeover", False)),
                }
                sid = await self.manager.start(options, device=body.get("device"))
                await self._send_json(writer, 202, "Accepted", {"status": "running", "session_id": sid})
            elif path.startswith("/sessions/"):
                segments = path.split("/")[2:]
                sid = segments[0]
                if len(segments) == 1 and method == "GET":
                    await self._send_json(writer, 200, "OK", self.manager.status(sid))
                elif len(segments) == 2 and segments[1] == "events" and method == "GET":
                    await self._stream_sse(writer, sid)
                elif len(segments) == 2 and segments[1] == "frame.jpg" and method == "GET":
                    run = self.manager.runs.get(sid)
                    if not run or not run.latest_jpeg:
                        await self._send_json(writer, 404, "Not Found", {"error": "Frame not ready"})
                    else:
                        await self._send_bytes(writer, 200, "OK", "image/jpeg", run.latest_jpeg)
                elif len(segments) == 2 and segments[1] == "override" and method == "POST":
                    await self._send_json(writer, 200, "OK", self.manager.override(sid, body.get("goal")))
                elif len(segments) == 2 and segments[1] == "voice" and method == "POST":
                    await self._send_json(
                        writer, 200, "OK", self.manager.voice(sid, str(body.get("transcript") or ""))
                    )
                elif len(segments) == 2 and segments[1] == "resume" and method == "POST":
                    resumed_sid = await self.manager.resume(sid, bool(body.get("auto_confirm", False)))
                    await self._send_json(writer, 202, "Accepted", {"status": "running", "session_id": resumed_sid})
                else:
                    await self._send_json(writer, 404, "Not Found", {"error": "Unknown endpoint"})
            else:
                await self._send_json(writer, 404, "Not Found", {"error": "Unknown endpoint"})
        except (ValueError, RuntimeError) as exc:
            await self._send_json(writer, 400, "Bad Request", {"error": str(exc)})
        except Exception:
            with suppress(OSError):
                await self._send_json(writer, 500, "Internal Server Error", {"error": "Internal error"})
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    async def start(self, port: int = 0):
        self.server = await asyncio.start_server(self._handle, host="127.0.0.1", port=port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None


def serve(port: int = 8765, open_ui: bool = False):
    async def _run():
        srv = LoopbackEventServer()
        bound = await srv.start(port=port)
        base = f"http://127.0.0.1:{bound}"
        ui_url = f"{base}/ui?token={srv.token}"
        print(
            json.dumps(
                {
                    "status": "listening",
                    "url": base,
                    "ui_url": ui_url,
                    "token": srv.token,
                }
            ),
            flush=True,
        )
        if open_ui:
            import webbrowser

            webbrowser.open(ui_url)
        try:
            async with srv.server:
                await srv.server.serve_forever()
        finally:
            await srv.close()

    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        print(json.dumps({"status": "stopped"}), file=sys.stderr, flush=True)
