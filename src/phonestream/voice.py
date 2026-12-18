"""Optional companion voice override client for PhoneStream (`pstream voice`).

Streams microphone audio (via optional `sounddevice`), WAV files, or piped
transcripts through a lightweight pure-Python energy VAD and pluggable ASR
backend (`faster-whisper`, OpenAI-compatible `/audio/transcriptions`, or an
external CLI command), pushing final utterances to `POST /sessions/{id}/voice`
on a running `pstream serve` instance.

Core dependencies stay zero-bloat: audio capture & local ASR packages live
under the optional `[project.optional-dependencies].voice` extra.
"""

from __future__ import annotations

import array
import io
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import wave
from collections import deque
from pathlib import Path
from typing import Callable

import httpx

STOP_KEYWORDS_RE = re.compile(
    r"^\s*(?:停|停下|停止|别动|别点了|取消|中止|stop|cancel|abort|halt)\s*[!！。.]*\s*$",
    re.IGNORECASE,
)


def pcm16_rms(chunk: bytes) -> float:
    """Return normalized RMS amplitude in [0.0, 1.0] for little-endian int16 PCM."""
    if len(chunk) < 2:
        return 0.0
    usable = chunk[: len(chunk) - (len(chunk) % 2)]
    samples = array.array("h")
    samples.frombytes(usable)
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        return 0.0
    mean_sq = sum(s * s for s in samples) / len(samples)
    return min(1.0, math.sqrt(mean_sq) / 32768.0)


def pcm16_to_wav(pcm: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap mono 16-bit PCM bytes into an in-memory WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


class EnergyVAD:
    """Simple streaming energy-based VAD over fixed-duration int16 PCM frames."""

    def __init__(
        self,
        sample_rate: int = 16000,
        frame_ms: int = 30,
        threshold: float | None = None,
        min_speech_ms: int = 240,
        silence_ms: int = 700,
        pre_roll_ms: int = 180,
        max_utterance_ms: int = 8000,
    ):
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.adaptive = threshold is None
        self.threshold = 0.015 if self.adaptive else threshold
        self._noise: deque[float] = deque(maxlen=max(3, round(1000 / frame_ms)))
        self.min_speech_frames = max(1, round(min_speech_ms / frame_ms))
        self.silence_frames = max(1, round(silence_ms / frame_ms))
        self.max_frames = max(self.min_speech_frames + 1, round(max_utterance_ms / frame_ms))
        self._pre_roll: deque[bytes] = deque(maxlen=max(1, round(pre_roll_ms / frame_ms)))
        self._active = False
        self._voiced = 0
        self._silent = 0
        self._buf: list[bytes] = []

    def buffered_pcm(self):
        return b"".join(self._buf)

    @property
    def speech_detected(self):
        return self._active and self._voiced >= self.min_speech_frames

    def observe_noise(self, level: float) -> None:
        """Track the lower quartile of the last second of idle audio."""
        self._noise.append(level)
        if len(self._noise) * self.frame_ms >= 240:
            floor = sorted(self._noise)[len(self._noise) // 4]
            self.threshold = min(0.1, max(0.0018, 2.5 * floor))

    def feed(self, frame: bytes) -> bytes | None:
        """Feed one PCM16 frame; returns complete WAV bytes when an utterance ends."""
        level = pcm16_rms(frame)
        voiced = level >= self.threshold
        if not self._active:
            if voiced:
                self._active = True
                self._voiced = 1
                self._silent = 0
                self._buf = [*self._pre_roll, frame]
                self._pre_roll.clear()
            else:
                self._pre_roll.append(frame)
                if self.adaptive:
                    self.observe_noise(level)
            return None

        self._buf.append(frame)
        if voiced:
            self._voiced += 1
            self._silent = 0
        else:
            self._silent += 1

        if self._silent >= self.silence_frames or len(self._buf) >= self.max_frames:
            return self.flush()
        return None

    def flush(self) -> bytes | None:
        """Finalize any in-progress utterance (returns WAV bytes if long enough)."""
        if not self._active:
            return None
        ok = self._voiced >= self.min_speech_frames
        pcm = b"".join(self._buf) if ok else b""
        self._active = False
        self._voiced = 0
        self._silent = 0
        self._buf = []
        return pcm16_to_wav(pcm, self.sample_rate) if pcm else None


def is_stop_command(transcript: str) -> bool:
    return bool(STOP_KEYWORDS_RE.match(transcript or ""))


class FasterWhisperTranscriber:
    """Lazy wrapper around optional `faster-whisper` local ASR."""

    def __init__(self, model: str = "small", language: str = "zh"):
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError(
                "faster-whisper not installed. Install optional voice extra: "
                "uv pip install 'phonestream[voice]'"
            ) from exc
        self._model = WhisperModel(model, device="auto", compute_type="int8")
        self.language = language or None

    def transcribe(self, wav_bytes: bytes) -> str:
        # Decode here so faster-whisper never passes metadata_errors to PyAV 19.
        import av
        import numpy as np

        resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)
        with av.open(io.BytesIO(wav_bytes), mode="r") as source:
            chunks = [
                out.to_ndarray().ravel()
                for frame in source.decode(audio=0)
                for out in resampler.resample(frame)
            ]
            chunks.extend(out.to_ndarray().ravel() for out in resampler.resample(None))
        if not chunks:
            return ""
        segments, _ = self._model.transcribe(
            np.concatenate(chunks), language=self.language, vad_filter=True
        )
        return "".join(seg.text for seg in segments).strip()


class OpenAITranscriber:
    """OpenAI-compatible `/audio/transcriptions` client using core `httpx`."""

    def __init__(
        self,
        base_url: str,
        model: str = "whisper-1",
        api_key: str = "",
        language: str = "zh",
        transport: httpx.BaseTransport | None = None,
    ):
        url = base_url.rstrip("/")
        if not url.endswith("/audio/transcriptions"):
            url = url + "/audio/transcriptions"
        self.url = url
        self.model = model
        self.api_key = api_key
        self.language = language
        self.transport = transport

    def transcribe(self, wav_bytes: bytes) -> str:
        hdrs = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        data = {"model": self.model}
        if self.language:
            data["language"] = self.language
        with httpx.Client(timeout=30, trust_env=False, transport=self.transport) as client:
            resp = client.post(
                self.url,
                headers=hdrs,
                data=data,
                files={"file": ("utterance.wav", wav_bytes, "audio/wav")},
            )
            resp.raise_for_status()
            body = resp.json()
        return str(body.get("text") or "").strip()


class CommandTranscriber:
    """Delegates transcription of a temporary WAV file to a local shell command."""

    def __init__(self, command: str):
        parts = shlex.split(command)
        if not parts:
            raise ValueError("Empty ASR command")
        self.parts = parts

    def transcribe(self, wav_bytes: bytes) -> str:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            f.write(wav_bytes)
            tmp = Path(f.name)
        try:
            argv = [str(tmp) if p == "{wav}" else p for p in self.parts]
            if "{wav}" not in self.parts:
                argv.append(str(tmp))
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
            if proc.returncode != 0:
                raise RuntimeError(f"ASR command failed ({proc.returncode}): {proc.stderr.strip()}")
            return proc.stdout.strip()
        finally:
            tmp.unlink(missing_ok=True)


class VoiceBridge:
    """Pushes transcribed voice overrides to a loopback `pstream serve` instance."""

    def __init__(
        self,
        server_url: str,
        token: str,
        session_id: str | None = None,
        stop_words: bool = True,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = server_url.rstrip("/")
        self.token = token
        self.session_id = session_id
        self.stop_words = stop_words
        self.headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        self.transport = transport

    def resolve_session(self, client: httpx.Client) -> str | None:
        if self.session_id:
            return self.session_id
        resp = client.get(f"{self.base_url}/health", headers=self.headers)
        resp.raise_for_status()
        return resp.json().get("active_session")

    def hold(self) -> str | None:
        with httpx.Client(timeout=2, trust_env=False, transport=self.transport) as client:
            sid = self.resolve_session(client)
            if sid:
                response = client.post(
                    f"{self.base_url}/sessions/{sid}/voice",
                    headers=self.headers, json={"started": True},
                )
                response.raise_for_status()
            return sid

    def push(self, transcript: str, sid: str | None = None) -> dict:
        text = transcript.strip()
        if not text:
            return {"status": "skipped", "reason": "empty transcript"}
        with httpx.Client(timeout=10, trust_env=False, transport=self.transport) as client:
            sid = sid or self.resolve_session(client)
            if not sid:
                return {"status": "skipped", "reason": "no active session", "transcript": text}
            if self.stop_words and is_stop_command(text):
                resp = client.post(
                    f"{self.base_url}/sessions/{sid}/override",
                    headers=self.headers,
                    json={},
                )
            else:
                resp = client.post(
                    f"{self.base_url}/sessions/{sid}/voice",
                    headers=self.headers,
                    json={"transcript": text, "final": True},
                )
            resp.raise_for_status()
            result = resp.json()
            result["transcript"] = text
            return result


def build_transcriber(
    backend: str = "auto",
    model: str = "small",
    language: str = "zh",
    asr_url: str | None = None,
    asr_key: str = "",
    asr_cmd: str | None = None,
):
    if backend == "command" or (backend == "auto" and asr_cmd):
        if not asr_cmd:
            raise ValueError("--asr-cmd is required for backend=command")
        return CommandTranscriber(asr_cmd)
    if backend == "openai" or (backend == "auto" and asr_url):
        if not asr_url:
            raise ValueError("--asr-url is required for backend=openai")
        return OpenAITranscriber(asr_url, model=model, api_key=asr_key, language=language)
    if backend in {"auto", "faster-whisper"}:
        return FasterWhisperTranscriber(model=model, language=language)
    raise ValueError(f"Unsupported ASR backend: {backend}")


def run_mic_loop(
    bridge: VoiceBridge,
    transcriber,
    vad: EnergyVAD,
    emit: Callable[[dict], None],
    realtime=None,
):
    try:
        import sounddevice as sd
    except ImportError as exc:
        raise RuntimeError(
            "sounddevice not installed. Install optional voice extra: "
            "uv pip install 'phonestream[voice]'"
        ) from exc

    blocksize = int(vad.sample_rate * vad.frame_ms / 1000)
    with sd.RawInputStream(
        samplerate=vad.sample_rate,
        blocksize=blocksize,
        channels=1,
        dtype="int16",
    ) as stream:
        if vad.adaptive:
            # Sample before announcing readiness, even if ambient noise exceeds
            # the old fixed threshold and would otherwise look like speech.
            for _ in range(math.ceil(240 / vad.frame_ms)):
                data, _ = stream.read(blocksize)
                vad.observe_noise(pcm16_rms(bytes(data)))
        emit({
            "status": "listening", "sample_rate": vad.sample_rate,
            "threshold": vad.threshold, "adaptive": vad.adaptive,
        })
        holding = False
        sid = None
        while True:
            data, _ = stream.read(blocksize)
            wav_bytes = vad.feed(bytes(data))
            if vad.speech_detected and not holding:
                sid = bridge.hold()
                holding = True
                if sid and realtime:
                    answer = realtime(stream, vad, bridge, sid)
                    emit({"status": "held", "answer": answer})
                    holding = False
                    continue
            if wav_bytes:
                holding = False
                if sid:
                    text = transcriber.transcribe(wav_bytes)
                    if text.strip():
                        emit(bridge.push(text, sid))
                    else:
                        emit({"status": "held", "reason": "empty transcript; say continue"})


def run_cli(
    url: str = "http://127.0.0.1:8765",
    token: str | None = None,
    session_id: str | None = None,
    backend: str = "auto",
    model: str = "small",
    language: str = "zh",
    asr_url: str | None = None,
    asr_key: str = "",
    asr_cmd: str | None = None,
    wav_path: str | None = None,
    use_stdin: bool = False,
    vad_threshold: float | None = None,
    stop_words: bool = True,
    realtime_port: int | None = None,
) -> int:
    resolved_token = token or os.getenv("PHONESTREAM_SERVER_TOKEN", "")
    if not resolved_token:
        print(
            json.dumps(
                {"status": "failed", "summary": "Provide --token or PHONESTREAM_SERVER_TOKEN"},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1

    def emit(payload: dict):
        print(json.dumps(payload, ensure_ascii=False), flush=True)

    bridge = VoiceBridge(url, resolved_token, session_id=session_id, stop_words=stop_words)
    try:
        if realtime_port is not None:
            from functools import partial

            from .realtime import ask

            if use_stdin or wav_path or not 1 <= realtime_port <= 65535 or model == "small":
                raise ValueError("Realtime Q&A needs microphone, --model and a valid local port")
            run_mic_loop(bridge, None, EnergyVAD(sample_rate=24000), emit,
                         realtime=partial(ask, port=realtime_port, model=model))
            return 0
        if use_stdin:
            for line in sys.stdin:
                text = line.strip()
                if text:
                    emit(bridge.push(text))
            return 0

        transcriber = build_transcriber(
            backend=backend,
            model=model,
            language=language,
            asr_url=asr_url,
            asr_key=asr_key or os.getenv("OPENAI_API_KEY", ""),
            asr_cmd=asr_cmd,
        )
        if wav_path:
            wav_bytes = Path(wav_path).read_bytes()
            text = transcriber.transcribe(wav_bytes)
            emit(bridge.push(text))
            return 0

        vad = EnergyVAD(threshold=vad_threshold)
        run_mic_loop(bridge, transcriber, vad, emit)
        return 0
    except KeyboardInterrupt:
        emit({"status": "stopped"})
        return 0
    except Exception as exc:
        print(
            json.dumps({"status": "failed", "summary": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
