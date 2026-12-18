"""Interruptible goal execution. Coordinates never survive a screen change."""

import asyncio
import json
import re
import subprocess
import time
from copy import copy

import httpx

from phonestream.models import client, decision, local_decision
from phonestream.perception import ocr
from phonestream.router.dynamic import DynamicRouter
from phonestream.router.policy import Privacy, Router
from phonestream.router.registry import DeepLinkRegistry
from phonestream.transport.device import FrameDiffWatcher

from .events import ControlEvent, EventBus
from .guard import classify
from .state import StateFingerprinter, TrajectoryHook
from .store import folder, save, snapshot


class Replan(Exception):
    pass


class VoiceHold(Exception):
    pass


class SensitiveQuestion(Exception):
    pass


class HumanTakeover(Exception):
    pass


def interrupt(sid, goal=None):
    path = folder(sid)
    if not (path / "running").exists():
        raise ValueError("Session is not running")
    save(path / "interrupt.json", {"goal": goal})
    return {"status": "completed", "session_id": sid, "summary": "Interrupt queued"}


class Session:
    def __init__(self, sid, controls, config, options, bus=None, encoder=None, previous=None):
        self.sid = sid
        self.path = folder(sid)
        self.controls = controls
        self.device = controls.device
        self.config = config
        self.general = config["general"]
        self.options = options
        self.goal = options["goal"]
        self.bus = bus or EventBus()
        self.encoder = encoder or StateFingerprinter()
        self.router = Router()
        self.registry = DeepLinkRegistry()
        self.privacy = Privacy(
            config, options.get("profile"), options.get("allow_cloud_sensitive", False)
        )
        self.dynamic = (
            DynamicRouter(config, self.privacy)
            if config.get("routing", {}).get("enabled") and not options.get("profile")
            else None
        )
        self.hook = (
            TrajectoryHook(self.path / "trajectory.jsonl") if self.general["trajectory"] else None
        )
        self.history = []
        self.counts = dict.fromkeys(
            ["deeplink", "ocr_fast", "decision_fast", "vlm_fast", "vlm_strong"], 0
        )
        self.first = True
        self.resolved = False
        self.elapsed = 0
        self.timings = []
        self.image = None
        self.pending = None
        self._cached_obs = None
        self.duplex = options.get("duplex", False)
        self.prefetch = None
        self.metrics = dict(attempted=0, reused=0, stale=0, predictions=0)
        self.model_calls = dict(decision=0, vision=0)
        self.held = False
        self.question = None
        self.remaining = 0
        if previous:
            self.history = previous["history"]
            self.counts.update(previous["counts"])
            self.first = False
            self.privacy.sensitive = previous["sensitive"]
            self.elapsed = previous["elapsed"]
            self.timings = previous["timings"]
            self.pending = previous.get("pending")
            if previous["status"] == "paused_takeover":
                self.resolved = True
                self.history.append({"kind": "manual_takeover_resolved"})

    def control(self):
        request = self.path / "interrupt.json"
        if request.exists():
            goal = json.loads(request.read_text("utf8"))["goal"]
            request.unlink()
            self.bus.submit(ControlEvent("StepOverride" if goal else "UserInterrupt", goal or ""))
        while not self.bus.controls.empty():
            event = self.bus.controls.get_nowait()
            if event.kind == "SpeechStarted":
                self.held = True
                self.question = None
                self.bus.publish("VoiceHeld")
                raise VoiceHold
            if event.kind == "UserInterrupt":
                raise InterruptedError
            if event.kind == "HumanTouchTakeover":
                raise HumanTakeover(event.text)
            if event.kind in {"StepOverride", "VoiceTranscriptChunk"} and event.text.strip():
                text = event.text.strip()
                if event.kind == "VoiceTranscriptChunk":
                    command = text.rstrip("。！.!？?").casefold()
                    if command in {"继续", "继续执行", "resume", "continue"}:
                        self.held = False
                        self.question = None
                        raise VoiceHold
                    if command in {"暂停", "等一下", "pause"}:
                        self.held = True
                        raise VoiceHold
                    if re.match(r"^(问一下|插问|ask )", command):
                        self.question = text
                        self.held = True
                        raise VoiceHold
                self.held = False
                self.question = None
                self.goal = self.options["goal"] = text
                self.first = True
                self.resolved = False
                self.history = []
                self.pending = None
                self._cached_obs = None
                self.router = Router()
                raise Replan
            if event.kind == "TakeoverResolved":
                self.resolved = True
            if event.kind == "GoalSubmitted":
                self.goal = event.text

    async def interruptible(self, coro, image=None):
        task = asyncio.ensure_future(coro)
        watch = image is not None and self.duplex
        baseline = FrameDiffWatcher.sample(image) if watch else None
        last = time.monotonic()
        try:
            while not task.done():
                await asyncio.wait([task], timeout=0.04)
                self.control()
                if watch and not task.done() and time.monotonic() - last >= 0.08:
                    fresh = await asyncio.to_thread(self.device.frame)
                    last = time.monotonic()
                    if fresh.size != image.size or FrameDiffWatcher.difference(
                        baseline, FrameDiffWatcher.sample(fresh)
                    ) > 8:
                        task.cancel()
                        self.metrics["stale"] += 1
                        self.bus.publish("PlanDiscarded", reason="screen changed")
                        await asyncio.to_thread(
                            self.controls.watcher.wait, self.device, fresh, 0.6, False
                        )
                        raise Replan
            return task.result()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def answer_question(self, question):
        # A side question never reaches Controls or replaces the task history.
        package, image, items, _ = await self.observe()
        self.privacy.observe(package, question)
        if classify({"kind": "observe"}, items, question) == "red":
            raise SensitiveQuestion
        self.control()
        try:
            profile = self.privacy.select()
            self.model_calls["vision"] += 1
            result = await self.interruptible(
                client.predict(
                    profile, "vlm_fast", "只读，直接回答问题，禁止操作：" + question,
                    [], image, items, self.general,
                ),
                image,
            )
        except (client.InvalidAction, httpx.HTTPError):
            self.bus.publish("VoiceAnswer", text="暂时无法回答，原任务仍暂停")
            return
        answer = result.get("text") if result["kind"] == "finish" else None
        self.bus.publish("VoiceAnswer", text=answer or "无法只读回答，未执行操作")

    @staticmethod
    def near_frame(a, b):
        return a.size == b.size and FrameDiffWatcher.difference(
            FrameDiffWatcher.sample(a), FrameDiffWatcher.sample(b)
        ) < 0.15

    @staticmethod
    def same_targets(old, new):
        # Vision confidence and bounding boxes can jitter between JPEG frames.
        return len(old) == len(new) and all(
            a["text"] == b["text"]
            and all(abs(x - y) <= 4 for x, y in zip(a["bounds"], b["bounds"]))
            for a, b in zip(old, new)
        )

    async def settle(self, image, before, action, allow_prefetch):
        delay = 0.40 if action["kind"] in {"back", "home", "swipe", "wait"} else 0.85
        args = (self.device, image, self.controls.timeout, True, delay)
        watcher = self.controls.watcher
        # After a miss, avoid paying for another speculative request this run.
        missed = self.metrics["attempted"] > self.metrics["reused"]
        if not self.duplex or not allow_prefetch or delay < 0.5 or missed:
            _, idle = await asyncio.to_thread(watcher.wait, *args)
            self.control()
            return idle, await self.observe()

        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        wait = asyncio.create_task(asyncio.to_thread(
            watcher.wait, *args, on_stable=lambda: loop.call_soon_threadsafe(ready.set)
        ))
        signal = asyncio.create_task(ready.wait())
        early = None
        try:
            await asyncio.wait([wait, signal], return_when=asyncio.FIRST_COMPLETED)
            if not wait.done():
                early = await self.observe()
                package, frame, items, after = early
                self.control()
                if classify({"kind": "observe"}, items, self.goal) == "red":
                    await wait
                    return False, early
                # Even if settling just finished, inference can overlap the
                # final frame/foreground check and any required second OCR.
                if not wait.done() or (
                    wait.result()[1] and self.near_frame(frame, wait.result()[0])
                ):
                    router = copy(self.router)
                    router.update(before, action, after)
                    self.metrics["attempted"] += 1
                    self.prefetch = asyncio.create_task(self.plan(package, frame, items, router))
            _, idle = await wait
            self.control()
            if early and idle:
                current, fresh = await asyncio.gather(
                    asyncio.to_thread(self.device.focus), asyncio.to_thread(self.device.frame)
                )
                self.privacy.observe(current)
                if current == early[0] and FrameDiffWatcher.same_frame(early[1], fresh):
                    return idle, early
            final = await self.observe()
            # A changed frame always receives a full OCR and safety pass. Only
            # tolerate codec noise with matching text, geometry and routing.
            if early and idle and self.prefetch is not None:
                if (
                    early[0] == final[0] and self.near_frame(early[1], final[1])
                    and self.same_targets(early[2], final[2]) and early[3] == final[3]
                ):
                    return idle, final
            await self.discard_prefetch()
            return idle, final
        finally:
            signal.cancel()
            await asyncio.gather(signal, wait, return_exceptions=True)

    async def discard_prefetch(self):
        if self.prefetch is not None:
            self.prefetch.cancel()
            await asyncio.gather(self.prefetch, return_exceptions=True)
            self.prefetch = None

    async def observe(self):
        package, image = await asyncio.gather(
            asyncio.to_thread(self.device.focus),
            asyncio.to_thread(self.device.frame),
        )
        self.privacy.observe(package, self.goal)
        self.image = image
        self.bus.publish(
            "FrameUpdated",
            frame=image,
            frame_size=list(image.size),
            package=package,
            step=sum(self.counts.values()),
        )
        items = await asyncio.to_thread(ocr.read, image)
        current = await asyncio.to_thread(self.device.focus)
        self.privacy.observe(current)
        if current != package:
            raise Replan
        return package, image, items, self.encoder.encode(image, items)

    async def plan(self, package, image, items, router=None):
        if self.first and self.general["enable_deeplink"] and not self.options.get("no_deeplink"):
            action = self.registry.resolve(self.goal)
            if action:
                return "deeplink", action
        if self.general["enable_fast_path_ocr"]:
            match = re.fullmatch(
                r'(?:点击|点按|tap(?:-text)?)\s*[(（"“]*([^"”）)]+)[)"”）]*', self.goal, re.I
            )
            if match and self.first:
                try:
                    return "ocr_fast", await asyncio.to_thread(
                        self.controls.target, match[1].strip(), image, items
                    )
                except ValueError:
                    pass
            if self.goal in ("读取文字", "读取屏幕文字", "read screen"):
                nodes = await asyncio.to_thread(self.controls.tree, image, 0.15)
                return "ocr_fast", {
                    "kind": "finish",
                    "text": "\n".join(i["text"] for i in nodes or items),
                }
        options = self.config["decision"]
        query = local_decision.is_query(self.goal)
        if query and options["enabled"] in (True, "auto") and options.get("local_rules", True):
            local_answer = await asyncio.to_thread(
                local_decision.resolve, self.goal, package, items, self.controls.reader
            )
            if local_answer:
                if await asyncio.to_thread(self.device.focus) != package:
                    raise Replan
                return "decision_fast", local_answer
        profile = self.dynamic.settings if self.dynamic else self.privacy.select()
        tier = (router or self.router).tier(profile)
        read_only = query or re.search(
            r"只读|禁止任何操作|(?:不要|禁止|不得)(?:点击|操作)|保持原状|"
            r"\bread[- ]only\b|\bdo not (?:tap|click|interact)\b", self.goal, re.I
        )

        def conflicts(action):
            return read_only and action["kind"] not in {"finish", "takeover", "wait"}

        if tier == "vlm_fast" and self.config["decision"].get("profile"):
            candidates = items
            if not candidates and self.config["decision"].get("profile"):
                candidates = await asyncio.to_thread(self.controls.tree, image, 0.15)
            action = await decision.decide(
                self.config, self.privacy, self.goal, package, self.history, candidates, image,
                calls=self.model_calls,
            )
            if action:
                if not conflicts(action):
                    return "decision_fast", action
                if classify(action, items, self.goal) == "red":
                    return "decision_fast", {"kind": "takeover", "text": "Sensitive action"}
                self.privacy.warnings.add("Rejected decision action for read-only goal.")

        async def predict(candidate, route):
            self.metrics["predictions"] += 1
            self.model_calls["vision"] += 1
            result = await client.predict(
                candidate, route, self.goal, self.history, image, items, self.general
            )
            if conflicts(result):
                if classify(result, items, self.goal) == "red":
                    return {"kind": "takeover", "text": "Sensitive action"}
                raise client.InvalidAction("Action conflicts with read-only goal")
            return result

        if self.dynamic:
            tier, action = await self.dynamic.predict(tier, predict)
        else:
            # Pinned profiles retain the original single strong-model retry.
            while True:
                try:
                    action = await predict(profile, tier)
                    break
                except client.InvalidAction as exc:
                    strong = profile.get("strong_model")
                    if tier != "vlm_fast" or not strong or strong == profile["fast_model"]:
                        return tier, {"kind": "takeover", "text": str(exc)}
                    self.privacy.warnings.add("Rejected fast action. Retried with strong model.")
                    tier = "vlm_strong"
        if action["kind"] == "launch":
            action = self.registry.resolve(action["text"])
            if not action:
                raise ValueError("App missing from deeplinks.toml")
        return tier, action

    def finish(self, status, summary, data=None):
        elapsed = self.elapsed + round((time.monotonic() - self.started) * 1000)
        shots = [snapshot(self.sid, self.image)] if self.image else []
        paused = status.startswith("paused")
        if paused:
            self.bus.publish(
                "GuardrailTriggered", status=status, reason=summary, pending=self.pending
            )
            save(
                self.path / "session.json",
                dict(
                    device=self.device.adb.serial,
                    options=self.options,
                    status=status,
                    history=self.history,
                    counts=self.counts,
                    sensitive=self.privacy.sensitive,
                    elapsed=elapsed,
                    timings=self.timings,
                    pending=self.pending,
                ),
            )
        self.bus.publish(
            "SessionFinished",
            status=status,
            summary=summary,
            elapsed_ms=elapsed,
            steps=sum(self.counts.values()),
        )
        return dict(
            session_id=self.sid,
            status=status,
            summary=summary,
            extracted_data=data or {},
            steps=sum(self.counts.values()),
            elapsed_ms=elapsed,
            route_breakdown=self.counts,
            model_calls=self.model_calls,
            screenshots=shots,
            takeover_reason=summary if paused else None,
            warnings=sorted(self.privacy.warnings),
            step_timings=self.timings,
            **({"duplex": self.metrics} if self.duplex else {}),
        )

    async def step(self):
        start = time.monotonic()
        self.control()
        if self._cached_obs is not None:
            package, image, items, before = self._cached_obs
            self._cached_obs = None
        else:
            package, image, items, before = await self.observe()
        self.control()
        if classify({"kind": "observe"}, items, "" if self.resolved else self.goal) == "red":
            self.pending = None
            return self.finish("paused_takeover", "Sensitive goal or screen")
        plan_start = time.monotonic()
        if self.dynamic and self.prefetch is None:
            self.dynamic.last_choice = {}
        if self.pending:
            if (
                self.pending["package"] != package
                or self.pending["items"] != items
                or self.pending["size"] != list(image.size)
            ):
                self.pending = None
                self.options["auto_confirm"] = False
                raise Replan
            route, action = self.pending["route"], self.pending["action"]
            self.pending = None
        else:
            prefetched = self.prefetch
            self.prefetch = None
            route, action = await self.interruptible(
                prefetched or self.plan(package, image, items), image
            )
            if prefetched is not None:
                self.metrics["reused"] += 1
        plan_ms = round((time.monotonic() - plan_start) * 1000)
        choice = self.dynamic.last_choice if self.dynamic else {}
        self.control()
        risk = classify(action, items, self.goal)
        self.counts[route] += 1
        step_num = sum(self.counts.values())
        self.bus.publish(
            "ActionPlanned",
            step=step_num,
            route=route,
            kind_name=action["kind"],
            action=action,
            points=action.get("points"),
            frame_size=list(image.size),
            guard_level=risk,
            **choice,
        )
        if action["kind"] == "takeover":
            return self.finish("paused_takeover", "Model requested manual takeover")
        if self.duplex and action["kind"] == "finish" and route.startswith(("vlm", "decision")):
            current, fresh = await asyncio.gather(
                asyncio.to_thread(self.device.focus), asyncio.to_thread(self.device.frame)
            )
            self.privacy.observe(current)
            self.control()
            if current != package or fresh.size != image.size or FrameDiffWatcher.difference(
                FrameDiffWatcher.sample(image), FrameDiffWatcher.sample(fresh)
            ) > 8:
                self.metrics["stale"] += 1
                raise Replan
        if action["kind"] == "finish" and not action.get("uncertain"):
            self.timings.append(
                dict(route=route, ms=round((time.monotonic() - start) * 1000), plan_ms=plan_ms, **choice)
            )
            data = action.get("data", {})
            return self.finish(
                "failed" if data.get("status") in {"failed", "failure"} else "completed",
                action.get("text", ""),
                data,
            )
        if self.options.get("guide_only"):
            self.timings.append(
                dict(route=route, ms=round((time.monotonic() - start) * 1000), plan_ms=plan_ms, **choice)
            )
            guide_data = dict(
                guide_only=True,
                route=route,
                action=action,
                frame_size=list(image.size),
                guard_level=risk,
            )
            self.bus.publish("GuideAnnotation", step=step_num, **guide_data)
            return self.finish(
                "completed",
                f"Guide only: {action['kind']}"
                + (f" at {action['points']}" if action.get("points") else ""),
                guide_data,
            )
        if action.get("uncertain"):
            action = {"kind": "wait", "uncertain": True}
        if route.startswith("vlm") or route == "decision_fast":
            current, fresh = await asyncio.gather(
                asyncio.to_thread(self.device.focus),
                asyncio.to_thread(self.device.frame),
            )
            self.privacy.observe(current)
            if current != package or fresh.size != image.size:
                labels = await asyncio.to_thread(ocr.read, fresh)
                if classify({"kind": "observe"}, labels) == "red":
                    return self.finish("paused_takeover", "Sensitive screen changed during planning")
                self._cached_obs = (current, fresh, labels, self.encoder.encode(fresh, labels))
                raise Replan
            if not FrameDiffWatcher.same_frame(image, fresh):
                labels = await asyncio.to_thread(ocr.read, fresh)
                if classify({"kind": "observe"}, labels) == "red":
                    return self.finish("paused_takeover", "Sensitive screen changed during planning")
                state = self.encoder.encode(fresh, labels)
                target_changed = False
                if action.get("kind") == "tap" and action.get("label"):
                    old_boxes = [i["bounds"] for i in items if i["text"] == action["label"]]
                    new_boxes = [i["bounds"] for i in labels if i["text"] == action["label"]]
                    target_changed = len(old_boxes) != len(new_boxes) or any(
                        abs(a - b) > 16
                        for ob, nb in zip(old_boxes, new_boxes)
                        for a, b in zip(ob, nb)
                    )
                if before.drifted(state) or target_changed:
                    self._cached_obs = (current, fresh, labels, state)
                    raise Replan
                image, items = fresh, labels
        self.control()
        if action.get("data", {}).get("gesture") or (
            action["kind"] == "type" and action.get("points")
        ):
            return self.finish("paused_takeover", "Compound gesture requires manual execution")
        status = self.controls.apply(
            action, image, items, self.goal, self.options.get("auto_confirm", False)
        )
        if status == "paused_confirm":
            self.pending = dict(
                package=package, items=items, action=action, route=route, size=list(image.size)
            )
            return self.finish(status, "Yellow action requires confirmation")
        if status == "paused_takeover":
            return self.finish(status, "Sensitive action blocked")
        self.bus.publish(
            "ActionExecuted",
            step=step_num,
            action=action["kind"],
            points=action.get("points"),
        )
        self.first = False
        self.history.append(action)
        idle, observation = await self.settle(
            image, before, action, self.remaining > 1 and route != "ocr_fast"
        )
        if idle:
            self.bus.publish("IdleDetected")
        self.control()
        next_pkg, next_img, next_items, after = observation
        if classify({"kind": "observe"}, next_items) == "red":
            return self.finish("paused_takeover", "Sensitive screen after action")
        self._cached_obs = (next_pkg, next_img, next_items, after)
        self.router.update(before, action, after)
        self.timings.append(
            dict(route=route, ms=round((time.monotonic() - start) * 1000), plan_ms=plan_ms, **choice)
        )
        if self.hook:
            self.hook.record(
                before,
                action,
                after,
                "progress" if before.progressed(after) else "stalled",
                sensitive=self.privacy.sensitive,
            )
        if route == "ocr_fast":
            return self.finish("completed", "Text target tapped")
        return None

    async def run(self):
        self.started = time.monotonic()
        marker = self.path / "running"
        marker.touch()
        try:
            self.remaining = self.options.get("max_steps", 20)
            while self.remaining > 0:
                try:
                    self.control()
                    if self.held:
                        if self.question:
                            question, self.question = self.question, None
                            await self.answer_question(question)
                        else:
                            await asyncio.sleep(0.025)
                        continue
                    result = await self.step()
                    if result:
                        return result
                except VoiceHold:
                    self._cached_obs = None
                    self.pending = None
                    await self.discard_prefetch()
                    continue
                except Replan:
                    await self.discard_prefetch()
                self.remaining -= 1
            return self.finish("max_steps", "Step limit reached")
        except SensitiveQuestion:
            return self.finish("paused_takeover", "Sensitive question or screen")
        except HumanTakeover:
            self.pending = None
            return self.finish("paused_takeover", "Human touched screen; paused for manual takeover")
        except InterruptedError:
            return self.finish("failed", "Interrupted by user")
        except (
            RuntimeError,
            ValueError,
            OSError,
            KeyError,
            IndexError,
            httpx.HTTPError,
            subprocess.SubprocessError,
        ) as exc:
            return self.finish(
                "failed", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            )
        finally:
            await self.discard_prefetch()
            marker.unlink(missing_ok=True)
            (self.path / "interrupt.json").unlink(missing_ok=True)
