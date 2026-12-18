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
import time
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
from .transport import daemon
from .transport.adb import Adb
from .transport.daemon import root_for
from .transport.device import AdbFastTransport, Device, jpeg, scaled
from .transport.touch import TouchTakeoverWatcher

MJPEG_BOUNDARY = "phonestreamframe"


def frame_to_jpeg(device, edge: int = 540, quality: int = 75) -> bytes:
    backend = getattr(device, "backend", None)
    if isinstance(backend, daemon.Client):
        try:
            raw = backend.request("frame")
            if raw[:2] == b"\xff\xd8":
                return raw
        except (OSError, EOFError, ValueError):
            pass
    return jpeg(scaled(device.frame(), edge), quality)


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
        self.device = None
        self.latest_jpeg: bytes | None = None
        self.events: deque[dict] = deque(maxlen=64)
        self.task: asyncio.Task | None = None


class AsyncSessionManager:
    """Runs non-blocking PhoneStream sessions and fans out serialized EventBus events."""

    def __init__(self):
        self.runs: dict[str, ManagedRun] = {}
        self._preview_devices: dict[str, tuple[Device, float]] = {}
        self._frame_cache: dict[str, tuple[float, bytes]] = {}
        self._frame_locks: dict[str, asyncio.Lock] = {}

    def active_session_id(self) -> str | None:
        for sid, run in self.runs.items():
            if run.status == "running":
                return sid
        return None

    def preview_device(self, device: str | None = None):
        active = self.active_session_id()
        if active:
            run = self.runs[active]
            if run.device is not None and (
                not device or getattr(run.device.adb, "serial", None) == device
            ):
                return run.device
        key = device or ""
        cached = self._preview_devices.get(key)
        if cached is not None:
            dev, ts = cached
            if not isinstance(getattr(dev, "backend", None), AdbFastTransport) or (
                time.monotonic() - ts < 10.0
            ):
                return dev
        config = load()
        adb = Adb(device)
        dev = Device(adb, config["general"]["transport"])
        self._preview_devices[key] = (dev, time.monotonic())
        return dev

    def invalidate_preview(self, device: str | None = None):
        self._preview_devices.pop(device or "", None)

    async def grab_jpeg(
        self,
        device,
        key: str,
        min_interval: float = 1 / 15,
        edge: int = 540,
        quality: int = 75,
    ) -> bytes:
        now = time.monotonic()
        cached = self._frame_cache.get(key)
        if cached and now - cached[0] < min_interval:
            return cached[1]
        lock = self._frame_locks.setdefault(key, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            cached = self._frame_cache.get(key)
            if cached and now - cached[0] < min_interval:
                return cached[1]
            raw = await asyncio.to_thread(frame_to_jpeg, device, edge, quality)
            self._frame_cache[key] = (time.monotonic(), raw)
            return raw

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
                    run.device = controls.device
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
                run.device = None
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

    def voice(self, sid: str, transcript: str, started: bool = False) -> dict:
        run = self.runs.get(sid)
        if not run or run.status != "running":
            raise ValueError("Session is not running")
        if started:
            run.bus.submit(ControlEvent("SpeechStarted"))
            return {"status": "completed", "session_id": sid, "summary": "Hold queued"}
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
    """Minimal stdlib asyncio HTTP + SSE + MJPEG server bound strictly to 127.0.0.1."""

    def __init__(
        self,
        manager: AsyncSessionManager | None = None,
        token: str | None = None,
        default_device: str | None = None,
    ):
        self.manager = manager or AsyncSessionManager()
        self.token = token or secrets.token_urlsafe(24)
        self.default_device = default_device
        self.server = None
        self.port = 0
        self._closed = asyncio.Event()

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
            while not self._closed.is_set():
                get_task = asyncio.create_task(queue.get())
                close_task = asyncio.create_task(self._closed.wait())
                done, pending = await asyncio.wait(
                    [get_task, close_task], timeout=15, return_when=asyncio.FIRST_COMPLETED
                )
                for p in pending:
                    p.cancel()
                    with suppress(asyncio.CancelledError):
                        await p
                if close_task in done or self._closed.is_set():
                    break
                if get_task not in done:
                    writer.write(b": keepalive\n\n")
                    await writer.drain()
                    if run.status != "running":
                        break
                    continue
                event = get_task.result()
                payload = serialize_event(event)
                writer.write(
                    f"event: {payload['kind']}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf8")
                )
                await writer.drain()
                if event.kind == "SessionFinished":
                    break
        except (ConnectionError, BrokenPipeError, asyncio.CancelledError):
            pass
        finally:
            run.bus.unsubscribe(queue)

    @staticmethod
    def _parse_int(query: dict[str, list[str]], key: str, default: int | None, lo: int, hi: int):
        raw = (query.get(key) or [None])[0]
        if raw is None or raw == "":
            return default
        try:
            val = int(raw)
        except ValueError as exc:
            raise ValueError(f"Invalid {key}") from exc
        return max(lo, min(hi, val))

    async def _fetch_stream_frame(
        self, run: ManagedRun | None, device_id: str | None, min_interval: float
    ) -> tuple[bytes | None, bool, bool]:
        if run is not None:
            if run.device is not None:
                key = f"dev:{getattr(run.device.adb, 'serial', run.sid)}"
                raw = await self.manager.grab_jpeg(run.device, key, min_interval=min_interval)
                run.latest_jpeg = raw
                is_adb = isinstance(getattr(run.device, "backend", None), AdbFastTransport)
                return raw, is_adb, False
            if run.latest_jpeg is not None:
                return run.latest_jpeg, False, run.status != "running"
            return None, False, run.status != "running"
        dev = await asyncio.to_thread(self.manager.preview_device, device_id)
        key = f"dev:{getattr(dev.adb, 'serial', device_id or '')}"
        raw = await self.manager.grab_jpeg(dev, key, min_interval=min_interval)
        is_adb = isinstance(getattr(dev, "backend", None), AdbFastTransport)
        return raw, is_adb, False

    async def _stream_mjpeg(
        self, writer, sid: str | None, query: dict[str, list[str]]
    ):
        run = None
        if sid is not None:
            run = self.manager.runs.get(sid)
            if not run:
                await self._send_json(writer, 404, "Not Found", {"error": "Session not found"})
                return
        fps = self._parse_int(query, "fps", 12, 1, 20)
        max_frames = self._parse_int(query, "max_frames", None, 1, 10000)
        device_id = (query.get("device") or [None])[0] or self.default_device
        interval = 1.0 / fps

        raw = None
        is_adb = False
        done_after = False
        deadline = time.monotonic() + (3.0 if run is not None else 0.1)
        while not self._closed.is_set():
            try:
                raw, is_adb, done_after = await self._fetch_stream_frame(run, device_id, interval)
            except Exception as exc:
                if sid is None:
                    self.manager.invalidate_preview(device_id)
                await self._send_json(
                    writer,
                    503,
                    "Service Unavailable",
                    {"error": f"Device stream unavailable: {exc}"},
                )
                return
            if raw is not None or done_after or time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.05)

        if raw is None:
            await self._send_json(writer, 404, "Not Found", {"error": "Frame not ready"})
            return

        if is_adb:
            fps = min(fps, 2)
            interval = 1.0 / fps

        writer.write(
            (
                "HTTP/1.1 200 OK\r\n"
                f"Content-Type: multipart/x-mixed-replace; boundary={MJPEG_BOUNDARY}\r\n"
                "Cache-Control: no-store, no-cache, must-revalidate\r\n"
                "Pragma: no-cache\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
        )
        await writer.drain()

        sent = 0
        try:
            while not self._closed.is_set():
                t0 = time.monotonic()
                part = (
                    f"--{MJPEG_BOUNDARY}\r\n"
                    "Content-Type: image/jpeg\r\n"
                    f"Content-Length: {len(raw)}\r\n\r\n"
                ).encode("ascii")
                writer.write(part + raw + b"\r\n")
                await writer.drain()
                sent += 1
                if (max_frames is not None and sent >= max_frames) or done_after:
                    break
                wait_s = max(0.005, interval - (time.monotonic() - t0))
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._closed.wait(), timeout=wait_s)
                if self._closed.is_set():
                    break
                try:
                    next_raw, is_adb, done_after = await self._fetch_stream_frame(
                        run, device_id, interval
                    )
                    if is_adb:
                        interval = max(interval, 0.5)
                    if next_raw is not None:
                        raw = next_raw
                except Exception:
                    if sid is None:
                        self.manager.invalidate_preview(device_id)
                    break
        except (ConnectionError, BrokenPipeError, asyncio.CancelledError):
            pass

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
            elif method == "GET" and path == "/stream.mjpg":
                await self._stream_mjpeg(writer, None, query)
            elif method == "GET" and path == "/frame.jpg":
                device_id = (query.get("device") or [None])[0] or self.default_device
                try:
                    raw, _, _ = await self._fetch_stream_frame(None, device_id, 0.05)
                except Exception as exc:
                    self.manager.invalidate_preview(device_id)
                    await self._send_json(
                        writer, 503, "Service Unavailable", {"error": f"Device unavailable: {exc}"}
                    )
                else:
                    await self._send_bytes(writer, 200, "OK", "image/jpeg", raw)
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
                    "duplex": body.get("duplex") is True,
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
                elif len(segments) == 2 and segments[1] == "stream.mjpg" and method == "GET":
                    await self._stream_mjpeg(writer, sid, query)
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
                        writer, 200, "OK", self.manager.voice(
                            sid, str(body.get("transcript") or ""), body.get("started") is True
                        )
                    )
                elif len(segments) == 2 and segments[1] == "resume" and method == "POST":
                    resumed_sid = await self.manager.resume(sid, bool(body.get("auto_confirm", False)))
                    await self._send_json(writer, 202, "Accepted", {"status": "running", "session_id": resumed_sid})
                else:
                    await self._send_json(writer, 404, "Not Found", {"error": "Unknown endpoint"})
            else:
                await self._send_json(writer, 404, "Not Found", {"error": "Unknown endpoint"})
        except (ConnectionError, BrokenPipeError):
            pass
        except (ValueError, RuntimeError) as exc:
            with suppress(OSError):
                await self._send_json(writer, 400, "Bad Request", {"error": str(exc)})
        except Exception:
            with suppress(OSError):
                await self._send_json(writer, 500, "Internal Server Error", {"error": "Internal error"})
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    async def start(self, port: int = 0):
        self._closed.clear()
        self.server = await asyncio.start_server(self._handle, host="127.0.0.1", port=port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def close(self):
        self._closed.set()
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None


def serve(port: int = 8765, open_ui: bool = False, device: str | None = None):
    async def _run():
        srv = LoopbackEventServer(default_device=device)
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
