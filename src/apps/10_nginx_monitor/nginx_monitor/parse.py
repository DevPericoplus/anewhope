"""Clasifica una línea del access_log JSON de nginx.

La base se llama nginx. Cada petición va a la tabla de una sola
aplicación: laimweb, frontend (web_frontend) o backoffice. El puerto
8443 es el backoffice aunque comparta el hostname público con el
frontend. Un host con «laim» es laimweb. El resto del tráfico publicado
es frontend. Artifactory y el resto no se guardan.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os

APPS = ("laimweb", "frontend", "backoffice")


def classify(host: str, port: int) -> str:
    host = (host or "").lower()
    if port == 8443 or "backoffice" in host:
        return "backoffice"
    if "laim" in host:
        return "laimweb"
    if "artifactory" in host:
        return ""
    return "frontend"


def feature_of(path: str) -> str:
    path = (path or "/").split("?", 1)[0]
    name = path.rsplit("/", 1)[-1]
    if "." in name or path.startswith(("/_next", "/static", "/assets")):
        return "estático"
    parts = [p for p in path.split("/") if p]
    if not parts:
        return "inicio"
    return "/" + parts[0][:48]


# HMAC-SHA256 con una sal secreta del host (decisión del usuario, 2026-12-22):
# el sha256 sin sal de antes se invertía por fuerza bruta (2^32 IPv4). La sal
# vive en /data/nginx_monitor/visitor.salt (0600), nunca en git ni en la API.
# Sin sal cargada (pruebas), una aleatoria por proceso: tampoco es reversible.
_SALT: bytes = os.urandom(32)


def set_visitor_salt(salt: bytes) -> None:
    global _SALT
    if len(salt) < 16:
        raise ValueError("sal demasiado corta")
    _SALT = salt


def load_visitor_salt(path: str) -> bytes:
    """Lee la sal o la crea (0600) la primera vez."""
    try:
        with open(path, "rb") as fh:
            salt = fh.read()
    except FileNotFoundError:
        salt = os.urandom(32)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(salt)
    set_visitor_salt(salt)
    return salt


def visitor_of(ip: str) -> str:
    return hmac.new(_SALT, (ip or "").encode(), hashlib.sha256).hexdigest()[:32]


def _ms(value) -> int:
    if value in (None, "", "-"):
        return 0
    text = str(value).split(",", 1)[0].strip()
    try:
        return max(0, int(float(text) * 1000))
    except ValueError:
        return 0


def parse_line(line: str) -> dict | None:
    line = line.strip()
    if not line:
        return None
    try:
        raw = json.loads(line)
    except json.JSONDecodeError:
        return None
    try:
        port = int(raw.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    app = classify(str(raw.get("host") or ""), port)
    if app not in APPS:
        return None
    try:
        status = int(raw.get("status") or 0)
    except (TypeError, ValueError):
        status = 0
    try:
        nbytes = int(raw.get("bytes") or 0)
    except (TypeError, ValueError):
        nbytes = 0
    path = str(raw.get("path") or "/").split("?", 1)[0][:256]
    row = {
        "app": app,
        "ts": str(raw.get("ts") or ""),
        "visitor": visitor_of(str(raw.get("ip") or "")),
        "method": str(raw.get("method") or "GET")[:8],
        "path": path,
        "feature": feature_of(path),
        "status": status,
        "bytes": max(0, nbytes),
        "request_ms": _ms(raw.get("rt")),
        "upstream_ms": _ms(raw.get("urt")),
        "rid": str(raw.get("rid") or "")[:64],
        "host": str(raw.get("host") or "")[:255],
        "port": port,
    }
    return row


def parse_stub(text: str) -> dict | None:
    """Texto de stub_status. Devuelve None si no es esa página."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 4 or not lines[0].lower().startswith("active connections"):
        return None
    try:
        active = int(lines[0].split(":")[1])
        accepts, handled, requests = (int(x) for x in lines[2].split())
        tokens = lines[3].replace(":", " ").split()
        parts = {
            tokens[i].lower(): int(tokens[i + 1])
            for i in range(0, len(tokens) - 1, 2)
        }
    except (IndexError, ValueError):
        return None
    return {
        "active": active,
        "accepts": accepts,
        "handled": handled,
        "requests": requests,
        "reading": parts.get("reading", 0),
        "writing": parts.get("writing", 0),
        "waiting": parts.get("waiting", 0),
    }
