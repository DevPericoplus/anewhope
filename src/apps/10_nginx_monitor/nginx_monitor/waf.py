"""Registro de auditoría de ModSecurity → eventos del WAF para backend_core.

Decisiones del usuario (2026-12-22; laim_maintenance
internal/docs/WAF_ModSecurity.md § 9):

- se detecta siempre: cada transacción del registro (partes AHZ en JSON) es un
  evento «bloqueada» (ModSecurity la interrumpió) o «sospechosa» (no);
- la lista negra (geo de nginx) se ve en monitor.json (waf_bl = 1): evento
  «bloqueada» de origen lista_negra;
- se guarda TODO el detalle, también si casó en una contraseña, un token,
  Authorization o una cookie («no perder detalles»): el valor de cada regla
  (data y match) y la URI completa con la query viajan cifrados con
  AES-256-GCM (clave HKDF del secreto PROPIO del WAF, LAIM_WAF_SECRET; info
  laim-waf-value-v1; nunca el secreto de soporte). En
  claro solo quedan metadatos (id, mensaje, tags, variable). Nada de esto se
  escribe en el log del colector;
- la IP del atacante va en claro; el visitante, HMAC con la sal del colector.

backend_core es la fuente de verdad (migración 039). El colector solo
convierte y entrega (outbox en nginx.db, reintentos).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
from datetime import datetime, timezone
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

WAF_VALUE_INFO = b"laim-waf-value-v1"

# Más grave primero: la categoría del evento es la primera que aparece.
CATEGORY_ORDER = (
    "attack-sqli", "attack-rce", "attack-xss", "attack-lfi", "attack-rfi", "attack-php",
    "attack-java", "attack-generic", "attack-fixation", "attack-multipart-header",
    "attack-protocol", "attack-reputation-scanner", "attack-scanner",
)
# Variables de credenciales: el valor se guarda igual (cifrado); la marca
# campo_sensible solo avisa al operador de que puede ser de un usuario legítimo.
SENSITIVE_VARIABLE = re.compile(
    r"(?i)(?:pass(?:word|wd)?|pwd|token|secret|authorization|cookie|session|otp|api[_-]?key|jwt)"
)
_FOUND_WITHIN = re.compile(r"found within ([A-Z_]+(?::[^:\s]+)?)")
_AGAINST = re.compile(r"against variable `([^']+)'")
_SCORE = re.compile(r"Total Score: (\d+)")


def hkdf_sha256(ikm: bytes, info: bytes, length: int = 32) -> bytes:
    prk = hmac.new(bytes(32), ikm, hashlib.sha256).digest()
    okm, previous, counter = b"", b"", 1
    while len(okm) < length:
        previous = hmac.new(prk, previous + info + bytes([counter]), hashlib.sha256).digest()
        okm += previous
        counter += 1
    return okm[:length]


def encrypt_value(value: str, secret: str) -> dict[str, str]:
    """Mismo sobre que laim_waf_auth.encrypt_waf_value de anewhope («k» es la
    huella de la clave, para la rotación; no revela el secreto)."""
    key = hkdf_sha256(secret.encode("utf-8"), WAF_VALUE_INFO)
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, value.encode("utf-8"), None)
    return {"v": "1", "k": hashlib.sha256(key).hexdigest()[:12], "iv": base64.b64encode(nonce).decode("ascii"),
            "ct": base64.b64encode(ct).decode("ascii")}


def app_of(host: str, port: int, path: str) -> str:
    host = (host or "").lower().split(":", 1)[0]
    path = path or "/"
    if port == 8443 or "backoffice" in host:
        return "backoffice"
    if "artifactory" in host:
        return "artifactory"
    if path.startswith("/fmanagement"):
        return "fmanagement"
    if "laim" in host:
        return "middleware" if path.startswith("/laim/") else "laimweb"
    return "frontend"


def category_of(messages: list[dict[str, Any]]) -> str:
    tags = {t for m in messages for t in (m.get("details") or {}).get("tags") or []}
    for cat in CATEGORY_ORDER:
        if cat in tags:
            return cat
    return "otros"


def anomaly_of(messages: list[dict[str, Any]]) -> int:
    best = 0
    for m in messages:
        found = _SCORE.search(str(m.get("message") or ""))
        if found:
            best = max(best, int(found.group(1)))
    return best


def _variable(details: dict[str, Any]) -> str:
    for rx, text in ((_FOUND_WITHIN, details.get("data")), (_AGAINST, details.get("match"))):
        found = rx.search(str(text or ""))
        if found:
            return found.group(1)[:128]
    return ""


def _ts(stamp: str) -> str:
    for fmt in ("%a %b %d %H:%M:%S %Y", "%a %b  %d %H:%M:%S %Y"):
        try:
            return datetime.strptime(stamp, fmt).replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        except ValueError:
            continue
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def parse_audit(line: str, secret: str, visitor_of, state: dict[str, Any]) -> dict[str, Any] | None:
    """Una línea del registro de auditoría → evento (o None si no tiene reglas)."""
    line = line.strip()
    if not line:
        return None
    try:
        tx = json.loads(line)["transaction"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
    messages = tx.get("messages") or []
    if not messages:
        return None
    request = tx.get("request") or {}
    uri = str(request.get("uri") or "/")
    path = uri.split("?", 1)[0][:512]
    host = str(request.get("hostname") or "")
    port = int(tx.get("host_port") or 0)
    ip = str(tx.get("client_ip") or "")
    rules = []
    for m in messages[:50]:
        details = m.get("details") or {}
        variable = _variable(details)
        raw_value = json.dumps({"data": details.get("data") or "", "match": details.get("match") or ""}, ensure_ascii=False)
        has_value = bool(details.get("data") or details.get("match"))
        rules.append({
            "rule_id": int(details.get("ruleId") or 0),
            "mensaje": str(m.get("message") or "")[:255],
            "severidad": str(details.get("severity") or "")[:16],
            "tags": [str(t)[:64] for t in details.get("tags") or []][:20],
            "fase": 0,
            "fichero": os.path.basename(str(details.get("file") or ""))[:128],
            "variable": variable,
            "campo_sensible": bool(SENSITIVE_VARIABLE.search(variable)),
            "valor_cifrado": encrypt_value(raw_value, secret) if has_value else None,
            "valor_sha256": hashlib.sha256(raw_value.encode("utf-8")).hexdigest() if has_value else "",
            "valor_longitud": len(raw_value) if has_value else 0,
        })
    blocked = bool(tx.get("is_interrupted"))
    return {
        "rid": str(tx.get("unique_id") or "")[:64],
        "ts": _ts(str(tx.get("time_stamp") or "")),
        "app": app_of(host, port, path),
        "host": host[:255],
        "port": port,
        "method": str(request.get("method") or "")[:16],
        "path": path,
        "uri_cifrada": encrypt_value(uri, secret),
        "status": int((tx.get("response") or {}).get("http_code") or 0),
        "accion": "bloqueada" if blocked else "sospechosa",
        "origen": "modsecurity",
        "motor": str(state.get("mode") or ""),
        "reglas_sha256": str(state.get("rules_sha256") or ""),
        "ip": ip,
        "visitor": visitor_of(ip),
        "categoria": category_of(messages),
        "anomalia": anomaly_of(messages),
        "rules": rules,
    }


def blocklist_event(line: str, visitor_of, state: dict[str, Any]) -> dict[str, Any] | None:
    """Línea de monitor.json cortada por la lista negra (waf_bl = 1) → evento.

    Cualquier aplicación (también artifactory, que el monitor no cuenta). La IP
    va en claro solo aquí; las tablas del monitor siguen sin IP.
    """
    try:
        raw = json.loads(line)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(raw, dict) or str(raw.get("waf_bl") or "0") != "1" or not raw.get("rid"):
        return None
    try:
        port = int(raw.get("port") or 0)
        status = int(raw.get("status") or 0)
    except (TypeError, ValueError):
        port, status = 0, 0
    path = str(raw.get("path") or "/").split("?", 1)[0][:512]
    ip = str(raw.get("ip") or "")
    return {
        "rid": str(raw["rid"])[:64], "ts": str(raw.get("ts") or ""),
        "app": app_of(str(raw.get("host") or ""), port, path), "host": str(raw.get("host") or "")[:255],
        "port": port, "method": str(raw.get("method") or "")[:16], "path": path, "status": status,
        "accion": "bloqueada", "origen": "lista_negra",
        "motor": str(state.get("mode") or ""), "reglas_sha256": str(state.get("rules_sha256") or ""),
        "ip": ip, "visitor": visitor_of(ip), "categoria": "lista_negra", "anomalia": 0, "rules": [],
    }


def read_state(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def mint_ingest_token(secret: str, now: int) -> str:
    """JWT HS256 operation=waf_ingest, caller=nginx_monitor (5 min)."""
    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = b64(json.dumps({"operation": "waf_ingest", "caller": "nginx_monitor", "iat": now, "exp": now + 300},
                            separators=(",", ":")).encode())
    signing = f"{header}.{claims}"
    sig = hmac.new(secret.encode("utf-8"), signing.encode("ascii"), hashlib.sha256).digest()
    return f"{signing}.{b64(sig)}"
