"""Konfiguration — nur aus Umgebungsvariablen, keine Secrets im Code.

Pfade (feste Ablage, keine Suchlisten):

  REPORTING_DATA_ROOT        Mandantendaten, Standard ``/data``:
                               <root>/<tid>/tenant.json
                               <root>/<tid>/reporting_overrides.json
                               <root>/<tid>/drivers.json
                               <root>/<tid>/pexcom/current.json
  REPORTING_PIPELINE_OUTPUT  Ausgabe der Pipeline (``data/`` des Workers),
                             Standard ``/srv/pipeline-output``:
                               <out>/guv/<tid>/<entity>/<YYYY>_<MM>.json
                               <out>/validation/<tid>/<entity>.json
                               <out>/last_run/<tid>.json

Anmeldung:

  SCOPE_DB_PATH              SQLite mit user_scope und service_tokens
                             (Standard ``./scope.db``)
  AUDIT_LOG_DIR              Audit-Log (Standard ``./audit``)
  STATIC_TOKENS_ALLOWED      '1' = Service-Tokens zulassen (Standard '1')
  FORWARD_AUTH_TRUSTED       '1' = Remote-User vom Reverse-Proxy glauben
                             (Standard '0': nur einschalten, wenn der Proxy
                             den Header immer selbst setzt)
  FORWARD_AUTH_GROUP_PREFIX  Präfix der Mandantengruppe, nur fürs Protokoll
                             (Alias: AUTHELIA_GROUP_PREFIX)
  OIDC_ISSUER                Aussteller der Zugriffstoken, z. B.
                             ``https://auth.example.com``. Leer = OIDC aus.
  OIDC_INTERNAL_BASE         Derselbe Dienst intern erreichbar (Standard:
                             OIDC_ISSUER), damit die Prüfung nicht über das
                             öffentliche Netz läuft.
  MCP_PUBLIC_URL             Öffentliche MCP-URL, zeichengenau wie im
                             Connector eingetragen (Pflicht, wenn OIDC an ist).
  MCP_ALLOWED_HOSTS          Host-Header-Liste gegen DNS-Rebinding
                             (Standard nur localhost).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from reporting_store import InvalidId, Output, Tenants


@dataclass(frozen=True)
class Settings:
    data_root: Path
    pipeline_output: Path = Path("/srv/pipeline-output")
    scope_db_path: Path = Path("scope.db")
    audit_log_dir: Path = Path("audit")
    static_tokens_allowed: bool = True
    forward_auth_trusted: bool = False
    authelia_group_prefix: str = ""
    mcp_allowed_hosts: list[str] = field(default_factory=list)
    oidc_issuer: str = ""
    oidc_internal_base: str = ""
    public_url: str = ""

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer)

    # Pfade kommen aus reporting_store (eine Stelle für die Ablage, gemeinsam
    # mit Pipeline und API). Die Methoden hier liefern None, wenn eine Datei
    # fehlt oder eine ID nicht in einen Pfad darf.

    @property
    def tenants(self) -> Tenants:
        return Tenants(self.data_root, "flat")

    @property
    def output(self) -> Output:
        return Output(self.pipeline_output)

    @staticmethod
    def _existing(make) -> Path | None:
        try:
            p = make()
        except InvalidId:
            return None
        return p if p.is_file() else None

    def tenant_config_file(self, tenant_id: str, filename: str) -> Path | None:
        """``<data_root>/<tid>/<filename>``, oder None wenn es fehlt."""
        return self._existing(lambda: self.tenants.config_file(tenant_id, filename))

    def pexcom_file(self, tenant_id: str) -> Path | None:
        """Live-Daten der Personalplanung (``<tid>/pexcom/current.json``)."""
        return self._existing(lambda: self.tenants.pexcom_file(tenant_id))

    def guv_file(self, tenant_id: str, entity: str, year: int, month: int) -> Path | None:
        """Monatsdatei der Pipeline, oder None wenn die Periode fehlt."""
        return self._existing(lambda: self.output.guv_file(tenant_id, entity, year, month))

    def validation_file(self, tenant_id: str, entity: str) -> Path | None:
        """Personal je Kostenstelle (Kopie der reporting_validation.json)."""
        return self._existing(lambda: self.output.validation_file(tenant_id, entity))

    def last_run_file(self, tenant_id: str) -> Path | None:
        return self._existing(lambda: self.output.last_run_file(tenant_id))

    def list_guv_periods(self, tenant_id: str, entity: str) -> list[tuple[int, int]]:
        """Alle (Jahr, Monat), für die die Pipeline eine Datei geschrieben hat."""
        try:
            return self.output.periods(tenant_id, entity)
        except InvalidId:
            return []


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default) == "1"


def load_settings() -> Settings:
    """Liest die Umgebung; keine Seiteneffekte."""
    issuer = os.environ.get("OIDC_ISSUER", "").rstrip("/")
    public_url = os.environ.get("MCP_PUBLIC_URL", "").rstrip("/")
    if issuer and not public_url:
        raise RuntimeError("OIDC_ISSUER ist gesetzt, MCP_PUBLIC_URL fehlt")
    return Settings(
        data_root=Path(os.environ.get("REPORTING_DATA_ROOT", "/data")).resolve(),
        pipeline_output=Path(
            os.environ.get("REPORTING_PIPELINE_OUTPUT", "/srv/pipeline-output")
        ).resolve(),
        scope_db_path=Path(os.environ.get("SCOPE_DB_PATH", "./scope.db")).resolve(),
        audit_log_dir=Path(os.environ.get("AUDIT_LOG_DIR", "./audit")).resolve(),
        static_tokens_allowed=_flag("STATIC_TOKENS_ALLOWED", "1"),
        forward_auth_trusted=_flag("FORWARD_AUTH_TRUSTED", "0"),
        authelia_group_prefix=os.environ.get(
            "FORWARD_AUTH_GROUP_PREFIX", os.environ.get("AUTHELIA_GROUP_PREFIX", "")
        ),
        mcp_allowed_hosts=[
            h.strip()
            for h in os.environ.get("MCP_ALLOWED_HOSTS", "127.0.0.1:*,localhost:*,[::1]:*").split(
                ","
            )
            if h.strip()
        ],
        oidc_issuer=issuer,
        oidc_internal_base=os.environ.get("OIDC_INTERNAL_BASE", issuer).rstrip("/"),
        public_url=public_url,
    )
