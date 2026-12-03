"""Tests für pipeline.outputs: verwaiste Monatsdateien und Zeitstempel."""

from __future__ import annotations

import json

from pipeline.outputs import prune_period_files, write_last_run


def test_prune_removes_only_unknown_periods(tmp_path):
    for name in ("2024_04.json", "2024_05.json", "2024_06.json", "notes.json", "2024_05.txt"):
        (tmp_path / name).write_text("{}")
    removed = prune_period_files(tmp_path, ["2024-04", "2024-06"])
    assert removed == ["2024_05.json"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "2024_04.json",
        "2024_05.txt",
        "2024_06.json",
        "notes.json",
    ]


def test_prune_missing_folder_is_noop(tmp_path):
    assert prune_period_files(tmp_path / "fehlt", ["2024-01"]) == []


def test_write_last_run(tmp_path):
    path = write_last_run(tmp_path, "demo-gmbh", ["DEMO"])
    data = json.loads(path.read_text())
    assert path == tmp_path / "last_run" / "demo-gmbh.json"
    assert data["tenant_id"] == "demo-gmbh"
    assert data["entities"] == ["DEMO"]
    assert data["finished_at"].endswith("+00:00")


def test_copy_validation(tmp_path):
    from pipeline.outputs import copy_validation

    src = tmp_path / "srv" / "reporting_validation.json"
    assert copy_validation(tmp_path / "data", "acme", "HOL", src) is None
    src.parent.mkdir()
    src.write_text('{"personal_by_kst": {}}')
    target = copy_validation(tmp_path / "data", "acme", "HOL", src)
    assert target == tmp_path / "data" / "validation" / "acme" / "HOL.json"
    assert target.read_text() == '{"personal_by_kst": {}}'
