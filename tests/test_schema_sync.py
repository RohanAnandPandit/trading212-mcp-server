"""Exercise snapshot updates without fetching the public schema."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / ".agents/skills/trading212-api-sync/scripts/sync_api_schema.py"
)


@pytest.mark.parametrize(
    "path_kind", ["relative", "relative-outside", "absolute-outside"]
)
def test_update_snapshot_path(path_kind, tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("sync_api_schema", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    monkeypatch.setattr(module, "REPOSITORY_ROOT", repo)
    snapshot_arg = {
        "relative": "api.json",
        "relative-outside": "../api.json",
        "absolute-outside": str(tmp_path / "api.json"),
    }[path_kind]
    snapshot = Path(snapshot_arg).resolve()
    snapshot.write_text('{"openapi": "3.0.0"}\n')
    live = {"openapi": "3.1.0"}
    monkeypatch.setattr(module, "fetch_schema", lambda: live)
    monkeypatch.setattr(
        sys, "argv", [str(SCRIPT), "--update", "--snapshot", snapshot_arg]
    )

    assert module.main() == 0
    assert json.loads(snapshot.read_text()) == live
    assert f"Updated {snapshot}" in capsys.readouterr().out
