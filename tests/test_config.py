import pytest

from phonestream.config import load, local
from phonestream.transport import server


def test_discovery(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".omlx").mkdir()
    (tmp_path / ".omlx/settings.json").write_text(
        '{"server":{"port":8123},"auth":{"api_key":"test"}}'
    )
    config = tmp_path / "config.toml"
    assert load(config)["profiles"]["local"]["api_key"] == "test"
    config.write_text('[profiles.local]\nbase_url="https://example.org"')
    profile = load(config)["profiles"]["local"]
    assert not local(profile) and not profile["api_key"]
    config.write_text('[privacy]\nsensitive_app_policy="typo"')
    with pytest.raises(ValueError):
        load(config)


def test_corrupt_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "JAR", tmp_path / "jar")
    server.JAR.write_bytes(b"bad")
    assert not server.cached()


def test_spec_toml_matches_decision_defaults(tmp_path):
    import tomllib
    from pathlib import Path

    spec = (Path(__file__).parents[1] / "docs/SPEC.md").read_text("utf8")
    example = tomllib.loads(spec.split("```toml")[1].split("```")[0])
    assert example["decision"] == load(tmp_path / "empty")["decision"]
    assert example["profiles"]["magpie_gemini"]["is_local"] is False
