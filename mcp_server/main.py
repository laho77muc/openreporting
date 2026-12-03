"""HTTP MCP server entrypoint.

Architecture:
  Starlette/ASGI middleware  →  AuthContext (ContextVar)  →  FastMCP tools

Tools never see raw headers — they read the AuthContext from a ContextVar
populated by the auth middleware. This keeps tool signatures clean and
makes scope checks uniform.

Run locally:
    REPORTING_DATA_ROOT=examples REPORTING_PIPELINE_OUTPUT=data \\
    SCOPE_DB_PATH=./scope.db \\
    AUDIT_LOG_DIR=./audit \\
    python -m mcp_server.main

Then hit (replace <TOKEN> with the value printed by scripts/bootstrap_scope_db.py):
    curl -H 'Authorization: Bearer <TOKEN>' http://localhost:8000/mcp/

The MCP SDK serves at `/mcp/` (streamable HTTP) by default.
"""

from __future__ import annotations

import json
import logging
import time
from contextvars import ContextVar

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp  # type-only re-export for AuthMiddleware ctor

from .adapter.tenant_context import TenantContextError
from .audit import AuditLogger
from .auth import (
    METADATA_PFADE,
    AuthContext,
    AuthError,
    TenantChoiceError,
    geschuetzte_ressource,
    metadata_url,
    pruefe_oidc_kette,
    resolve_scope,
)
from .config import Settings, load_settings
from .tools.bilanz import get_bilanz as tool_get_bilanz
from .tools.bwa import BWAError
from .tools.bwa import get_bwa as tool_get_bwa
from .tools.cashflow import get_cashflow as tool_get_cashflow
from .tools.compare_plan_actual import compare_plan_actual as tool_compare_plan_actual
from .tools.drivers import get_drivers as tool_get_drivers
from .tools.ilv_matrix import get_ilv_matrix as tool_get_ilv_matrix
from .tools.konto_detail import get_konto_detail as tool_get_konto_detail
from .tools.kostenstellen import list_kostenstellen as tool_list_kostenstellen
from .tools.personalplanung import get_personalplanung as tool_get_personalplanung
from .tools.search_konten import search_konten as tool_search_konten
from .tools.tenant_context import get_tenant_context as tool_get_tenant_context

log = logging.getLogger("reporting-mcp")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

# ContextVar set by auth middleware before each tool call.
_auth_ctx: ContextVar[AuthContext | None] = ContextVar("auth_ctx", default=None)


def current_auth() -> AuthContext:
    """Read the per-request AuthContext. Raises if no auth is set
    (should never happen — middleware rejects unauth'd requests before
    tools run)."""
    auth = _auth_ctx.get()
    if auth is None:
        raise RuntimeError(
            "AuthContext missing — tool was invoked without passing the "
            "auth middleware. This is a configuration bug."
        )
    return auth


class AuthMiddleware(BaseHTTPMiddleware):
    """Extract identity from request headers, populate _auth_ctx, audit-log."""

    def __init__(self, app: ASGIApp, settings: Settings, audit: AuditLogger) -> None:
        super().__init__(app)
        self.settings = settings
        self.audit = audit

    async def dispatch(self, request: Request, call_next):
        # Skip auth for health checks and SDK metadata endpoints.
        if request.url.path in ("/healthz", "/health"):
            return JSONResponse({"status": "ok"})
        # Tiefer Check: prueft zusaetzlich, ob die OIDC-Kette noch traegt.
        # `/healthz` bleibt flach und schnell — hier haengt der Container-
        # Healthcheck dran, der bei einem Bruch auf `unhealthy` gehen soll.
        if request.url.path == "/readyz":
            heil, befund = pruefe_oidc_kette(self.settings)
            return JSONResponse(
                {"status": "ok" if heil else "degraded", "oidc": befund},
                status_code=200 if heil else 503,
            )
        # Die Metadaten müssen OHNE Anmeldung lesbar sein — sie sind ja gerade
        # die Auskunft darüber, wo man sich anmeldet.
        if request.url.path in METADATA_PFADE:
            if not self.settings.oidc_enabled:
                return JSONResponse({"error": "OIDC nicht konfiguriert"}, status_code=404)
            return JSONResponse(geschuetzte_ressource(self.settings))

        start = time.monotonic()
        try:
            auth = resolve_scope(request, self.settings)
        except AuthError as exc:
            self.audit.record(
                auth=None,
                tool="<auth>",
                args={"path": request.url.path},
                status=exc.status_code,
                reason=str(exc),
                latency_ms=(time.monotonic() - start) * 1000,
            )
            antwort = JSONResponse({"error": str(exc)}, status_code=exc.status_code)
            if exc.status_code == 401 and self.settings.oidc_enabled:
                # Ohne diesen Header findet Claude den Anmeldedienst nicht.
                # Er MUSS auf einem 401 stehen — auf einer 200er-Antwort wird
                # er ignoriert.
                antwort.headers["WWW-Authenticate"] = (
                    f'Bearer resource_metadata="{metadata_url(self.settings)}"'
                )
            return antwort

        token = _auth_ctx.set(auth)
        try:
            response = await call_next(request)
            return response
        finally:
            _auth_ctx.reset(token)


def build_mcp_server(settings: Settings, audit: AuditLogger) -> FastMCP:
    """Construct the FastMCP server and register tools.

    Audit logging happens inside each tool wrapper (so we capture args + status).
    The middleware audits auth failures separately.
    """
    # MCP SDK schützt by-default gegen DNS-Rebinding, indem es Host-Header
    # auf eine Whitelist prüft. Default ist nur localhost. Für prod (hinter
    # einem Reverse-Proxy) müssen wir die erlaubten Hosts
    # explizit setzen — sonst 421 Misdirected Request.
    mcp = FastMCP(
        name="reporting-mcp",
        instructions=(
            "Tenant Financial Reporting MCP server. Call get_tenant_context "
            "first; it returns entities, conventions, heuristics, and your "
            "scope. Stay within scope.entities_allowed and "
            "scope.tools_allowed. If a tool returns 403, explain the scope "
            "limit to the user instead of guessing values. Some users may see "
            "several tenants: then get_tenant_context without arguments lists "
            "them, and every tool takes `tenant` to choose one. Ask the user "
            "which tenant they mean if it is not clear."
        ),
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.mcp_allowed_hosts,
        ),
    )

    def _wrap_audit(tool_name: str, fn, args: dict):
        """Common tool wrapper: Mandant wählen, scope check, audit log, error translation.

        `args["tenant"]` wählt bei mehreren freigegebenen Mandanten einen aus
        (AuthContext.for_tenant prüft ihn gegen die Freigaben) und geht nicht
        an die Tool-Funktion weiter.
        """
        auth = current_auth()
        args = dict(args)
        tenant = args.pop("tenant", None)
        start = time.monotonic()
        status = 200
        reason: str | None = None
        try:
            try:
                auth = auth.for_tenant(tenant)
            except TenantChoiceError as exc:
                status = exc.status_code
                reason = "tenant_choice"
                raise RuntimeError(str(exc)) from exc
            if not auth.scope.tool_allowed(tool_name):
                status = 403
                reason = "tool_not_in_scope"
                raise PermissionError(f"{tool_name} not allowed for your scope")
            return fn(settings, auth, **args) if args is not None else fn(settings, auth)
        except BWAError as exc:
            status = exc.status
            reason = "tool_error"
            raise RuntimeError(str(exc)) from exc
        except TenantContextError as exc:
            status = 500
            reason = "adapter_error"
            log.exception("%s adapter failure", tool_name)
            raise RuntimeError(str(exc)) from exc
        finally:
            audit.record(
                auth=auth,
                tool=tool_name,
                args={**args, **({"tenant": tenant} if tenant else {})},
                status=status,
                reason=reason,
                latency_ms=(time.monotonic() - start) * 1000,
            )

    @mcp.tool(name="get_tenant_context")
    def get_tenant_context(tenant: str | None = None) -> dict:
        """Return the tenant's structured config + heuristics + your scope.

        Always call this first in a session. Returns the TenantContext
        schema (v1) wrapped in a `{_context, data}` envelope.

        Args:
          tenant: nur nötig, wenn du mehrere Mandanten sehen darfst. Ohne
                  Angabe kommt dann die Liste deiner Mandanten zurück.
        """
        auth = current_auth()
        if tenant is None and len(auth.tenants) > 1:
            return _tenant_overview(auth)
        return _wrap_audit("get_tenant_context", tool_get_tenant_context, {"tenant": tenant})

    def _tenant_overview(auth: AuthContext) -> dict:
        """Mandanten einer Person mit mehreren Freigaben (ohne Fachdaten)."""
        tenants = []
        for s in auth.scopes:
            name = s.tenant_id
            path = settings.tenant_config_file(s.tenant_id, "tenant.json")
            if path is not None:
                try:
                    name = json.loads(path.read_text(encoding="utf-8")).get("company_name") or name
                except (OSError, json.JSONDecodeError):
                    pass
            tenants.append({"tenant_id": s.tenant_id, "company_name": name})
        audit.record(
            auth=auth, tool="get_tenant_context", args={}, status=200, reason="tenant_overview"
        )
        return {
            "_context": {
                "principal": auth.scope.principal,
                "warnings": [],
            },
            "data": {
                "tenants_available": tenants,
                "hint": "Mehrere Mandanten freigegeben. get_tenant_context(tenant=…) "
                "und alle anderen Tools mit `tenant` aufrufen.",
            },
        }

    @mcp.tool(name="get_bwa")
    def get_bwa(
        entity: str,
        period: str,
        mode: str = "ist",
        with_accounts: bool = False,
        tenant: str | None = None,
    ) -> dict:
        """Return BWA (P&L) for an entity and period.

        Args:
          entity: entity id (e.g. "ZEN", "PGH") or "consolidated" (→ GRP).
          period: "YYYY-MM" for a single month, or "YYYY" for YTD.
          mode:   "ist" (default), "plan", or "fc" (forecast).
          with_accounts: if true, add `accounts_by_position` — per position the
                  contributing SuSa/DATEV Kontonummern (konto, name, amount_eur,
                  sortiert nach Betrag). Nutze das für Drilldown in DATEV oder
                  für den Austausch mit dem Steuerberater. Nur für ist/fc (Plan
                  hat keine Konten-Aufschlüsselung).

        Returns positions grouped by category (revenue, ilv_revenue, opex,
        personnel, depreciation, ilv_expense, financial, ...), plus summary
        (EBT, EBITDA, total_ertraege, total_aufwendungen). Sign convention:
        EBT-positive (Erlöse +, Aufwand −).
        """
        return _wrap_audit(
            "get_bwa",
            tool_get_bwa,
            {
                "tenant": tenant,
                "entity": entity,
                "period": period,
                "mode": mode,
                "with_accounts": with_accounts,
            },
        )

    @mcp.tool(name="get_bilanz")
    def get_bilanz(entity: str, period: str, tenant: str | None = None) -> dict:
        """Return Balance Sheet for an entity, point-in-time.

        Args:
          entity: entity id or "consolidated"/"GRP".
          period: "YYYY-MM" (stock at end of that month) or "YYYY" (stock at
                  end of the latest IST month of that year).

        Returns aktiva/passiva position-by-position with totals, the YTD
        running result (lfd. Jahresergebnis), and the Bilanz-Differenz
        watchdog. `watchdog_status` is "ok" or "drift" — when "drift",
        the diff and likely causes are in `warnings`.
        """
        return _wrap_audit(
            "get_bilanz", tool_get_bilanz, {"tenant": tenant, "entity": entity, "period": period}
        )

    @mcp.tool(name="get_cashflow")
    def get_cashflow(entity: str, period: str, tenant: str | None = None) -> dict:
        """Return indirect cashflow (YTD scope) for an entity.

        Args:
          entity: entity id or "consolidated"/"GRP".
          period: "YYYY" (recommended) or "YYYY-MM" (YTD through that month).

        Returns operativ/investitions/finanzierungs CF + total, plus the
        actual ΔLiquidität and a drift watchdog. v1 supports only YTD-scope;
        for single-month deltas, subtract consecutive YTDs client-side.
        """
        return _wrap_audit(
            "get_cashflow",
            tool_get_cashflow,
            {"tenant": tenant, "entity": entity, "period": period},
        )

    @mcp.tool(name="get_konto_detail")
    def get_konto_detail(
        entity: str, konto: str, period: str, with_kst: bool = False, tenant: str | None = None
    ) -> dict:
        """Saldo + Monatsbewegung für ein Konto in einer Entity.

        Args:
          entity:   entity id (consolidated/GRP nicht unterstützt — KSt-Detail
                    ist Entity-lokal).
          konto:    Konto-Nr; bare main ("4400") matched alle SKR03 Sub-Konten,
                    spezifisch ("4400 00") nur das Sub.
          period:   "YYYY-MM" (eine Periode) oder "YYYY" (YTD mit Per-Monat-Aufschlüsselung).
          with_kst: bei Personalkonten (6000-6199) personal_by_kst beilegen.

        Returns by_subaccount Aggregat + per_month Verlauf.
        """
        return _wrap_audit(
            "get_konto_detail",
            tool_get_konto_detail,
            {
                "tenant": tenant,
                "entity": entity,
                "konto": konto,
                "period": period,
                "with_kst": with_kst,
            },
        )

    @mcp.tool(name="search_konten")
    def search_konten(
        q: str, entity: str | None = None, period: str | None = None, tenant: str | None = None
    ) -> dict:
        """Volltext-Suche über Konto-Nummern + -Namen.

        Args:
          q:      Suchstring, case-insensitive, matched nr ODER Name.
          entity: optional — wenn weggelassen, durchsucht alle Entities im Scope.
          period: optional — "YYYY-MM" oder "YYYY"; default: aktuellstes Jahr je Entity.

        Returns nach |amount| absteigend sortierte Matches mit
        amount_eur und last_period_with_value.
        """
        return _wrap_audit(
            "search_konten",
            tool_search_konten,
            {"tenant": tenant, "q": q, "entity": entity, "period": period},
        )

    @mcp.tool(name="get_ilv_matrix")
    def get_ilv_matrix(period: str, tenant: str | None = None) -> dict:
        """Intercompany-Matrix mit Symmetrie-Check für den Konzern.

        Args:
          period: "YYYY-MM" oder "YYYY" (YTD).

        Returns pro ILV-Säule (Verwaltung/Software/Bes.Leistungen) die Erlöse am
        Holding vs. Aufwand pro Tochter, plus symmetrie_diff_eur und Status.
        Voraussetzung: consolidated_allowed im Scope.
        """
        return _wrap_audit(
            "get_ilv_matrix", tool_get_ilv_matrix, {"tenant": tenant, "period": period}
        )

    @mcp.tool(name="list_kostenstellen")
    def list_kostenstellen(
        entity: str, period: str | None = None, tenant: str | None = None
    ) -> dict:
        """Kostenstellen-Definitionen + Personal-Salden je KSt/Periode.

        Args:
          entity: entity id (consolidated/GRP nicht unterstützt).
          period: optional — "YYYY-MM" oder "YYYY" (default: alle verfügbaren Monate).

        Returns Definitionen aus tenant.json + personal_by_kst aus
        reporting_validation.json (best effort).
        """
        return _wrap_audit(
            "list_kostenstellen",
            tool_list_kostenstellen,
            {"tenant": tenant, "entity": entity, "period": period},
        )

    @mcp.tool(name="get_drivers")
    def get_drivers(
        period: str | None = None,
        entity: str | None = None,
        driver: str | None = None,
        tenant: str | None = None,
    ) -> dict:
        """Treiber-Werte (z.B. SVE = Standardverwaltungseinheiten).

        Args:
          period: optional — "YYYY-MM" oder "YYYY".
          entity: optional — Entity-Filter (scope-eingeschränkt).
          driver: optional — Driver-ID-Filter (default: alle in drivers.json).

        Returns actual + plan + forecast Values per Entity, gefiltert.
        """
        return _wrap_audit(
            "get_drivers",
            tool_get_drivers,
            {"tenant": tenant, "period": period, "entity": entity, "driver": driver},
        )

    @mcp.tool(name="get_personalplanung")
    def get_personalplanung(
        entity: str | None = None, period: str | None = None, tenant: str | None = None
    ) -> dict:
        """Personalplanung aus Pexcom: Mitarbeiter mit Gehalt und Monatskosten.

        Braucht eine eigene Freischaltung; ohne sie antwortet das Tool mit 403.

        Args:
          entity: optional — Entity-ID; weggelassen = alle Entities im Scope.
          period: optional — "YYYY-MM" oder "YYYY" (alle zwölf Monate);
                  default: laufendes Jahr.

        Returns `months` (Köpfe, FTE, Gehalt, Lohnnebenkosten, Summe, auch je
        Entity) und `employees` (Einträge im Zeitraum). Das sind Planwerte, nicht
        die gebuchten Personalkosten — die stehen in get_bwa. Lohnnebenkosten sind
        pauschal über `lnk_rate`, und ein Eintrag zählt in jedem berührten Monat
        voll. Szenario-Einträge sind enthalten und separat ausgewiesen.
        """
        return _wrap_audit(
            "get_personalplanung",
            tool_get_personalplanung,
            {"tenant": tenant, "entity": entity, "period": period},
        )

    @mcp.tool(name="compare_plan_actual")
    def compare_plan_actual(
        entity: str, period: str, vs: str = "plan", tenant: str | None = None
    ) -> dict:
        """Diff IST vs Plan/FC, position-by-position, sign-aware.

        Args:
          entity: entity id oder "consolidated"/"GRP".
          period: "YYYY-MM" (Monat) oder "YYYY" (YTD).
          vs:     "plan" (default) oder "fc".

        Returns summary_diff (EBT/EBITDA/Erträge/Aufwendungen) +
        positions_diff (Δ je Position). diff_eur > 0 = IST besser.
        """
        return _wrap_audit(
            "compare_plan_actual",
            tool_compare_plan_actual,
            {"tenant": tenant, "entity": entity, "period": period, "vs": vs},
        )

    return mcp


def build_app() -> Starlette:
    """Compose the full ASGI app: auth middleware + FastMCP streamable HTTP."""
    settings = load_settings()
    audit = AuditLogger(log_dir=settings.audit_log_dir)
    mcp = build_mcp_server(settings, audit)

    # FastMCP exposes a Starlette sub-app at /mcp via streamable_http_app().
    mcp_app = mcp.streamable_http_app()

    # /healthz is intercepted by AuthMiddleware before reaching any route, so
    # no Route entry is needed; we only mount the FastMCP routes here.
    app = Starlette(
        debug=False,
        routes=mcp_app.routes,
        lifespan=mcp_app.router.lifespan_context,
    )
    app.add_middleware(AuthMiddleware, settings=settings, audit=audit)

    log.info(
        "reporting-mcp ready — data_root=%s scope_db=%s",
        settings.data_root,
        settings.scope_db_path,
    )
    return app


# `uvicorn mcp_server.main:app` factory pattern
app = build_app()


def main() -> None:
    import uvicorn

    uvicorn.run("mcp_server.main:app", host="0.0.0.0", port=8000, factory=False)


if __name__ == "__main__":
    main()
