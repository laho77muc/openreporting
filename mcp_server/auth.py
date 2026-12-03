"""Auth resolution — produces a Scope object from request headers.

Two paths, evaluated in order:

  1. Bearer token (Authorization: Bearer <token>)
     SHA256-hashed and looked up in `service_tokens`. Intended for
     service accounts (cron jobs, tests, CI). Static_tokens_allowed=False
     disables this path entirely (defensive).

  2. Forward-Auth (Remote-User + Remote-Groups headers, set by Caddy
     after Authelia validates the session). Username from Remote-User is
     looked up in `user_scope`. Remote-Groups is currently audit-only;
     the scope DB is the authoritative source.

If neither path produces a scope, the request is rejected with 401.

This module never trusts client-set X-Tenant-Id, X-Entity-Id, or similar.
The Scope.tenant_id is the only acceptable source of tenant identity for
downstream operations.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace

from starlette.requests import Request

from .config import Settings
from .scope_db import Scope, connect, lookup_token, lookup_user_scopes


class AuthError(Exception):
    """Raised when no valid identity / scope can be resolved.

    `status_code` lets the caller emit a proper HTTP response (401/403).
    """

    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.status_code = status_code


class TenantChoiceError(Exception):
    """Mandant fehlt bei mehreren Freigaben oder ist nicht freigegeben."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class AuthContext:
    """Resolved per-request auth state, available to tools via ContextVar.

    `scope` ist der wirksame Scope eines Aufrufs. `scopes` hält alle Mandanten,
    die die Person sehen darf (leer = nur `scope`, etwa bei Service-Tokens).
    Den Mandanten wählt der Client per `tenant`, aber nur aus `scopes`.
    """

    scope: Scope
    remote_user: str | None
    remote_groups: list[str]
    auth_method: str  # "oidc", "bearer" or "forward_auth"
    scopes: tuple[Scope, ...] = ()

    @property
    def tenants(self) -> list[str]:
        return [s.tenant_id for s in (self.scopes or (self.scope,))]

    def for_tenant(self, tenant: str | None) -> AuthContext:
        """Auf einen Mandanten eingegrenzt. Ohne Angabe nur, wenn es genau
        einen gibt; ein nicht freigegebener Mandant ist ein 403."""
        options = self.scopes or (self.scope,)
        if tenant is None:
            if len(options) == 1:
                return replace(self, scope=options[0], scopes=())
            raise TenantChoiceError(
                "Mehrere Mandanten freigegeben ("
                + ", ".join(self.tenants)
                + "). Bitte den Parameter `tenant` angeben.",
                400,
            )
        for s in options:
            if s.tenant_id == tenant:
                return replace(self, scope=s, scopes=())
        raise TenantChoiceError(
            f"Mandant {tenant!r} ist für dich nicht freigegeben "
            f"(freigegeben: {', '.join(self.tenants)}).",
            403,
        )


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _parse_groups(raw: str | None) -> list[str]:
    if not raw:
        return []
    # Authelia by default emits comma-separated; some proxies use space
    parts: list[str] = []
    for sep in (",", " "):
        if sep in raw:
            parts = [p.strip() for p in raw.split(sep) if p.strip()]
            break
    if not parts:
        parts = [raw.strip()]
    return parts


# ── OIDC: Zugriffstoken von Authelia ────────────────────────────────────
# Geprüft wird über Authelias `userinfo`, nicht durch eigene JWT-Verifikation.
# Damit bleibt Authelia die Instanz, die über Gültigkeit entscheidet — kein
# zweiter Ort, an dem Signaturalgorithmus, Audience und Ablauf richtig
# implementiert sein müssen. Der Aufruf geht containerintern, nicht über den
# Reverse-Proxy, und wird kurz zwischengespeichert: eine MCP-Sitzung stellt
# mehrere Anfragen hintereinander.
#
# Für dieses Reporting ist der Weg zusätzlich sicherer als ein Token: der
# Server ist mandanten-blind, und bisher entschied ein weitergereichter
# Token darüber, WESSEN Zahlen jemand sieht. Jetzt entscheidet die
# angemeldete Person über ihren Eintrag in `user_scope`.
_OIDC_CACHE: dict[str, tuple[float, str | None]] = {}
_OIDC_CACHE_TTL = 60.0


def _oidc_benutzer(token: str, settings: Settings) -> str | None:
    """Benutzername zum Zugriffstoken, oder None wenn es nicht gilt.

    Ein negatives Ergebnis wird ebenfalls gecacht — sonst wäre ein Client mit
    abgelaufenem Token eine Anfrage-Schleife gegen Authelia."""
    import time as _time

    schluessel = _hash_token(token)
    treffer = _OIDC_CACHE.get(schluessel)
    jetzt = _time.monotonic()
    if treffer and jetzt - treffer[0] < _OIDC_CACHE_TTL:
        return treffer[1]

    import httpx

    name: str | None = None
    # Authelia leitet den Issuer aus Protokoll und Host der Anfrage ab. Intern
    # sprechen wir es ueber http://authelia:9091 an — daraus ergaebe sich
    # `http://authelia:9091`, was nicht zum konfigurierten Issuer passt, und
    # Authelia antwortet mit 400 statt den Benutzer zu nennen. Wir sagen ihm
    # deshalb ausdruecklich, unter welcher Adresse es oeffentlich erreichbar
    # ist. Ohne diese Header ist JEDES OIDC-Token ungueltig, waehrend der
    # Login davor sauber durchlaeuft: Der Connector zeigt einen Haken und
    # trotzdem keine Tools.
    oeffentlich = httpx.URL(settings.oidc_issuer)
    try:
        antwort = httpx.get(
            f"{settings.oidc_internal_base}/api/oidc/userinfo",
            headers={
                "Authorization": f"Bearer {token}",
                "X-Forwarded-Proto": oeffentlich.scheme,
                "X-Forwarded-Host": oeffentlich.netloc.decode("ascii"),
            },
            timeout=5.0,
        )
        if antwort.status_code == 200:
            d = antwort.json()
            name = d.get("preferred_username") or d.get("email") or d.get("sub")
    except httpx.HTTPError:
        # Fail closed: erreichen wir Authelia nicht, gilt kein Token.
        name = None

    if len(_OIDC_CACHE) > 500:
        _OIDC_CACHE.clear()
    _OIDC_CACHE[schluessel] = (jetzt, name)
    return name


def resolve_scope(request: Request, settings: Settings) -> AuthContext:
    """Inspect headers, look up the Scope. Raises AuthError on failure."""
    auth_header = request.headers.get("authorization") or request.headers.get("Authorization")

    # Path 0: OIDC-Zugriffstoken. Erkennbar an der JWT-Form — die Service-
    # Token sind urlsafe und enthalten nie einen Punkt.
    if auth_header and auth_header.lower().startswith("bearer "):
        roh = auth_header.split(None, 1)[1].strip()
        if settings.oidc_enabled and roh.count(".") == 2:
            benutzer = _oidc_benutzer(roh, settings)
            if benutzer is None:
                raise AuthError("Zugriffstoken ungültig oder abgelaufen", status_code=401)
            conn = connect(settings.scope_db_path)
            try:
                scopes = lookup_user_scopes(conn, benutzer)
            finally:
                conn.close()
            if not scopes:
                raise AuthError(
                    f"'{benutzer}' ist angemeldet, hat in diesem MCP-Server aber keinen "
                    "Mandanten zugewiesen. Bitte beim Betreiber melden.",
                    status_code=403,
                )
            return AuthContext(
                scope=scopes[0],
                remote_user=benutzer,
                remote_groups=[],
                auth_method="oidc",
                scopes=tuple(scopes),
            )

    # Path 1: Bearer token
    if settings.static_tokens_allowed and auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header.split(None, 1)[1].strip()
        if not token:
            raise AuthError("Empty Bearer token", status_code=401)
        token_hash = _hash_token(token)
        conn = connect(settings.scope_db_path)
        try:
            scope = lookup_token(conn, token_hash)
        finally:
            conn.close()
        if scope is None:
            raise AuthError("Unknown or expired token", status_code=401)
        return AuthContext(scope=scope, remote_user=None, remote_groups=[], auth_method="bearer")

    # Path 2: Forward-Auth headers (Caddy → MCP)
    if settings.forward_auth_trusted:
        remote_user = request.headers.get("remote-user") or request.headers.get("Remote-User")
        remote_groups_raw = request.headers.get("remote-groups") or request.headers.get(
            "Remote-Groups"
        )
        if remote_user:
            groups = _parse_groups(remote_groups_raw)
            conn = connect(settings.scope_db_path)
            try:
                scopes = lookup_user_scopes(conn, remote_user)
            finally:
                conn.close()
            if not scopes:
                raise AuthError(
                    f"User '{remote_user}' has no scope assigned in this MCP server",
                    status_code=403,
                )
            return AuthContext(
                scope=scopes[0],
                remote_user=remote_user,
                remote_groups=groups,
                auth_method="forward_auth",
                scopes=tuple(scopes),
            )

    raise AuthError("No credentials provided", status_code=401)


# ── Metadaten für den OAuth-Fluss (RFC 9728) ────────────────────────────
# Claude probiert erst den Pfad mit angehängtem MCP-Pfad, dann den nackten —
# beide zu bedienen kostet nichts und spart eine Fehlerquelle.
METADATA_PFADE = (
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/mcp",
)


def geschuetzte_ressource(settings: Settings) -> dict:
    """Auskunft, wo man sich für diesen Server anmeldet.

    `resource` muss EXAKT der URL entsprechen, die im Connector eingetragen
    wird — Claude vergleicht beide Zeichen für Zeichen."""
    return {
        "resource": settings.public_url,
        "authorization_servers": [settings.oidc_issuer],
        "scopes_supported": ["openid", "profile", "email", "groups", "offline_access"],
        "bearer_methods_supported": ["header"],
    }


def metadata_url(settings: Settings) -> str:
    """Die URL, auf die der WWW-Authenticate-Header zeigt."""
    return settings.public_url.rsplit("/", 1)[0] + "/.well-known/oauth-protected-resource"


def pruefe_oidc_kette(settings: Settings) -> tuple[bool, str]:
    """Haelt die OIDC-Kette noch? Fuer den Healthcheck, ohne echtes Token.

    Wir schicken ein absichtlich ungueltiges Token an userinfo und schauen uns
    NICHT an, ob es akzeptiert wird — sondern WOMIT abgelehnt wird:

      401  Authelia hat den Issuer bestimmt und das Token geprueft. Alles gut;
           dass unser Wegwerf-Token durchfaellt, ist der erwartete Ausgang.
      400  Authelia kam nicht bis zum Token. Der Issuer liess sich nicht
           bestimmen — dann ist JEDES echte Token ebenfalls ungueltig.

    Genau diese Unterscheidung ging beim Sprung auf Authelia 4.39 (27.08.2026)
    verloren und blieb eine Woche unbemerkt, weil `/healthz` Authelia nie
    angefasst hat: beide Container standen auf `healthy`, waehrend kein
    einziges Token durchkam.

    Ein Verbindungsfehler zaehlt bewusst NICHT als Defekt. Authelia startet
    gelegentlich neu; davon sollen die MCP-Server nicht mit umkippen. Wir
    melden nur den Konfigurationsbruch, der von allein nicht zurueckgeht.
    """
    if not settings.oidc_enabled:
        return True, "OIDC nicht konfiguriert"

    import httpx

    oeffentlich = httpx.URL(settings.oidc_issuer)
    try:
        antwort = httpx.get(
            f"{settings.oidc_internal_base}/api/oidc/userinfo",
            headers={
                "Authorization": "Bearer ungueltig.zur.pruefung",
                "X-Forwarded-Proto": oeffentlich.scheme,
                "X-Forwarded-Host": oeffentlich.netloc.decode("ascii"),
            },
            timeout=5.0,
        )
    except httpx.HTTPError as exc:
        return True, f"Authelia gerade nicht erreichbar ({type(exc).__name__}) — kein Urteil"

    if antwort.status_code == 401:
        return True, "userinfo prueft Token, Issuer wird aufgeloest"
    if antwort.status_code == 400:
        return False, (
            "Authelia kann den Issuer nicht bestimmen — jedes OIDC-Token ist "
            f"ungueltig. Antwort: {antwort.text[:200]}"
        )
    return False, f"userinfo antwortet unerwartet mit {antwort.status_code}: {antwort.text[:200]}"
