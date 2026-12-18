import hashlib
import json
import re
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class State:
    phash: int
    words: frozenset[str]

    def progressed(self, other):
        common = len(self.words & other.words)
        if self.words and other.words:
            return common / max(len(self.words), len(other.words)) < 0.8
        return bool(self.words or other.words) or (self.phash ^ other.phash).bit_count() >= 7

    def drifted(self, other):
        common = len(self.words & other.words)
        if self.words and other.words:
            return common / max(len(self.words), len(other.words)) < 0.5
        return bool(self.words or other.words) or (self.phash ^ other.phash).bit_count() > 16


class StateEncoder(Protocol):
    def encode(self, image, items) -> State: ...


class StateFingerprinter:
    def encode(self, image, items):
        thumb = image.convert("L").resize((9, 8))
        bits = 0
        for row in range(8):
            for col in range(8):
                bits = (bits << 1) | int(
                    thumb.getpixel((col, row)) > thumb.getpixel((col + 1, row))
                )
        words = set()
        for item in items:
            text = re.sub(r"\s+", "", item["text"]).casefold()
            if (
                text
                and not re.fullmatch(r"[0-9:：%]+", text)
                and item["bounds"][1] > 0.035 * image.height
            ):
                words.add(hashlib.blake2s(text.encode(), digest_size=8).hexdigest())
        return State(bits, frozenset(words))


class TrajectoryHook:
    def __init__(self, path):
        self.path = path

    def record(self, before, action, after, outcome, *, sensitive):
        if sensitive:
            return

        def encode(state):
            return {"hash": state.phash, "words": sorted(state.words)}

        safe = {key: action[key] for key in ("kind", "points") if key in action}
        with self.path.open("a", encoding="utf8") as f:
            f.write(json.dumps([encode(before), safe, encode(after), outcome]) + "\n")
