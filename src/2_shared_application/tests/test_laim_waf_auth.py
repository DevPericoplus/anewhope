"""Canal de ingesta del WAF: colector nginx_monitor → backend_core.

Mismo secreto que el canal de soporte (LAIM_SUPPORT_SECRET), pero otra
operación (waf_ingest), otro caller (nginx_monitor) y otra clave AES para el
valor del ataque (HKDF info laim-waf-value-v1). Un token de soporte no vale
para la ingesta ni al revés.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SEC = Path(__file__).resolve().parents[1] / "security"


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, _SEC / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


SECRET = "waf-secret-test"


def test_ingest_token_roundtrip_and_caller() -> None:
    waf = _load("laim_waf_auth_t1", "laim_waf_auth.py")
    token = waf.mint_waf_ingest_token(SECRET, now=1_700_000_000)
    claims = waf.require_waf_ingest_caller(
        f"Bearer {token}", "nginx_monitor", "nginx_monitor", secret=SECRET, now=1_700_000_005
    )
    assert claims["operation"] == "waf_ingest"
    assert claims["caller"] == "nginx_monitor"
    with pytest.raises(waf.WafAuthError):
        waf.require_waf_ingest_caller(f"Bearer {token}", "laim_maintenance", "nginx_monitor", secret=SECRET)
    with pytest.raises(waf.WafAuthError):
        waf.require_waf_ingest_caller(f"Bearer {token}", "nginx_monitor", "nginx_monitor", secret="otra")


def test_support_token_never_ingests_and_ingest_token_never_supports() -> None:
    waf = _load("laim_waf_auth_t2", "laim_waf_auth.py")
    sup = _load("laim_support_auth_t2", "laim_support_auth.py")
    support_token = sup.mint_support_token(SECRET)
    with pytest.raises(waf.WafAuthError):
        waf.require_waf_ingest_caller(f"Bearer {support_token}", "nginx_monitor", "nginx_monitor", secret=SECRET)
    ingest_token = waf.mint_waf_ingest_token(SECRET)
    with pytest.raises(sup.SupportAuthError):
        sup.require_support_caller(f"Bearer {ingest_token}", "laim_maintenance", "laim_maintenance", secret=SECRET)


def test_value_is_encrypted_with_its_own_key() -> None:
    waf = _load("laim_waf_auth_t3", "laim_waf_auth.py")
    sup = _load("laim_support_auth_t3", "laim_support_auth.py")
    env = waf.encrypt_waf_value("' OR 1=1--", SECRET)
    assert "' OR 1=1--" not in str(env)
    assert waf.decrypt_waf_value(env, SECRET) == "' OR 1=1--"
    with pytest.raises(sup.SupportAuthError):
        sup.decrypt_support_payload(env, SECRET)
    assert waf.derive_waf_value_key(SECRET) != sup.derive_support_aes_key(SECRET)
    assert env["k"] == waf.key_fingerprint(SECRET) and SECRET not in env["k"]


def test_own_secret_and_rotation(monkeypatch) -> None:
    waf = _load("laim_waf_auth_t4", "laim_waf_auth.py")
    monkeypatch.setenv("LAIM_SUPPORT_SECRET", "soporte")
    monkeypatch.delenv("LAIM_WAF_SECRET", raising=False)
    monkeypatch.delenv("LAIM_WAF_SECRET_PREVIOUS", raising=False)
    assert waf.waf_secret() == ""  # nunca cae al secreto de soporte
    with pytest.raises(waf.WafAuthError):
        waf.require_waf_ingest_caller("Bearer x", "nginx_monitor", "nginx_monitor")
    monkeypatch.setenv("LAIM_WAF_SECRET", "nuevo")
    monkeypatch.setenv("LAIM_WAF_SECRET_PREVIOUS", "viejo")
    old_token = waf.mint_waf_ingest_token("viejo")
    assert waf.require_waf_ingest_caller(f"Bearer {old_token}", "nginx_monitor", "nginx_monitor")["caller"] == "nginx_monitor"
    with pytest.raises(waf.WafAuthError):
        waf.require_waf_ingest_caller(f"Bearer {waf.mint_waf_ingest_token('otro')}", "nginx_monitor", "nginx_monitor")
    value, k = waf.decrypt_with_any(waf.encrypt_waf_value("x", "viejo"), ["nuevo", "viejo"])
    assert (value, k) == ("x", waf.key_fingerprint("viejo"))
    with pytest.raises(waf.WafAuthError):
        waf.decrypt_with_any(waf.encrypt_waf_value("x", "otro"), ["nuevo", "viejo"])
