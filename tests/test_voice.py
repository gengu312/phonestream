import array
import asyncio
import json
import sys
import wave
from contextlib import nullcontext
from unittest.mock import Mock

import httpx
from PIL import Image

from phonestream import cli, server, voice
from phonestream.config import load
from phonestream.core import store
from phonestream.models import client
from phonestream.perception import ocr


def _tone_pcm(amplitude: int, frames: int) -> bytes:
    arr = array.array("h", [amplitude if i % 2 == 0 else -amplitude for i in range(frames)])
    if sys.byteorder != "little":
        arr.byteswap()
    return arr.tobytes()


def test_energy_vad_segments_speech_with_preroll_and_silence():
    vad = voice.EnergyVAD(
        sample_rate=16000,
        frame_ms=30,
        threshold=0.05,
        min_speech_ms=90,
        silence_ms=90,
        pre_roll_ms=60,
    )
    silence = _tone_pcm(0, 480)
    speech = _tone_pcm(8000, 480)

    # Pre-roll silence produces nothing
    assert vad.feed(silence) is None
    assert vad.feed(silence) is None
    # 4 voiced frames (120ms >= 90ms)
    for _ in range(4):
        assert vad.feed(speech) is None
    # 2 silent frames still waiting, 3rd (90ms) emits WAV
    assert vad.feed(silence) is None
    assert vad.feed(silence) is None
    wav_bytes = vad.feed(silence)
    assert wav_bytes is not None and wav_bytes[:4] == b"RIFF"

    # Short click (< min_speech_ms) is discarded
    assert vad.feed(speech) is None
    for _ in range(3):
        assert vad.feed(silence) is None


def test_stop_keywords_and_openai_transcriber():
    assert voice.is_stop_command("停下！")
    assert voice.is_stop_command("  STOP  ")
    assert voice.is_stop_command("别点了")
    assert not voice.is_stop_command("不对，点下面那个")

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(200, json={"text": "不对，点第二个"})

    tr = voice.OpenAITranscriber(
        "http://127.0.0.1:9000/v1",
        model="whisper-1",
        api_key="tok",
        transport=httpx.MockTransport(handler),
    )
    assert tr.transcribe(voice.pcm16_to_wav(_tone_pcm(1000, 480))) == "不对，点第二个"
    assert seen == [("http://127.0.0.1:9000/v1/audio/transcriptions", "Bearer tok")]


def test_command_transcriber_runs_local_cli(tmp_path):
    script = tmp_path / "asr.py"
    script.write_text("import sys; print('点取消' if sys.argv[1].endswith('.wav') else 'bad')")
    tr = voice.CommandTranscriber(f"{sys.executable} {script} {{wav}}")
    assert tr.transcribe(voice.pcm16_to_wav(_tone_pcm(1000, 480))) == "点取消"


def test_voice_bridge_auto_discovers_active_session_and_handles_stop():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, request.content.decode("utf8")))
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "active_session": "ps_live"})
        return httpx.Response(200, json={"status": "completed", "session_id": "ps_live"})

    bridge = voice.VoiceBridge(
        "http://127.0.0.1:8765", "secret", transport=httpx.MockTransport(handler)
    )
    r1 = bridge.push("不对，点下面那个")
    assert r1["status"] == "completed" and r1["transcript"] == "不对，点下面那个"
    assert calls[-1][:2] == ("POST", "/sessions/ps_live/voice")
    assert json.loads(calls[-1][2]) == {"transcript": "不对，点下面那个", "final": True}

    r2 = bridge.push("停下")
    assert r2["status"] == "completed"
    assert calls[-1][:2] == ("POST", "/sessions/ps_live/override")
    assert json.loads(calls[-1][2]) == {}


def test_voice_bridge_end_to_end_against_loopback_server(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "STATE", tmp_path)
    config = load(tmp_path / "empty")
    device = Mock()
    device.adb.serial = "fake"
    device.focus.return_value = "com.example.app"
    device.frame.return_value = Image.new("RGB", (100, 200), "white")
    monkeypatch.setattr(server, "load", lambda: config)
    monkeypatch.setattr(server, "Adb", lambda _: device.adb)
    monkeypatch.setattr(server, "Device", lambda *args: device)
    monkeypatch.setattr(server, "root_for", lambda _: tmp_path)
    monkeypatch.setattr(ocr, "read", Mock(return_value=[dict(text="搜索", bounds=[5, 20, 35, 40])]))

    async def slow_predict(*args):
        await asyncio.sleep(30)

    monkeypatch.setattr(client, "predict", slow_predict)

    async def exercise():
        srv = server.LoopbackEventServer(token="voice-tok")
        port = await srv.start(0)
        base = f"http://127.0.0.1:{port}"
        try:
            async with httpx.AsyncClient(trust_env=False) as http:
                started = await http.post(
                    f"{base}/sessions",
                    headers={"Authorization": "Bearer voice-tok"},
                    json={"goal": "浏览"},
                )
                sid = started.json()["session_id"]
                await asyncio.sleep(0.15)
                # Push voice override through VoiceBridge (auto-discovering active session!)
                bridge = voice.VoiceBridge(base, "voice-tok")
                pushed = await asyncio.to_thread(bridge.push, "点击搜索")
                assert pushed["status"] == "completed" and pushed["session_id"] == sid
                # Wait for session to finish via OCR fast path after VoiceTranscriptChunk replan
                for _ in range(40):
                    st = (await http.get(f"{base}/sessions/{sid}", headers={"Authorization": "Bearer voice-tok"})).json()
                    if st["status"] != "running":
                        break
                    await asyncio.sleep(0.05)
                assert st["status"] == "completed"
                device.backend.act.assert_called_once()
        finally:
            await srv.close()

    asyncio.run(exercise())


def test_cli_voice_parser_and_wav_roundtrip(tmp_path):
    p = cli.parser()
    args = p.parse_args(
        ["voice", "--token", "abc", "--backend", "openai", "--asr-url", "http://127.0.0.1:9000/v1"]
    )
    assert args.command == "voice" and args.token == "abc" and args.backend == "openai"

    wav_file = tmp_path / "sample.wav"
    with wave.open(str(wav_file), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(_tone_pcm(1000, 480))
    assert wav_file.read_bytes()[:4] == b"RIFF"


def test_adaptive_vad_tracks_noise_and_freezes_during_speech():
    vad = voice.EnergyVAD(silence_ms=90)
    for amplitude in (25, 40, 25):
        for _ in range(40):
            assert vad.feed(_tone_pcm(amplitude, 480)) is None
        assert 2 * amplitude / 32768 <= vad.threshold < 4 * amplitude / 32768
    quiet = vad.threshold
    for _ in range(10):
        assert vad.feed(_tone_pcm(110, 480)) is None
        assert vad.threshold == quiet
    for _ in range(2):
        assert vad.feed(_tone_pcm(25, 480)) is None
    assert vad.feed(_tone_pcm(25, 480)).startswith(b"RIFF")
    assert cli.parser().parse_args(["voice"]).vad_threshold is None


def test_fixed_vad_ignores_quiet_speech():
    vad = voice.EnergyVAD(threshold=0.015)
    for _ in range(50):
        assert vad.feed(_tone_pcm(110, 480)) is None
    assert vad.flush() is None
    assert vad.threshold == 0.015


def test_whisper_receives_normalized_audio_without_file_decoder():
    import pytest

    np = pytest.importorskip("numpy")
    tr = voice.FasterWhisperTranscriber.__new__(voice.FasterWhisperTranscriber)
    tr.language = "zh"
    tr._model = Mock()
    tr._model.transcribe.return_value = ([Mock(text="停止")], None)
    assert tr.transcribe(voice.pcm16_to_wav(_tone_pcm(8192, 480))) == "停止"
    samples = tr._model.transcribe.call_args.args[0]
    assert samples.dtype == np.float32 and samples.shape == (480,)
    assert np.allclose(abs(samples), 0.25)
    tr.transcribe(voice.pcm16_to_wav(_tone_pcm(8192, 8000), sample_rate=8000))
    assert tr._model.transcribe.call_args.args[0].shape == (16000,)


def test_mic_calibrates_before_listening_in_noisy_room(monkeypatch):
    import pytest

    sd = Mock()
    stream = Mock()
    stream.read.side_effect = [(_tone_pcm(800, 480), False)] * 8 + [KeyboardInterrupt()]
    sd.RawInputStream.return_value = nullcontext(stream)
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    events = []
    vad = voice.EnergyVAD()
    with pytest.raises(KeyboardInterrupt):
        voice.run_mic_loop(Mock(), Mock(), vad, events.append)
    assert events[0]["threshold"] == vad.threshold == 2.5 * 800 / 32768
    assert events[0]["adaptive"] is True


def test_mic_holds_before_transcription_and_pins_session(monkeypatch):
    vad = voice.EnergyVAD(threshold=0.01, min_speech_ms=60, silence_ms=60)
    samples = iter([8000, 8000, 8000, 0, 0])
    order = []
    bridge = Mock()
    bridge.hold.side_effect = lambda: order.append("hold") or "ps_original"
    transcriber = Mock()
    transcriber.transcribe.side_effect = lambda _: order.append("asr") or "继续"
    stream = Mock()
    stream.read.side_effect = lambda n: (_tone_pcm(next(samples), n), False)
    monkeypatch.setitem(sys.modules, "sounddevice", Mock(RawInputStream=lambda **kw: nullcontext(stream)))
    try:
        voice.run_mic_loop(bridge, transcriber, vad, lambda _: None)
    except StopIteration:
        pass
    assert order == ["hold", "asr"]
    bridge.push.assert_called_once_with("继续", "ps_original")


def test_realtime_audio_and_image_are_question_only():
    from phonestream.realtime import exchange

    vad = voice.EnergyVAD(sample_rate=24000, threshold=0.01, min_speech_ms=60, silence_ms=60)
    for _ in range(2):
        vad.feed(_tone_pcm(8000, 720))
    stream = Mock()
    stream.read.return_value = (_tone_pcm(0, 720), False)
    ws = Mock()
    ws.recv.return_value = json.dumps({"type": "response.done", "response": {
        "status": "completed", "output": [{"content": [{"type": "output_text", "text": "点击"}]}]
    }})
    assert exchange(ws, b"test", stream, vad, "test-model") == "点击"
    events = [json.loads(call.args[0]) for call in ws.send.call_args_list]
    assert events[1]["item"]["content"][0]["type"] == "input_image"
    assert [e["type"] for e in events[2:]] == ["input_audio_buffer.append"] * 3 + [
        "input_audio_buffer.commit", "response.create"
    ]
