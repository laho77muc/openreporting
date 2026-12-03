"""OIDC-Pfad im Reporting: Zugriffstoken von Authelia statt Service-Token.

Der Server ist mandanten-blind — bisher entschied ein weitergereichter Token
darueber, WESSEN Zahlen jemand sieht. Ueber OIDC entscheidet die angemeldete
Person ueber ihren Eintrag in `user_scope`. Diese Tests halten fest, dass der
alte Weg unberuehrt bleibt und der neue fail-closed ist.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_server import auth as auth_mod  # noqa: E402
from mcp_server.config import Settings  # noqa: E402

SET = Settings(
    data_root=Path("/nonexistent"),
    pipeline_output=None,
    scope_db_path=Path("/tmp/rep-scope.db"),
    audit_log_dir=Path("/tmp/rep-audit"),
    static_tokens_allowed=True,
    forward_auth_trusted=True,
    authelia_group_prefix="tenant-",
    mcp_allowed_hosts=["*"],
    oidc_issuer="https://auth.example",
    oidc_internal_base="http://authelia:9091",
    public_url="https://reporting-mcp.example/mcp",
)

JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.signatur"


class _Req:
    def __init__(self, **headers):
        self.headers = {k.lower(): v for k, v in headers.items()}


@pytest.fixture(autouse=True)
def _cache_leeren():
    auth_mod._OIDC_CACHE.clear()
    yield
    auth_mod._OIDC_CACHE.clear()


def _userinfo(monkeypatch, status, daten=None):
    class _A:
        status_code = status

        def json(self):
            return daten or {}

    import httpx

    monkeypatch.setattr(httpx, "get", lambda *a, **k: _A())


def test_gueltiges_token_wird_zum_benutzer(monkeypatch):
    _userinfo(monkeypatch, 200, {"preferred_username": "anna.muster"})
    assert auth_mod._oidc_benutzer(JWT, SET) == "anna.muster"


def test_abgelehntes_token_gibt_none(monkeypatch):
    _userinfo(monkeypatch, 401)
    assert auth_mod._oidc_benutzer(JWT, SET) is None


def test_authelia_nicht_erreichbar_faellt_zu(monkeypatch):
    import httpx

    def _kaputt(*a, **k):
        raise httpx.ConnectError("weg")

    monkeypatch.setattr(httpx, "get", _kaputt)
    assert auth_mod._oidc_benutzer(JWT, SET) is None


def test_ergebnis_wird_gecacht(monkeypatch):
    rufe = {"n": 0}

    class _A:
        status_code = 200

        def json(self):
            return {"preferred_username": "philip.guehlke"}

    import httpx

    def _zaehl(*a, **k):
        rufe["n"] += 1
        return _A()

    monkeypatch.setattr(httpx, "get", _zaehl)
    for _ in range(5):
        auth_mod._oidc_benutzer(JWT, SET)
    assert rufe["n"] == 1


def test_service_token_geht_nicht_in_den_oidc_pfad(monkeypatch):
    """Die Bestandstoken sind urlsafe und enthalten keinen Punkt."""
    import httpx

    def _darf_nicht(*a, **k):
        raise AssertionError("userinfo wurde fuer ein Service-Token gerufen")

    monkeypatch.setattr(httpx, "get", _darf_nicht)
    req = _Req(authorization="Bearer " + "a" * 43)
    with pytest.raises(auth_mod.AuthError):
        auth_mod.resolve_scope(req, SET)


def test_metadaten_passen_zur_connector_url():
    d = auth_mod.geschuetzte_ressource(SET)
    assert d["resource"] == "https://reporting-mcp.example/mcp"
    assert d["authorization_servers"] == ["https://auth.example"]
    assert auth_mod.metadata_url(SET).endswith("/.well-known/oauth-protected-resource")
