from asyncio import Queue, QueueFull
from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class ControlEvent:
    kind: Literal[
        "GoalSubmitted",
        "StepOverride",
        "UserInterrupt",
        "HumanTouchTakeover",
        "TakeoverResolved",
        "VoiceTranscriptChunk",
        "SpeechStarted",
    ]
    text: str = ""


@dataclass(frozen=True)
class StreamEvent:
    kind: Literal[
        "FrameUpdated",
        "IdleDetected",
        "VoiceHeld",
        "VoiceAnswer",
        "PlanDiscarded",
        "ActionPlanned",
        "GuideAnnotation",
        "ActionExecuted",
        "GuardrailTriggered",
        "SessionFinished",
    ]
    data: dict = field(default_factory=dict)


class EventBus:
    def __init__(self):
        self.controls = Queue()
        self.subscribers = set()

    def submit(self, event: ControlEvent):
        self.controls.put_nowait(event)

    def subscribe(self):
        queue = Queue(64)
        self.subscribers.add(queue)
        return queue

    def unsubscribe(self, queue):
        self.subscribers.discard(queue)

    def publish(self, kind, **data):
        for queue in self.subscribers:
            try:
                queue.put_nowait(StreamEvent(kind, data))
            except QueueFull:
                queue.get_nowait()
                queue.put_nowait(StreamEvent(kind, data))
