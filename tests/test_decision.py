import asyncio
import json
import tomllib
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from PIL import Image

from phonestream import config as ps_config
from phonestream.models.decision import SystemOneDecisionClient, decide
from phonestream.router.policy import Privacy

IMG = Image.new("RGB", (1080, 2400), "white")
_BASE = tomllib.loads(Path(ps_config.__file__).with_suffix(".toml").read_text("utf8"))


def _cfg(profile="decider", fallback="", images=False, policy="enforce_local", timeout_ms=350):
    cfg = json.loads(json.dumps(_BASE))
    cfg["privacy"]["sensitive_app_policy"] = policy
    cfg["profiles"]["local"]["base_url"] = cfg["decision_profiles"]["laya"]["base_url"]
    cfg["decision"].update(
        enabled=True,
        profile=profile,
        local_fallback_profile=fallback,
        timeout_ms=timeout_ms,
    )
    cfg["decision_profiles"]["laya"].setdefault("api_key", "")
    cfg["decision_profiles"]["decider"].update(api_key="k-test", images=images)
    return cfg


def _transport(answers, captured=None, status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append((str(request.url), json.loads(request.content)))
        return httpx.Response(status, json={"answers": answers})

    return httpx.MockTransport(handler)


def _patch_client(transport):
    orig = SystemOneDecisionClient

    def factory(profile, timeout=0.35, **_):
        return orig(profile, timeout=timeout, transport=transport)

    return patch("phonestream.models.decision.SystemOneDecisionClient", side_effect=factory)


def test_endpoints_and_all_four_question_types():
    cfg = _cfg()
    qs = {
        "c": {"type": "choice"},
        "n": {"type": "noul"},
        "s": {"type": "score"},
        "l": {"type": "locate"},
    }
    answers = {
        "c": {"type": "choice", "choice": "e0", "probabilities": {"e0": 0.9}, "confidence": 0.9},
        "n": {"type": "noul", "noul": 0.25},
        "s": {"type": "score", "score": 3.5, "confidence": 0.8},
        "l": {"type": "locate", "spans": [{"start": 0, "end": 4, "text": "Open", "score": 0.95}]},
    }
    for name in ("laya", "decider"):
        url = cfg["decision_profiles"][name]["base_url"]
        seen = []
        client = SystemOneDecisionClient(
            {"base_url": url, "model": "m", "api_key": "tok"},
            transport=_transport(answers, seen),
        )
        res = asyncio.run(client.ask("state", qs))
        assert seen[0][0] == url
        assert res["c"]["choice"] == "e0" and res["n"]["noul"] == 0.25
        assert res["s"]["score"] == 3.5 and res["l"]["spans"][0]["text"] == "Open"

    bad_url = cfg["decision_profiles"]["laya"]["base_url"].replace("/systemone", "/other")
    with pytest.raises(ValueError):
        asyncio.run(SystemOneDecisionClient({"base_url": bad_url, "model": "m"}).ask("state", qs))


def test_image_payload_and_252_plus_3_criteria_cap():
    items = [{"text": f"item-{i}", "bounds": [10, 20, 110, 120]} for i in range(260)]
    answers = {
        "safety_red": {"type": "noul", "noul": 0.1},
        "goal_done": {"type": "noul", "noul": 0.1},
        "next_element": {"type": "choice", "choice": "e0", "confidence": 0.95},
    }
    seen = []
    cfg = _cfg(profile="decider", images=True)
    with _patch_client(_transport(answers, seen)):
        out = asyncio.run(decide(cfg, Privacy(cfg), "open", "com.demo", [], items, IMG))
    assert out == {"kind": "tap", "points": [60, 70], "label": "item-0"}
    body = seen[0][1]
    assert isinstance(body["state"], list) and len(body["state"]) == 2
    assert body["state"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    state = json.loads(body["state"][0])
    assert state["bounds"]["e0"] == [9, 8, 102, 50]
    assert state["bounds"].keys() == state["elements"].keys()
    criteria = body["questions"]["next_element"]["criteria"]
    assert len(criteria) == 255
    assert {"need_vision", "scroll_down", "back"} <= set(criteria)
    assert "e251" in criteria and "e252" not in criteria


def test_thresholds_and_actions():
    cfg = _cfg(profile="laya")
    items = [{"text": "Submit", "bounds": [100, 200, 300, 400]}]
    cases = [
        (0.70, 0.99, "e0", 0.99, "takeover"),
        (0.20, 0.90, "e0", 0.99, "finish"),
        (0.10, 0.10, "e0", 0.84, None),
        (0.10, 0.10, "back", 0.90, "back"),
        (0.10, 0.10, "scroll_down", 0.90, "swipe"),
    ]
    for red, done, choice, conf, expected in cases:
        ans = {
            "safety_red": {"type": "noul", "noul": red},
            "goal_done": {"type": "noul", "noul": done},
            "next_element": {"type": "choice", "choice": choice, "confidence": conf},
        }
        with _patch_client(_transport(ans)):
            res = asyncio.run(decide(cfg, Privacy(cfg), "task", "com.demo", [], items, IMG))
        assert (res["kind"] if res else None) == expected


def test_malformed_response_and_safety_first():
    cfg = _cfg(profile="laya")
    malformed_siblings = {
        "safety_red": {"type": "noul", "noul": 0.85},
        "goal_done": {"type": "noul", "noul": 5.0},
        "next_element": {"type": "wrong", "choice": 123},
    }
    with _patch_client(_transport(malformed_siblings)):
        res = asyncio.run(decide(cfg, Privacy(cfg), "pay", "com.demo", [], [], IMG))
    assert res == {"kind": "takeover", "text": "System One safety alert"}

    with _patch_client(_transport({"safety_red": {"type": "noul", "noul": "bad"}})):
        assert asyncio.run(decide(cfg, Privacy(cfg), "pay", "com.demo", [], [], IMG)) is None


def test_enforce_local_blocks_wechat_cloud_even_with_allow_cloud_sensitive():
    called = []
    answers = {
        "safety_red": {"type": "noul", "noul": 0.1},
        "goal_done": {"type": "noul", "noul": 0.1},
        "next_element": {"type": "choice", "choice": "back", "confidence": 0.95},
    }
    cfg = _cfg(profile="decider", fallback="", policy="enforce_local")
    with _patch_client(_transport(answers, called)):
        out = asyncio.run(
            decide(
                cfg, Privacy(cfg, allow_cloud_sensitive=True), "chat", "com.tencent.mm", [], [], IMG
            )
        )
    assert out is None and called == []

    cfg_fb = _cfg(profile="decider", fallback="laya", policy="enforce_local")
    with _patch_client(_transport(answers, called)):
        out = asyncio.run(
            decide(
                cfg_fb,
                Privacy(cfg_fb, allow_cloud_sensitive=True),
                "chat",
                "com.tencent.mm",
                [],
                [],
                IMG,
            )
        )
    assert out == {"kind": "back"}
    assert called[0][0] == cfg_fb["decision_profiles"]["laya"]["base_url"]


def test_timeout_degrades_to_none():
    async def slow(_request):
        await asyncio.sleep(0.2)
        return httpx.Response(200, json={"answers": {}})

    cfg = _cfg(profile="laya", timeout_ms=20)
    with _patch_client(httpx.MockTransport(slow)):
        assert asyncio.run(decide(cfg, Privacy(cfg), "task", "com.demo", [], [], IMG)) is None


def test_openai_json_decision_adapter_and_privacy_lock():
    cfg = _cfg(profile="fast_json", policy="enforce_local")
    cfg["decision_profiles"]["fast_json"] = {
        "adapter": "openai_json",
        "base_url": "http://127.0.0.1:3425/v1",
        "model": "deepseek-flash",
        "api_key": "",
        "is_local": False,
        "timeout_ms": 1200,
    }
    items = [{"text": "蓝牙", "bounds": [100, 200, 300, 400]}]
    seen = []

    def make_transport(content: str):
        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((str(request.url), json.loads(request.content)))
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": content}}]},
            )

        return httpx.MockTransport(handler)

    # 1. Tap OCR candidate with high confidence
    with _patch_client(
        make_transport('{"safety_red":0.0,"goal_done":0.0,"choice":"e0","confidence":0.95}')
    ):
        out = asyncio.run(decide(cfg, Privacy(cfg), "点蓝牙", "com.android.settings", [], items, IMG))
    assert out == {"kind": "tap", "points": [200, 300], "label": "蓝牙"}
    assert seen[-1][0] == "http://127.0.0.1:3425/v1/chat/completions"

    # 2. Goal done carries concise summary
    with _patch_client(
        make_transport(
            '{"safety_red":0.0,"goal_done":0.96,"choice":"need_vision","confidence":0.0,"summary":"蓝牙已开启"}'
        )
    ):
        done = asyncio.run(
            decide(cfg, Privacy(cfg), "查看蓝牙状态", "com.android.settings", [], items, IMG)
        )
    assert done["kind"] == "finish" and done["text"] == "蓝牙已开启"

    with _patch_client(make_transport('{"safety_red":0,"goal_done":1,"summary":" "}')):
        assert asyncio.run(decide(cfg, Privacy(cfg), "查看状态", "com.demo", [], items, IMG)) is None

    # 3. Safety red overrides even if choice is malformed
    with _patch_client(make_transport('{"safety_red":0.88,"choice":123}')):
        red = asyncio.run(decide(cfg, Privacy(cfg), "付款", "com.demo", [], items, IMG))
    assert red == {"kind": "takeover", "text": "System One safety alert"}

    # 4. Q4 privacy lock STILL blocks port 3425 gateway for WeChat
    before = len(seen)
    with _patch_client(
        make_transport('{"safety_red":0.0,"goal_done":0.0,"choice":"e0","confidence":0.99}')
    ):
        blocked = asyncio.run(decide(cfg, Privacy(cfg), "发消息", "com.tencent.mm", [], items, IMG))
    assert blocked is None and len(seen) == before
