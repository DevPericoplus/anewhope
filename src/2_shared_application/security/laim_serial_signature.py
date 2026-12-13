"""Firma Ed25519 del número de serie en el registro online (LAIM pkg218, C16).

Cuando una instalación queda registrada en laimweb (alta manual o Reconocer
de una propuesta de laim), backend_core firma el texto canónico

    laim-serial-v1|<serial>|<master_key_id o vacío>|<registered_at RFC3339>

con la semilla Ed25519 de `LAIM_SERIAL_SIGNING_ED25519_KEY` (base64 de los 32
bytes; vault `laim_serial_signing_ed25519_key`, la crea el usuario). LAIM
guarda la firma, su `key_id` y `registered_at` en identity.dat y la verifica
con la pública embebida (`SerialServerPublicKeys` en version.go).

Distinta de `LAIM_SERIAL_SIGNING_KEY` (HMAC de `laim init`, que viaja en el
binario): esta clave privada solo vive en el servidor.

Sin la variable, o si no es una semilla válida, no hay firma: el registro
sigue como hoy y se anota en el log. El valor nunca se escribe en un log ni
en un mensaje de error.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import os
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

ENV_VAR = "LAIM_SERIAL_SIGNING_ED25519_KEY"
PREFIX = "laim-serial-v1"
_MASTER_KEY_ID = re.compile(r"^[A-Za-z0-9_.:-]{0,128}$")
_logger = logging.getLogger("laim_serial_signature")
_warned: set[str] = set()


def _warn_once(kind: str, message: str, *args: Any) -> None:
    """El ACK de laim se repite: un aviso por motivo y proceso basta."""
    if kind in _warned:
        return
    _warned.add(kind)
    _logger.warning(message, *args)


def _reset_warnings_for_tests() -> None:
    _warned.clear()


def format_registered_at(value: datetime) -> str:
    """RFC3339 en UTC, a segundos y con «Z» (una fecha sin zona es UTC)."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_text(serial: str, master_key_id: str, registered_at: str) -> str:
    return f"{PREFIX}|{serial}|{master_key_id}|{registered_at}"


def key_id_of(public_raw: bytes) -> str:
    """8 hex del sha256 de la pública (mismo convenio que el manifiesto C5)."""
    return hashlib.sha256(public_raw).hexdigest()[:8]


def _decode_seed(encoded: str) -> bytes:
    text = (encoded or "").strip()
    if not text:
        raise ValueError("semilla vacía")
    padded = text + "=" * (-len(text) % 4)
    for altchars in (None, b"-_"):
        try:
            raw = base64.b64decode(padded, altchars=altchars, validate=True)
        except (binascii.Error, ValueError):
            continue
        if len(raw) == 32:
            return raw
    raise ValueError("la semilla no es base64 de 32 bytes")


class SerialSigner:
    def __init__(self, private_key: Ed25519PrivateKey) -> None:
        self._key = private_key
        public_raw = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.key_id = key_id_of(public_raw)

    @classmethod
    def from_seed_b64(cls, encoded: str) -> "SerialSigner":
        return cls(Ed25519PrivateKey.from_private_bytes(_decode_seed(encoded)))

    def sign(self, serial: str, master_key_id: str, registered_at: str) -> dict[str, str]:
        text = canonical_text(serial, master_key_id, registered_at)
        signature = self._key.sign(text.encode("utf-8"))
        return {
            "serial_signature": base64.b64encode(signature).decode("ascii"),
            "serial_signature_key_id": self.key_id,
            "registered_at": registered_at,
        }


def signer_from_env(environ: Mapping[str, str] | None = None) -> SerialSigner | None:
    env = os.environ if environ is None else environ
    raw = (env.get(ENV_VAR) or "").strip()
    if not raw:
        _warn_once("missing", "registro: sin %s, el número de serie no se firma", ENV_VAR)
        return None
    try:
        return SerialSigner.from_seed_b64(raw)
    except ValueError:
        _warn_once("invalid", "registro: %s no es una semilla Ed25519 válida, el número de serie no se firma", ENV_VAR)
        return None


def sign_registration(
    serial: str,
    master_key_id: str,
    registered_at: datetime | None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str] | None:
    """Los tres campos de la respuesta, o None (sin firma). Nunca lanza."""
    serial = (serial or "").strip()
    master_key_id = (master_key_id or "").strip()
    if not serial or registered_at is None:
        return None
    if not _MASTER_KEY_ID.match(master_key_id):
        _logger.warning("registro: master_key_id con formato no válido, el número de serie no se firma")
        return None
    signer = signer_from_env(environ)
    if signer is None:
        return None
    try:
        return signer.sign(serial, master_key_id, format_registered_at(registered_at))
    except Exception:  # noqa: BLE001 - la firma nunca tumba el registro
        _logger.exception("registro: no se pudo firmar el número de serie")
        return None
