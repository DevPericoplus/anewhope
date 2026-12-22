"""Canal de ingesta del WAF: colector nginx_monitor → middleware → broker → backend_core.

Decisión del usuario (2026-12-22): los ataques que ve ModSecurity se guardan
en la base de datos de cada entorno siguiendo el flujo de anewhope. El
colector (src/apps/10_nginx_monitor) firma cada lote con un JWT HS256 de
5 minutos derivado del mismo secreto del canal de soporte
(LAIM_SUPPORT_SECRET), pero con otra operación (waf_ingest) y otro caller
(nginx_monitor): un token de soporte nunca ingesta y uno de ingesta nunca abre
las rutas de soporte.

El valor exacto que usó el ataque (parte H del registro de auditoría) viaja y
se guarda cifrado con AES-256-GCM y una clave propia (HKDF info
laim-waf-value-v1). Solo backend_core lo descifra, para el detalle que ve el
operador en laim_maintenance. Nunca se escribe en un log.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_spec = importlib.util.spec_from_file_location(
    "laim_support_auth_for_waf", Path(__file__).resolve().parent / "laim_support_auth.py"
)
_support = importlib.util.module_from_spec(_spec)
sys.modules["laim_support_auth_for_waf"] = _support
_spec.loader.exec_module(_support)

WAF_OPERATION = "waf_ingest"
WAF_CALLER = "nginx_monitor"
WAF_VALUE_INFO = b"laim-waf-value-v1"
TOKEN_TTL_SECONDS = 300


class WafAuthError(Exception):
    """Token, caller o sobre del WAF inválidos."""


def waf_secret() -> str:
    return _support.support_secret()


def derive_waf_value_key(secret: str) -> bytes:
    return _support.hkdf_sha256(secret.encode("utf-8"), WAF_VALUE_INFO, length=32)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def mint_waf_ingest_token(secret: str, now: int | None = None) -> str:
    if not secret:
        raise WafAuthError("LAIM_SUPPORT_SECRET no configurado")
    issued = int(now if now is not None else time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    claims = {"operation": WAF_OPERATION, "caller": WAF_CALLER, "iat": issued, "exp": issued + TOKEN_TTL_SECONDS}
    signing_input = (
        _b64(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64(json.dumps(claims, separators=(",", ":")).encode())
    )
    signature = hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return signing_input + "." + _b64(signature)


def verify_waf_ingest_token(token: str, secret: str, now: int | None = None) -> dict[str, Any]:
    if not secret:
        raise WafAuthError("LAIM_SUPPORT_SECRET no configurado")
    parts = token.split(".")
    if len(parts) != 3:
        raise WafAuthError("token mal formado")
    signing_input = f"{parts[0]}.{parts[1]}"
    expected = hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    try:
        actual = _support._b64url_decode(parts[2])
        claims = json.loads(_support._b64url_decode(parts[1]))
    except Exception as exc:
        raise WafAuthError("token ilegible") from exc
    if not hmac.compare_digest(expected, actual):
        raise WafAuthError("firma inválida")
    if claims.get("operation") != WAF_OPERATION:
        raise WafAuthError("operation no permitida")
    if claims.get("caller") != WAF_CALLER:
        raise WafAuthError("caller no permitido")
    current = int(now if now is not None else time.time())
    if int(claims.get("exp", 0)) < current:
        raise WafAuthError("token caducado")
    return claims


def require_waf_ingest_caller(
    authorization: str | None,
    caller_header: str | None,
    client_app: str | None,
    secret: str | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    """Puerta única de la ingesta: JWT + X-Laim-Caller + X-Client-App = nginx_monitor."""
    resolved = secret if secret is not None else waf_secret()
    if (caller_header or "").strip() != WAF_CALLER:
        raise WafAuthError("X-Laim-Caller no permitido")
    if (client_app or "").strip().lower() != WAF_CALLER:
        raise WafAuthError("X-Client-App no permitido")
    try:
        token = _support.extract_bearer(authorization)
    except _support.SupportAuthError as exc:
        raise WafAuthError(str(exc)) from exc
    return verify_waf_ingest_token(token, resolved, now=now)


def encrypt_waf_value(value: str, secret: str) -> dict[str, str]:
    nonce = os.urandom(12)
    ct = AESGCM(derive_waf_value_key(secret)).encrypt(nonce, value.encode("utf-8"), None)
    return {"v": "1", "iv": base64.b64encode(nonce).decode("ascii"), "ct": base64.b64encode(ct).decode("ascii")}


def decrypt_waf_value(envelope: dict[str, Any], secret: str) -> str:
    try:
        nonce = base64.b64decode(str(envelope["iv"]))
        ct = base64.b64decode(str(envelope["ct"]))
        return AESGCM(derive_waf_value_key(secret)).decrypt(nonce, ct, None).decode("utf-8")
    except Exception as exc:
        raise WafAuthError("no se pudo descifrar el valor") from exc
