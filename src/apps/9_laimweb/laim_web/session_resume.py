"""Reanudar la sesión de LAIM Web tras un token nuevo de Reflex.

Reflex guarda el login en el estado ligado al token de la pestaña. Si el
socket se reconecta mientras su registro viejo sigue en Redis, Reflex da
un token nuevo y un estado vacío: el usuario parece desconectado. Con el
**permiso de cookies** del usuario (decisión 2026-12-07), una cookie
``__Host-laim_resume`` permite recuperar esa sesión.

Modelo de amenazas y protecciones (ver también AGENTS.md § 34.10.3):

* La cookie solo lleva un id aleatorio de 256 bits; **nunca** el JWT.
* ``HttpOnly`` (JavaScript no la lee), ``Secure`` (solo HTTPS),
  ``SameSite=Strict`` (no viaja en peticiones de otros sitios),
  ``Path=/`` y prefijo ``__Host-`` (sin ``Domain``: no la fija un
  subdominio).
* Redis guarda ``laim:resume:<sha256(id)>``: quien lea Redis no obtiene
  el id que vale en el navegador.
* Va ligada al hash del User-Agent: una cookie robada en otro navegador
  se rechaza y se revoca.
* Caduca con la sesión (TTL = vida restante de la sesión, renovado al
  renovar tokens) y se revoca en logout / clear_session.
* Rotación en cada uso: el id usado se borra y se emite otro.
* Antes de restaurar se validan los tokens contra el middleware
  (renovación): una sesión revocada en backend_core no vuelve.
* La cookie solo la puede fijar el servidor, con un nonce de un solo uso
  (60 s) que el estado genera tras el login, y solo si el navegador
  tiene ``laim_cookie_consent=accepted``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from typing import Any
from urllib.parse import urlsplit

from laim_web.shared_state import laim_shared_module

logger = logging.getLogger("laimweb.session")

RESUME_COOKIE_NAME = "__Host-laim_resume"
CONSENT_COOKIE_NAME = "laim_cookie_consent"
CONSENT_ACCEPTED = "accepted"
CONSENT_REJECTED = "rejected"
RESUME_KEY_PREFIX = "laim:resume:"
NONCE_KEY_PREFIX = "laim:resume_nonce:"
NONCE_TTL_SECONDS = 60
MIN_RESUME_TTL_SECONDS = 60
NONCE_HEADER = "X-Laim-Resume-Nonce"
ROUTE_SET_COOKIE = "/api/laim-session/resume-cookie"
ROUTE_CLEAR_COOKIE = "/api/laim-session/resume-cookie/clear"

# token_urlsafe(32): 32 bytes aleatorios = 256 bits, 43 caracteres.
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")

PROFILE_FIELDS = (
    "user_id",
    "organization_id",
    "identity_type_id",
    "user_name",
    "user_email",
    "user_mobile",
)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_id(resume_id: str) -> str:
    """Hash con el que el id se guarda en Redis."""
    return _sha256(resume_id)


def ua_hash(user_agent: str) -> str:
    """Hash del User-Agent al que queda ligada la cookie."""
    return _sha256(str(user_agent or "").strip())


def new_resume_id() -> str:
    """Id aleatorio de 256 bits."""
    return secrets.token_urlsafe(32)


def resume_key(resume_hash: str) -> str:
    return f"{RESUME_KEY_PREFIX}{resume_hash}"


def nonce_key(nonce: str) -> str:
    return f"{NONCE_KEY_PREFIX}{_sha256(nonce)}"


def is_valid_id(value: str) -> bool:
    return bool(value) and bool(_ID_RE.match(value))


def resume_ttl(session_expires_at: int, now: float) -> int:
    """TTL = vida restante de la sesión (mínimo 60 s)."""
    if session_expires_at <= 0:
        return int(laim_shared_module.LAIM_SESSION_TOKENS_TTL)
    return max(MIN_RESUME_TTL_SECONDS, int(session_expires_at - now))


def _cookie_value(cookie_header: str, name: str) -> str:
    if not cookie_header:
        return ""
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except CookieError:
        # Una cookie ajena mal formada no debe impedir leer la nuestra.
        for part in cookie_header.split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value.strip()
        return ""
    morsel = jar.get(name)
    return morsel.value if morsel is not None else ""


def resume_id_from_cookie_header(cookie_header: str) -> str:
    """Id de reanudación de la cabecera Cookie (vacío si no hay o no es válido)."""
    value = _cookie_value(cookie_header, RESUME_COOKIE_NAME)
    return value if is_valid_id(value) else ""


def consent_from_cookie_header(cookie_header: str) -> str:
    """Valor de ``laim_cookie_consent`` (``accepted``/``rejected``/vacío)."""
    value = _cookie_value(cookie_header, CONSENT_COOKIE_NAME)
    return value if value in (CONSENT_ACCEPTED, CONSENT_REJECTED) else ""


# ---------------------------------------------------------------------------
# Redis
# ---------------------------------------------------------------------------


def _redis(operation: Any, what: str) -> Any:
    return laim_shared_module.redis_call(operation, what)


def store_resume(
    session_id: str,
    user_agent: str,
    profile: dict[str, Any],
    session_expires_at: int,
    now: float,
) -> tuple[str, str, str]:
    """Crea un id de reanudación y su nonce. Devuelve (id, hash, nonce)."""
    resume_id = new_resume_id()
    resume_hash = hash_id(resume_id)
    record = {
        "session_id": session_id,
        "ua_hash": ua_hash(user_agent),
        "created_at": int(now),
        "profile": {name: profile.get(name) for name in PROFILE_FIELDS},
    }
    ttl = resume_ttl(session_expires_at, now)
    payload = json.dumps(record)
    _redis(lambda c: c.setex(resume_key(resume_hash), ttl, payload), "setex resume")
    nonce = secrets.token_urlsafe(32)
    # El id nunca se guarda en claro: en el registro del nonce va enmascarado
    # con una clave que sale del propio nonce (que Redis tampoco guarda).
    nonce_payload = json.dumps(
        {"masked_id": _mask_id(resume_id, nonce), "ua_hash": record["ua_hash"]}
    )
    _redis(
        lambda c: c.setex(nonce_key(nonce), NONCE_TTL_SECONDS, nonce_payload),
        "setex resume nonce",
    )
    return resume_id, resume_hash, nonce


def _nonce_mask(nonce: str) -> bytes:
    return hashlib.sha256(b"laim-resume-mask:" + nonce.encode("utf-8")).digest()


def _mask_id(resume_id: str, nonce: str) -> str:
    raw = base64.urlsafe_b64decode(resume_id + "=")
    return bytes(a ^ b for a, b in zip(raw, _nonce_mask(nonce))).hex()


def _unmask_id(masked_hex: str, nonce: str) -> str:
    try:
        masked = bytes.fromhex(masked_hex)
    except (TypeError, ValueError):
        return ""
    raw = bytes(a ^ b for a, b in zip(masked, _nonce_mask(nonce)))
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def consume_nonce(nonce: str) -> dict[str, Any] | None:
    """Nonce de un solo uso: lo lee y lo borra a la vez (GETDEL)."""
    if not nonce or len(nonce) > 128:
        return None
    raw = _redis(lambda c: c.getdel(nonce_key(nonce)), "getdel resume nonce")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    resume_id = _unmask_id(str(data.get("masked_id") or ""), nonce)
    if not is_valid_id(resume_id):
        return None
    return {"resume_id": resume_id, "ua_hash": data.get("ua_hash")}


def read_resume(resume_hash: str) -> dict[str, Any] | None:
    raw = _redis(lambda c: c.get(resume_key(resume_hash)), "get resume")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def revoke_resume_hash(resume_hash: str) -> None:
    """Revoca un id de reanudación (logout, rotación, rechazo)."""
    if not resume_hash:
        return
    try:
        _redis(lambda c: c.delete(resume_key(resume_hash)), "delete resume")
    except Exception as exc:  # noqa: BLE001
        logger.warning("[LAIM SESSION] resume no revocado: %s", type(exc).__name__)


def refresh_resume_ttl(resume_hash: str, session_expires_at: int, now: float) -> None:
    """Alinea el TTL del resume con la vida de la sesión renovada."""
    if not resume_hash:
        return
    ttl = resume_ttl(session_expires_at, now)
    _redis(lambda c: c.expire(resume_key(resume_hash), ttl), "expire resume")


# ---------------------------------------------------------------------------
# Reanudación (fuera del lock del estado)
# ---------------------------------------------------------------------------


@dataclass
class ResumeResult:
    """Resultado de intentar reanudar una sesión."""

    ok: bool
    reason: str = ""
    transient: bool = False
    profile: dict[str, Any] = field(default_factory=dict)
    tokens: dict[str, Any] = field(default_factory=dict)
    permissions: dict[str, Any] = field(default_factory=dict)
    session_id: str = ""
    new_hash: str = ""
    nonce: str = ""


def attempt_resume(resume_id: str, user_agent: str, now: float) -> ResumeResult:
    """Valida el id de la cookie y, si vale, prepara la sesión y rota el id.

    Hace Redis y red: llamar siempre fuera del lock del estado.
    """
    from laim_web.adapters.laim_api_client import (
        FAILURE_AUTH_REJECTED,
        laim_get_session_permissions,
        laim_refresh_token,
    )

    if not is_valid_id(resume_id):
        return ResumeResult(False, "malformed")
    old_hash = hash_id(resume_id)
    try:
        record = read_resume(old_hash)
    except laim_shared_module.LaimRedisUnavailable:
        return ResumeResult(False, "redis_unavailable", transient=True)
    if not record:
        return ResumeResult(False, "unknown_or_expired")
    if record.get("ua_hash") != ua_hash(user_agent):
        revoke_resume_hash(old_hash)
        return ResumeResult(False, "ua_mismatch")
    session_id = str(record.get("session_id") or "")
    try:
        stored = laim_shared_module.read_session_tokens(session_id)
    except laim_shared_module.LaimRedisUnavailable:
        return ResumeResult(False, "redis_unavailable", transient=True)
    if not stored or not stored.get("session_token"):
        revoke_resume_hash(old_hash)
        return ResumeResult(False, "revoked")
    try:
        session_expires_at = int(stored.get("session_expires_at") or 0)
    except (TypeError, ValueError):
        session_expires_at = 0
    if session_expires_at and session_expires_at <= now:
        revoke_resume_hash(old_hash)
        return ResumeResult(False, "expired")

    # Validación real contra el middleware: renueva con el session_token.
    refreshed = laim_refresh_token(str(stored["session_token"]))
    if not (refreshed.get("success") and refreshed.get("access_token")):
        if refreshed.get("failure_kind") == FAILURE_AUTH_REJECTED:
            revoke_resume_hash(old_hash)
            return ResumeResult(False, "auth_rejected")
        return ResumeResult(False, "transient", transient=True)

    tokens = {
        "access_token": str(refreshed["access_token"]),
        "session_token": str(refreshed.get("session_token") or stored["session_token"]),
        "access_expires_at": int(refreshed.get("access_expires_at") or 0),
        "session_expires_at": int(refreshed.get("session_expires_at") or session_expires_at),
    }
    profile = dict(record.get("profile") or {})
    perms = laim_get_session_permissions(
        identity_type_id=int(profile.get("identity_type_id") or 0),
        access_token=tokens["access_token"],
        session_token=tokens["session_token"],
    )
    permissions = perms.get("permissions", {}) if perms.get("success") else {}

    from datetime import datetime

    tokens["updated_at"] = datetime.now().isoformat()
    try:
        laim_shared_module.write_session_tokens(
            session_id,
            {
                **tokens,
                "user_id": profile.get("user_id"),
                "organization_id": profile.get("organization_id"),
            },
        )
    except laim_shared_module.LaimRedisUnavailable:
        logger.warning("[LAIM SESSION] resume sin guardar tokens renovados (Redis)")

    # Rotación: el id usado deja de valer y se emite otro.
    revoke_resume_hash(old_hash)
    try:
        _rid, new_hash, nonce = store_resume(
            session_id, user_agent, profile, tokens["session_expires_at"], now
        )
    except laim_shared_module.LaimRedisUnavailable:
        new_hash, nonce = "", ""
    return ResumeResult(
        True,
        "ok",
        profile=profile,
        tokens=tokens,
        permissions=permissions,
        session_id=session_id,
        new_hash=new_hash,
        nonce=nonce,
    )


# ---------------------------------------------------------------------------
# Scripts del navegador
# ---------------------------------------------------------------------------

READ_CONSENT_SCRIPT = (
    "(function(){var m=document.cookie.match(/(?:^|;\\s*)"
    + CONSENT_COOKIE_NAME
    + "=([^;]+)/);return m?decodeURIComponent(m[1]):'';})()"
)


def _api_base() -> str:
    """Origen del backend de Reflex (en producción, el mismo que la página)."""
    try:
        from reflex.config import get_config

        url = str(get_config().api_url or "").rstrip("/")
    except Exception:  # noqa: BLE001
        url = ""
    return url if url.startswith("https://") else ""


def set_cookie_script(nonce: str) -> str:
    """Pide al servidor la cookie HttpOnly (el nonce vale una vez, 60 s)."""
    return (
        "fetch(" + json.dumps(_api_base() + ROUTE_SET_COOKIE) + ",{method:'POST',"
        "credentials:'same-origin',cache:'no-store',headers:{"
        + json.dumps(NONCE_HEADER)
        + ":"
        + json.dumps(nonce)
        + "}}).catch(function(){});"
    )


def clear_cookie_script() -> str:
    """Caduca la cookie HttpOnly (y revoca su id) desde el servidor."""
    return (
        "fetch(" + json.dumps(_api_base() + ROUTE_CLEAR_COOKIE) + ",{method:'POST',"
        "credentials:'same-origin',cache:'no-store'}).catch(function(){});"
    )


# ---------------------------------------------------------------------------
# Rutas HTTP (las únicas que fijan o caducan la cookie)
# ---------------------------------------------------------------------------


def build_set_cookie(resume_id: str, max_age: int) -> str:
    """Set-Cookie con todas las protecciones."""
    return (
        f"{RESUME_COOKIE_NAME}={resume_id}; Max-Age={int(max_age)}; Path=/; "
        "Secure; HttpOnly; SameSite=Strict"
    )


def build_clear_cookie() -> str:
    return (
        f"{RESUME_COOKIE_NAME}=; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=Strict"
    )


def _same_origin(headers: Any) -> bool:
    """Rechaza peticiones de otro sitio (además de SameSite y el nonce)."""
    fetch_site = str(headers.get("sec-fetch-site") or "")
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return False
    origin = str(headers.get("origin") or "")
    if origin:
        host = str(headers.get("x-forwarded-host") or headers.get("host") or "")
        if urlsplit(origin).netloc.lower() != host.lower():
            return False
    return True


async def resume_cookie_set(request: Any) -> Any:
    """POST /api/laim-session/resume-cookie — fija la cookie con un nonce."""
    import asyncio

    from starlette.responses import Response

    deny = Response(status_code=403, headers={"Cache-Control": "no-store"})
    if not _same_origin(request.headers):
        return deny
    if consent_from_cookie_header(request.headers.get("cookie", "")) != CONSENT_ACCEPTED:
        return deny
    nonce = str(request.headers.get(NONCE_HEADER.lower()) or "")

    def _check() -> tuple[str, int] | None:
        data = consume_nonce(nonce)
        if not data:
            return None
        resume_id = str(data.get("resume_id") or "")
        if not is_valid_id(resume_id):
            return None
        if data.get("ua_hash") != ua_hash(request.headers.get("user-agent", "")):
            return None
        if read_resume(hash_id(resume_id)) is None:
            return None
        ttl = laim_shared_module.redis_call(
            lambda c: c.ttl(resume_key(hash_id(resume_id))), "ttl resume"
        )
        return resume_id, int(ttl) if ttl and int(ttl) > 0 else MIN_RESUME_TTL_SECONDS

    try:
        checked = await asyncio.to_thread(_check)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[LAIM SESSION] resume cookie no emitida: %s", type(exc).__name__)
        return Response(status_code=503, headers={"Cache-Control": "no-store"})
    if not checked:
        return deny
    resume_id, ttl = checked
    return Response(
        status_code=204,
        headers={"Set-Cookie": build_set_cookie(resume_id, ttl), "Cache-Control": "no-store"},
    )


async def resume_cookie_clear(request: Any) -> Any:
    """POST /api/laim-session/resume-cookie/clear — caduca y revoca la cookie."""
    import asyncio

    from starlette.responses import Response

    if not _same_origin(request.headers):
        return Response(status_code=403, headers={"Cache-Control": "no-store"})
    resume_id = resume_id_from_cookie_header(request.headers.get("cookie", ""))
    if resume_id:
        await asyncio.to_thread(revoke_resume_hash, hash_id(resume_id))
    return Response(
        status_code=204,
        headers={"Set-Cookie": build_clear_cookie(), "Cache-Control": "no-store"},
    )


def register_routes(app: Any) -> None:
    """Añade las dos rutas al API de Reflex (nginx: location /api/ → laimweb)."""
    from starlette.routing import Route

    app._api.routes.append(Route(ROUTE_SET_COOKIE, resume_cookie_set, methods=["POST"]))
    app._api.routes.append(Route(ROUTE_CLEAR_COOKIE, resume_cookie_clear, methods=["POST"]))


def now_seconds() -> float:
    return time.time()
