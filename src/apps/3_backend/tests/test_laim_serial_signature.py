"""Firma Ed25519 del número de serie en el registro online (LAIM pkg218, C16).

backend_core firma, cuando una instalación queda registrada (alta manual o
Reconocer de una propuesta de laim), el texto canónico
`laim-serial-v1|<serial>|<master_key_id o vacío>|<registered_at RFC3339>` con
la semilla Ed25519 de `LAIM_SERIAL_SIGNING_ED25519_KEY` (base64 de 32 bytes;
vault `laim_serial_signing_ed25519_key`). La respuesta añade
`serial_signature` (base64), `serial_signature_key_id` (8 hex del sha256 de
la pública) y `registered_at`. LAIM recibe los tres en el ACK
(`POST /laim/installations/ack`). Sin la variable, el registro sigue como
hoy, sin firma, y se anota en el log.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

_TESTS = Path(__file__).resolve().parent
_SHARED = Path(__file__).resolve().parents[3] / "2_shared_application"
_SEED = bytes(range(32))
_SEED_B64 = base64.b64encode(_SEED).decode()
_ENV = "LAIM_SERIAL_SIGNING_ED25519_KEY"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sig_mod = _load("laim_serial_signature_t", _SHARED / "security" / "laim_serial_signature.py")
inst = _load("test_laim_installations_for_sig", _TESTS / "test_laim_installations.py")


def _public_raw() -> bytes:
    return Ed25519PrivateKey.from_private_bytes(_SEED).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def _verify(serial: str, master_key_id: str, registered_at: str, signature_b64: str) -> None:
    text = f"laim-serial-v1|{serial}|{master_key_id}|{registered_at}"
    pub = Ed25519PrivateKey.from_private_bytes(_SEED).public_key()
    pub.verify(base64.b64decode(signature_b64), text.encode("utf-8"))


# --- módulo compartido -------------------------------------------------------


def test_canonical_text_and_rfc3339() -> None:
    at = datetime(2026, 12, 13, 10, 0, 5, 123456, tzinfo=timezone.utc)
    assert sig_mod.format_registered_at(at) == "2026-12-13T10:00:05Z"
    naive = datetime(2026, 12, 13, 10, 0, 5)
    assert sig_mod.format_registered_at(naive) == "2026-12-13T10:00:05Z"
    assert (
        sig_mod.canonical_text("3-AAAA", "", "2026-12-13T10:00:05Z")
        == "laim-serial-v1|3-AAAA||2026-12-13T10:00:05Z"
    )
    assert sig_mod.ENV_VAR == _ENV


def test_key_id_is_8_hex_of_the_public_sha256() -> None:
    signer = sig_mod.SerialSigner.from_seed_b64(_SEED_B64)
    assert signer.key_id == hashlib.sha256(_public_raw()).hexdigest()[:8]


@pytest.mark.parametrize("encoded", [_SEED_B64, _SEED_B64.rstrip("="), base64.urlsafe_b64encode(_SEED).decode(), f" {_SEED_B64}\n"])
def test_the_seed_accepts_std_or_urlsafe_base64(encoded: str) -> None:
    signer = sig_mod.SerialSigner.from_seed_b64(encoded)
    signed = signer.sign("3-AAAA", "mk1", "2026-12-13T10:00:05Z")
    _verify("3-AAAA", "mk1", "2026-12-13T10:00:05Z", signed["serial_signature"])


@pytest.mark.parametrize("bad", ["", "no*base64", base64.b64encode(b"x" * 31).decode(), base64.b64encode(b"x" * 64).decode()])
def test_a_bad_seed_is_rejected_without_echoing_it(bad: str) -> None:
    with pytest.raises(ValueError) as exc:
        sig_mod.SerialSigner.from_seed_b64(bad)
    if bad:
        assert bad not in str(exc.value)


def test_sign_registration_from_env(monkeypatch) -> None:
    monkeypatch.setenv(_ENV, _SEED_B64)
    at = datetime(2026, 12, 13, 10, 0, 5, tzinfo=timezone.utc)
    signed = sig_mod.sign_registration("3-AAAA", "", at)
    assert signed is not None
    assert set(signed) == {"serial_signature", "serial_signature_key_id", "registered_at"}
    assert signed["registered_at"] == "2026-12-13T10:00:05Z"
    _verify("3-AAAA", "", "2026-12-13T10:00:05Z", signed["serial_signature"])
    # Firmar otro master_key_id no vale para este.
    with pytest.raises(InvalidSignature):
        _verify("3-AAAA", "mk1", "2026-12-13T10:00:05Z", signed["serial_signature"])


def test_without_the_variable_there_is_no_signature_and_it_is_logged(monkeypatch, caplog) -> None:
    monkeypatch.delenv(_ENV, raising=False)
    sig_mod._reset_warnings_for_tests()
    with caplog.at_level(logging.WARNING):
        assert sig_mod.sign_registration("3-AAAA", "", datetime.now(timezone.utc)) is None
    assert _ENV in caplog.text


def test_a_bad_variable_never_appears_in_the_log(monkeypatch, caplog) -> None:
    monkeypatch.setenv(_ENV, "valor-secreto-roto")
    sig_mod._reset_warnings_for_tests()
    with caplog.at_level(logging.WARNING):
        assert sig_mod.sign_registration("3-AAAA", "", datetime.now(timezone.utc)) is None
    assert "valor-secreto-roto" not in caplog.text
    assert _ENV in caplog.text


@pytest.mark.parametrize("bad", ["a|b", "x" * 129, "con espacio"])
def test_an_invalid_master_key_id_is_not_signed(monkeypatch, bad: str) -> None:
    monkeypatch.setenv(_ENV, _SEED_B64)
    assert sig_mod.sign_registration("3-AAAA", bad, datetime.now(timezone.utc)) is None


def test_no_registered_at_no_signature(monkeypatch) -> None:
    monkeypatch.setenv(_ENV, _SEED_B64)
    assert sig_mod.sign_registration("3-AAAA", "", None) is None


# --- servicio de registro ----------------------------------------------------


def _fields(result: dict[str, Any]) -> tuple[str, str, str]:
    return result["serial_signature"], result["serial_signature_key_id"], result["registered_at"]


def test_manual_register_returns_the_signature(monkeypatch) -> None:
    monkeypatch.setenv(_ENV, _SEED_B64)
    _mod, svc, users, serial_mod, key, _e = inst._svc()
    uid = inst._user(users)
    serial = serial_mod.generate_serial(key)
    saved = svc.register_manual(uid, serial, "silicon.local", "mac")
    assert saved["success"] is True
    signature, key_id, registered_at = _fields(saved)
    assert key_id == hashlib.sha256(_public_raw()).hexdigest()[:8]
    assert registered_at.endswith("Z")
    _verify(serial, "", registered_at, signature)


def test_ack_of_a_registered_install_carries_the_signature_for_laim(monkeypatch) -> None:
    monkeypatch.setenv(_ENV, _SEED_B64)
    _mod, svc, users, serial_mod, key, _e = inst._svc()
    uid = inst._user(users)
    serial = serial_mod.generate_serial(key)
    pending = svc.propose_from_laim("ana", "ana@laim.example", serial, "box", "linux")
    assert "serial_signature" not in pending
    before = svc.ack_from_laim(serial)
    assert before["registered"] is False and "serial_signature" not in before
    recognized = svc.recognize(uid, pending["item"]["installation_id"])
    signature, _key_id, registered_at = _fields(recognized)
    _verify(serial, "", registered_at, signature)

    ack = svc.ack_from_laim(serial)
    assert ack["registered"] is True
    a_sig, a_key, a_at = _fields(ack)
    assert a_at == registered_at  # la misma fecha en cada ACK: la firma no cambia
    assert a_sig == signature
    _verify(serial, "", a_at, a_sig)

    with_mk = svc.ack_from_laim(serial, master_key_id="mk-01")
    _verify(serial, "mk-01", with_mk["registered_at"], with_mk["serial_signature"])


def test_without_the_variable_the_register_is_as_today(monkeypatch, caplog) -> None:
    monkeypatch.delenv(_ENV, raising=False)
    sig_mod._reset_warnings_for_tests()
    _mod, svc, users, serial_mod, key, _e = inst._svc()
    uid = inst._user(users)
    serial = serial_mod.generate_serial(key)
    with caplog.at_level(logging.WARNING):
        saved = svc.register_manual(uid, serial, "h", "windows")
    assert saved["success"] is True
    assert "serial_signature" not in saved and "serial_signature_key_id" not in saved
    ack = svc.ack_from_laim(serial)
    assert ack == {"success": True, "registered": True, "status": "registered"}


def test_the_ack_route_passes_the_master_key_id_from_the_envelope() -> None:
    source = (_TESTS.parent / "router_laim_installations.py").read_text(encoding="utf-8")
    assert 'master_key_id=str(plain.get("master_key_id") or "")' in source
