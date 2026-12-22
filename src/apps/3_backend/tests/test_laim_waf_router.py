"""Rutas del WAF: la ingesta solo con waf_ingest; la gestión solo con support_ops."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

_APP = Path(__file__).resolve().parents[1]
_SRC = Path(__file__).resolve().parents[3]
SECRET = "secreto-de-prueba"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("LAIM_SUPPORT_SECRET", "secreto-de-soporte")
    monkeypatch.setenv("LAIM_WAF_SECRET", SECRET)
    monkeypatch.setenv("LAIM_WAF_SECRET_PREVIOUS", "")
    monkeypatch.setenv("LAIM_WAF_GEOIP", "0")
    tests = _load(_APP / "tests/test_laim_waf_service.py", "waf_service_tests_for_router")
    from sqlalchemy import create_engine, text

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=__import__("sqlalchemy.pool", fromlist=["StaticPool"]).StaticPool)
    with engine.begin() as conn:
        for ddl in tests.SQLITE_DDL:
            conn.execute(text(ddl))
    router_mod = _load(_APP / "router_laim_waf.py", "router_laim_waf_test")
    repo = tests.repo_mod.LaimWafRepository(engine)
    router_mod._service = router_mod._svc_mod.LaimWafService(repository=repo, auth=router_mod._waf_auth)
    app = FastAPI()
    app.include_router(router_mod.ingest_router)
    app.include_router(router_mod.router)
    return TestClient(app), tests


def _waf_headers(tests):
    token = tests.auth.mint_waf_ingest_token(SECRET)
    return {"Authorization": f"Bearer {token}", "X-Laim-Caller": "nginx_monitor", "X-Client-App": "nginx_monitor"}


def _support_headers():
    sup = _load(_SRC / "2_shared_application/security/laim_support_auth.py", "laim_support_auth_router_t")
    token = sup.mint_support_token("secreto-de-soporte")
    return {"Authorization": f"Bearer {token}", "X-Laim-Caller": "laim_maintenance", "X-Client-App": "laim_maintenance"}


def test_ingest_needs_the_waf_token(client):
    http, tests = client
    body = {"entorno": "pre", "events": [tests._event()]}
    assert http.post("/laim/waf/events", json=body, headers=_support_headers()).status_code == 401
    ok = http.post("/laim/waf/events", json=body, headers=_waf_headers(tests))
    assert ok.status_code == 200 and ok.json()["stored"] == 1


def test_support_routes_need_support_token_and_only_detail_has_the_value(client):
    http, tests = client
    http.post("/laim/waf/events", json={"entorno": "pre", "events": [tests._event(value="Centinela-Valor")]},
              headers=_waf_headers(tests))
    assert http.get("/laim/support/waf/events?entorno=pre", headers=_waf_headers(tests)).status_code == 401
    listing = http.get("/laim/support/waf/events?entorno=pre", headers=_support_headers())
    assert listing.status_code == 200 and "Centinela-Valor" not in listing.text
    event_id = listing.json()["events"][0]["id"]
    detail = http.get(f"/laim/support/waf/events/{event_id}?entorno=pre", headers=_support_headers())
    assert detail.json()["event"]["rules"][0]["valor"] == "Centinela-Valor"
    assert "Centinela-Valor" not in http.get("/laim/support/waf/summary?entorno=pre", headers=_support_headers()).text
    assert http.get("/laim/support/waf/events/999?entorno=pre", headers=_support_headers()).status_code == 404
    assert http.get("/laim/support/waf/events?entorno=prod", headers=_support_headers()).status_code == 400


def test_blocklist_routes(client):
    http, _tests = client
    h = _support_headers()
    created = http.post("/laim/support/waf/blocklist", json={"entorno": "pre", "cidr": "45.33.32.7", "motivo": "x", "actor": "perico"}, headers=h)
    assert created.status_code == 200
    assert http.get("/laim/support/waf/blocklist/geo?entorno=pre", headers=h).json()["lines"] == ["45.33.32.7/32 1;"]
    assert http.post("/laim/support/waf/blocklist", json={"entorno": "pre", "cidr": "nope", "motivo": "x", "actor": "p"}, headers=h).status_code == 400


def test_rotation_routes(client):
    http, tests = client
    http.post("/laim/waf/events", json={"entorno": "pre", "events": [tests._event()]}, headers=_waf_headers(tests))
    st = http.get("/laim/support/waf/rotation", headers=_support_headers())
    assert st.status_code == 200 and st.json()["actual"] == 2
    assert http.post("/laim/support/waf/rotation/reencrypt", json={}, headers=_support_headers()).status_code == 400
    ok = http.post("/laim/support/waf/rotation/reencrypt", json={"confirm": True}, headers=_support_headers())
    assert ok.status_code == 200 and ok.json()["pending"] == 0
    assert http.post("/laim/support/waf/rotation/reencrypt", json={"confirm": True}, headers=_waf_headers(tests)).status_code == 401


def test_ingest_never_accepts_the_support_secret(client):
    http, tests = client
    sup = _load(_SRC / "2_shared_application/security/laim_support_auth.py", "laim_support_auth_router_t2")
    forged = tests.auth.mint_waf_ingest_token("secreto-de-soporte")
    h = {"Authorization": f"Bearer {forged}", "X-Laim-Caller": "nginx_monitor", "X-Client-App": "nginx_monitor"}
    assert http.post("/laim/waf/events", json={"entorno": "pre", "events": []}, headers=h).status_code == 401
