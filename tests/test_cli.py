import json
import sys

import pytest

from phonestream import cli


@pytest.mark.parametrize(
    "status,code", [("completed", 0), ("failed", 1), ("paused_takeover", 2), ("paused_confirm", 3)]
)
def test_json_status(monkeypatch, capsys, status, code):
    monkeypatch.setattr(sys, "argv", ["pstream", "run", "goal", "--json"])
    monkeypatch.setattr(cli, "execute", lambda **opts: {"status": status})
    assert cli.main() == code
    assert json.loads(capsys.readouterr().out) == {"status": status}


def test_invalid_json_args(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["pstream", "tap", "nope", "--json"])
    assert cli.main() == 1
    assert json.loads(capsys.readouterr().out)["status"] == "failed"
