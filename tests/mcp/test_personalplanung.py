"""get_personalplanung gegen synthetische Pexcom-Daten, plus Freischalt-Regel."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mcp_server.auth import AuthContext
from mcp_server.config import Settings
from mcp_server.scope_db import Scope
from mcp_server.tools.bwa import BWAError
from mcp_server.tools.personalplanung import get_personalplanung

STAFF = [
    {
        "id": "AA",
        "name": "Anna",
        "entity": "ZEN",
        "start_date": "2026-01-15",
        "end_date": "2026-02-10",
        "fte": 0.5,
        "base_salary_k": 60.0,
        "bonus_k": 12.0,
        "allocation": {"GAD": 1.0},
        "is_scenario": False,
    },
    {
        "id": "BB",
        "name": "Ben",
        "entity": "PGH",
        "start_date": "2026-02-01",
        "end_date": None,
        "fte": 1.0,
        "base_salary_k": 48.0,
        "bonus_k": 0.0,
        "allocation": {"OBJ": 1.0},
        "is_scenario": True,
    },
]


def _settings(tmp_path: Path, write: bool = True) -> Settings:
    if write:
        target = tmp_path / "acme" / "pexcom" / "current.json"
        target.parent.mkdir(parents=True)
        target.write_text(json.dumps({"meta": {"lnk_rate": 0.2}, "staff": STAFF}))
    return Settings(
        data_root=tmp_path,
        pipeline_output=None,
        scope_db_path=tmp_path / "scope.db",
        audit_log_dir=tmp_path / "audit",
        static_tokens_allowed=True,
        forward_auth_trusted=True,
        authelia_group_prefix="",
        mcp_allowed_hosts=[],
        oidc_issuer="https://auth.example",
        oidc_internal_base="http://authelia:9091",
        public_url="https://reporting-mcp.example/mcp",
    )


def _auth(entities: list[str] | str = "*", consolidated: bool = True) -> AuthContext:
    scope = Scope(
        tenant_id="acme",
        entities=entities,
        tools=["get_personalplanung"],
        consolidated=consolidated,
        periods="all",
        principal="token:test",
    )
    return AuthContext(scope=scope, remote_user=None, remote_groups=[], auth_method="bearer")


def test_monatszeile_rechnet_wie_pexcom(tmp_path):
    data = get_personalplanung(_settings(tmp_path), _auth(), period="2026-02")["data"]
    row = data["months"][0]
    # Anna (60+12)×0,5÷12 = 3.000; Ben 48÷12 = 4.000; Anna zählt voll trotz Austritt am 10.02.
    assert row["salary_eur"] == 7000.0
    assert row["lnk_eur"] == 1400.0
    assert row["total_eur"] == 8400.0
    assert row["headcount"] == 2
    assert row["fte"] == 1.5
    assert row["davon_szenario_total_eur"] == 4800.0
    assert row["by_entity"]["ZEN"]["total_eur"] == 3600.0
    assert [e["name"] for e in data["employees"]] == ["Anna", "Ben"]


def test_jahr_liefert_zwoelf_monate_und_filtert_mitarbeiter_nach_zeitraum(tmp_path):
    settings = _settings(tmp_path)
    data = get_personalplanung(settings, _auth(), period="2026")["data"]
    assert len(data["months"]) == 12
    assert data["months"][0]["headcount"] == 1
    assert data["months"][2]["by_entity"].keys() == {"PGH"}
    assert get_personalplanung(settings, _auth(), period="2025")["data"]["employees"] == []


def test_entity_scope_grenzt_ein(tmp_path):
    settings = _settings(tmp_path)
    data = get_personalplanung(settings, _auth(entities=["PGH"]), period="2026-02")["data"]
    assert [e["name"] for e in data["employees"]] == ["Ben"]
    assert data["months"][0]["by_entity"].keys() == {"PGH"}
    with pytest.raises(BWAError) as exc:
        get_personalplanung(settings, _auth(entities=["PGH"]), entity="ZEN", period="2026-02")
    assert exc.value.status == 403


def test_konzernsicht_braucht_consolidated(tmp_path):
    with pytest.raises(BWAError) as exc:
        get_personalplanung(
            _settings(tmp_path),
            _auth(consolidated=False),
            entity="consolidated",
            period="2026-02",
        )
    assert exc.value.status == 403


def test_ohne_pexcom_kein_rueckgriff_auf_snapshot(tmp_path):
    settings = _settings(tmp_path, write=False)
    snapshot = tmp_path / "acme" / "staff.json"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text(json.dumps({"staff": STAFF}))
    result = get_personalplanung(settings, _auth(), period="2026-02")
    assert result["data"]["employees"] == []
    assert result["_context"]["warnings"]


@pytest.mark.parametrize(
    ("tools", "erlaubt_sensibel", "erlaubt_normal"),
    [
        ("*", False, True),
        (["get_bwa"], False, True),
        (["get_personalplanung"], True, False),
        (["*", "get_personalplanung"], True, True),
    ],
)
def test_sensibles_tool_nur_mit_ausdruecklicher_freigabe(tools, erlaubt_sensibel, erlaubt_normal):
    scope = Scope(
        tenant_id="acme",
        entities="*",
        tools=tools,
        consolidated=True,
        periods="all",
        principal="token:test",
    )
    assert scope.tool_allowed("get_personalplanung") is erlaubt_sensibel
    assert scope.tool_allowed("get_bwa") is erlaubt_normal
