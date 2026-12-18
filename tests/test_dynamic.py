import asyncio
import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from PIL import Image

from phonestream.config import load
from phonestream.core import store
from phonestream.core.actions import Controls
from phonestream.core.session import Session
from phonestream.models import client, decision
from phonestream.perception import ocr
from phonestream.router.dynamic import DynamicRouter
from phonestream.router.policy import Privacy


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "STATE", tmp_path)
    cfg = load(tmp_path / "empty")
    cfg["routing"].update(enabled=True, profiles=["one", "two"])
    for name in cfg["routing"]["profiles"]:
        cfg["profiles"][name] = dict(
            base_url=f"https://{name}.invalid/v1",
            api_key=name,
            adapter="generic_openai",
            fast_model="quick",
            strong_model="expert",
            is_local=False,
        )
    return cfg


def run(config, monkeypatch, handler, package="org.demo", **options):
    device = Mock()
    device.adb.serial = "mock"
    device.focus.return_value = package
    device.frame.return_value = Image.new("RGB", (100, 200))
    monkeypatch.setattr(ocr, "read", lambda _: [dict(text="example", bounds=[1, 2, 4, 8])])
    controls = Controls(device, config)
    controls.watcher.wait = Mock(return_value=(None, True))
    session = Session(store.new_id(), controls, config, dict(goal="inspect", **options))

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            monkeypatch.setattr(client, "_http_client", lambda: http)
            return await session.run()

    result = asyncio.run(exercise())
    device.backend.act.assert_not_called()
    return result


def models(*names):
    return httpx.Response(200, json={"data": [{"id": name} for name in names]})


def reply(action="finish"):
    content = json.dumps({"action": action, "text": "answer"})
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


@pytest.mark.parametrize("failure", [429, 503, "timeout", "disconnect"])
def test_independent_credentials_cache_and_cooldown(config, monkeypatch, failure):
    calls = []
    config["routing"]["timeout_ms"] = 200

    async def gateway(request):
        name = request.url.host.split(".")[0]
        assert request.headers["authorization"] == "Bearer " + name
        if request.method == "GET":
            assert not request.content and request.url.path == "/v1/models"
            calls.append("get " + name)
            return models("quick", "expert", "untrusted")
        assert request.url.path == "/v1/chat/completions"
        assert json.loads(request.content)["model"] == "quick"
        calls.append(name)
        if name == "one":
            if failure == "timeout":
                await asyncio.sleep(2)
                pytest.fail("deadline was not applied")
            if failure == "disconnect":
                raise httpx.ConnectError("offline")
            return httpx.Response(failure)
        return reply("wait" if calls.count(name) == 1 else "finish")

    result = run(config, monkeypatch, gateway)
    assert result["status"] == "completed"
    assert sorted(calls[:2]) == ["get one", "get two"]
    assert calls[2:] == ["one", "two", "two"]
    assert result["warnings"]
    first, second = result["step_timings"]
    assert first["profile"] == "two" and first["model"] == "quick"
    assert first["attempts"] == 2 and second["attempts"] == 1
    assert "Bearer" not in json.dumps(result) and ".invalid" not in json.dumps(result)


def test_discovery_only_intersects_configured_models(config, monkeypatch):
    def gateway(request):
        if request.method == "GET":
            return models("unknown") if request.url.host == "one.invalid" else models("expert")
        assert request.url.host == "two.invalid"
        assert json.loads(request.content)["model"] == "expert"
        return reply()

    result = run(config, monkeypatch, gateway)
    assert result["route_breakdown"]["vlm_strong"] == 1


@pytest.mark.parametrize("local_only", [True, False])
def test_privacy_before_discovery_and_decision(config, monkeypatch, local_only):
    config["routing"].update(local_only=local_only)
    config["profiles"]["two"].update(is_local=True, base_url="http://localhost:8080/v1")
    config["decision"]["profile"] = "openai_fast"
    ask = AsyncMock()
    monkeypatch.setattr(decision.SystemOneDecisionClient, "ask", ask)

    def gateway(request):
        assert request.url.host == "localhost"
        return httpx.Response(404) if request.method == "GET" else reply()

    result = run(
        config, monkeypatch, gateway, package="org.demo" if local_only else "com.tencent.mm"
    )
    assert result["status"] == "completed"
    ask.assert_not_awaited()


def test_no_eligible_candidate_fails_closed(config, monkeypatch):
    def forbidden(request):
        pytest.fail("No request allowed")

    assert run(config, monkeypatch, forbidden, package="")["status"] == "failed"
    config["routing"]["local_only"] = True
    assert run(config, monkeypatch, forbidden, profile="one")["status"] == "failed"


@pytest.mark.parametrize("pinned", [True, False])
def test_manual_or_disabled_never_discovers_or_switches(config, monkeypatch, pinned):
    config["routing"]["enabled"] = pinned
    config["general"]["default_profile"] = "two"
    calls = []

    def gateway(request):
        calls.append((request.method, request.url.host))
        return httpx.Response(429)

    result = run(config, monkeypatch, gateway, profile="two" if pinned else None)
    assert result["status"] == "failed"
    assert calls == [("POST", "two.invalid")]


@pytest.mark.parametrize("status", [401, 403, 429, "takeover"])
def test_budget_and_protected_stops(config, monkeypatch, status):
    config["routing"].update(discover=False, max_attempts=1 if status == 429 else 3)
    gateway = Mock(
        return_value=reply("takeover") if status == "takeover" else httpx.Response(status)
    )
    result = run(config, monkeypatch, gateway)
    assert result["status"] == ("paused_takeover" if status == "takeover" else "failed")
    gateway.assert_called_once()


def test_stalls_escalate_and_invalid_predictions_skip_fast_peers(config, monkeypatch):
    config["routing"].update(discover=False)
    calls = []

    def gateway(request):
        calls.append(json.loads(request.content)["model"])
        if len(calls) == 1:
            return reply("not-an-action")
        return reply("wait" if len(calls) < 4 else "finish")

    result = run(config, monkeypatch, gateway)
    assert result["status"] == "completed"
    assert calls == ["quick", "expert", "quick", "expert"]


def test_scoring_uses_latency_and_success_rate(config):
    config["routing"]["discover"] = False
    router = DynamicRouter(config, Privacy(config))
    predictor = AsyncMock(return_value={"kind": "finish", "text": "ok"})

    def choose():
        asyncio.run(router.predict("vlm_fast", predictor))
        return predictor.await_args.args[0]["api_key"]

    assert choose() == "one"
    router.health["one", "quick"].latency = 5
    assert choose() == "two"
    router.health["one", "quick"].latency = 1
    router.health["two", "quick"].latency = 0.8
    router.health["two", "quick"].failures = 3
    assert choose() == "one"


@pytest.mark.parametrize(
    "setting",
    [
        "profiles=[]",
        'profiles=["unknown"]',
        "max_attempts=0",
        "timeout_ms=-1",
        'local_only="false"',
        'profiles=["local","local"]',
    ],
)
def test_bad_config_is_rejected(tmp_path, setting):
    path = tmp_path / "config.toml"
    defaults = "" if setting.startswith("profiles") else 'profiles=["local"]\n'
    path.write_text("[routing]\nenabled=true\n" + defaults + setting)
    with pytest.raises(ValueError, match="routing"):
        load(path)


def test_invalid_output_does_not_retry_same_model_or_inject(config, monkeypatch):
    config["routing"].update(discover=False, profiles=["one"])
    config["profiles"]["one"]["strong_model"] = "quick"
    gateway = Mock(return_value=reply("bogus"))
    result = run(config, monkeypatch, gateway)
    assert result["status"] == "paused_takeover"
    gateway.assert_called_once()


def test_discovery_failure_no_post_or_credential_reuse(config, monkeypatch):
    def gateway(request):
        if request.url.host == "one.invalid":
            assert request.method == "GET"
            return httpx.Response(429)
        assert request.headers["authorization"] == "Bearer two"
        return models("quick") if request.method == "GET" else reply()

    result = run(config, monkeypatch, gateway)
    assert result["status"] == "completed"
    assert result["step_timings"][0]["profile"] == "two"


def test_privacy_rechecked_after_catalog_warmup(config):
    config["routing"]["discover"] = False
    privacy = Privacy(config)
    router = DynamicRouter(config, privacy)
    predict = AsyncMock(return_value={"kind": "finish", "text": "ok"})
    asyncio.run(router.predict("vlm_fast", predict))
    privacy.observe("com.tencent.mm")
    with pytest.raises(RuntimeError, match="No eligible"):
        asyncio.run(router.predict("vlm_fast", predict))
    predict.assert_awaited_once()


def test_extra_body_cannot_override_allowlist(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[routing]\nenabled=true\nprofiles=["local"]\n[profiles.local.extra_body]\nmodel="other"'
    )
    with pytest.raises(ValueError, match="extra_body"):
        load(path)


def test_real_loopback_failover_and_profile_auth(tmp_path):
    """Use real HTTP sockets without touching the user's profile or phone."""

    async def exercise():
        seen = []

        async def serve(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            request, *lines = head.decode().split("\r\n")
            headers = dict(line.lower().split(": ", 1) for line in lines if line)
            body = await reader.readexactly(int(headers.get("content-length", 0)))
            method, path, _ = request.split()
            seen.append((path, headers.get("authorization")))
            if method == "GET":
                response = models("vision")
            elif path.startswith("/a/"):
                response = httpx.Response(429)
            else:
                response = reply() if json.loads(body)["model"] == "vision" else httpx.Response(400)
            writer.write(
                f"HTTP/1.1 {response.status_code} Test\r\nConnection: close\r\n"
                f"Content-Length: {len(response.content)}\r\n\r\n".encode()
                + response.content
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            path = tmp_path / "config.toml"
            path.write_text(
                '[routing]\nenabled=true\nprofiles=["a","b"]\n'
                + "".join(
                    f'[profiles.{name}]\nbase_url="http://127.0.0.1:{port}/{name}/v1"\n'
                    f'api_key="{name}"\nadapter="generic_openai"\n'
                    'fast_model="vision"\nstrong_model="vision"\n'
                    for name in ("a", "b")
                )
            )
            cfg = load(path)
            router = DynamicRouter(cfg, Privacy(cfg))

            async def predict(profile, tier):
                return await client.predict(
                    profile, tier, "inspect", [], Image.new("RGB", (50, 100)), [], cfg["general"]
                )

            try:
                _, action = await router.predict("vlm_fast", predict)
                assert action == {"kind": "finish", "text": "answer"}
                assert sorted(seen[:2]) == [
                    ("/a/v1/models", "bearer a"),
                    ("/b/v1/models", "bearer b"),
                ]
                assert seen[2:] == [
                    ("/a/v1/chat/completions", "bearer a"),
                    ("/b/v1/chat/completions", "bearer b"),
                ]
            finally:
                await client._http_client().aclose()

    asyncio.run(exercise())
