"""WAF: ingesta, consulta, lista negra, solicitudes y modo (migración 039).

El repositorio se ejecuta de verdad sobre SQLite con el mismo esquema que la
migración (tipos simplificados): el SQL del repositorio es portable a propósito.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text

_APP = Path(__file__).resolve().parents[1]
_SRC = Path(__file__).resolve().parents[3]


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


svc_mod = _load(_APP / "laim_waf_service.py", "laim_waf_service_test")
repo_mod = _load(_SRC / "2_shared_application/adapters/laim_waf_repository.py", "laim_waf_repository_test")
auth = _load(_SRC / "2_shared_application/security/laim_waf_auth.py", "laim_waf_auth_test_svc")

SECRET = "secreto-de-prueba"
SQLITE_DDL = [
    """CREATE TABLE laim_waf_networks (id INTEGER PRIMARY KEY AUTOINCREMENT, cidr TEXT UNIQUE NOT NULL,
       ip_version INTEGER NOT NULL, ip_inicio BLOB NOT NULL, ip_fin BLOB NOT NULL, pais TEXT NOT NULL DEFAULT 'ZZ',
       rir TEXT NOT NULL DEFAULT '', handle TEXT NOT NULL DEFAULT '', nombre TEXT NOT NULL DEFAULT '',
       fuente TEXT NOT NULL, consultado_en TEXT DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE laim_waf_events (id INTEGER PRIMARY KEY AUTOINCREMENT, entorno TEXT NOT NULL, rid TEXT NOT NULL,
       ts TEXT NOT NULL, app TEXT NOT NULL, host TEXT, port INTEGER, method TEXT, path TEXT, uri_cifrada TEXT, uri_clave TEXT NOT NULL DEFAULT '', status INTEGER,
       accion TEXT NOT NULL CHECK (accion IN ('bloqueada','sospechosa')),
       origen TEXT NOT NULL CHECK (origen IN ('modsecurity','lista_negra')), motor TEXT, reglas_sha256 TEXT,
       ip TEXT NOT NULL, visitor TEXT, pais TEXT, red_id INTEGER REFERENCES laim_waf_networks(id),
       categoria TEXT, anomalia INTEGER, estado TEXT NOT NULL DEFAULT 'nuevo', clasificacion TEXT,
       created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE (entorno, rid))""",
    """CREATE TABLE laim_waf_event_rules (id INTEGER PRIMARY KEY AUTOINCREMENT,
       event_id INTEGER NOT NULL REFERENCES laim_waf_events(id) ON DELETE CASCADE, rule_id INTEGER NOT NULL,
       mensaje TEXT, severidad TEXT, tags TEXT, fase INTEGER, fichero TEXT, variable TEXT, campo_sensible INTEGER,
       valor_cifrado TEXT, valor_clave TEXT NOT NULL DEFAULT '', valor_sha256 TEXT, valor_longitud INTEGER)""",
    """CREATE TABLE laim_waf_blocklist (id INTEGER PRIMARY KEY AUTOINCREMENT, entorno TEXT NOT NULL, cidr TEXT NOT NULL,
       motivo TEXT NOT NULL, alta_por TEXT NOT NULL, alta_en TEXT DEFAULT CURRENT_TIMESTAMP, activa INTEGER NOT NULL DEFAULT 1,
       baja_por TEXT, baja_en TEXT, baja_motivo TEXT, evento_id INTEGER, solicitud_id INTEGER)""",
    """CREATE TABLE laim_waf_block_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, entorno TEXT NOT NULL, cidr TEXT NOT NULL,
       motivo TEXT NOT NULL, solicitado_por TEXT NOT NULL, solicitado_en TEXT DEFAULT CURRENT_TIMESTAMP,
       estado TEXT NOT NULL DEFAULT 'pendiente', resuelto_por TEXT, resuelto_en TEXT, resolucion TEXT, evento_id INTEGER)""",
    """CREATE TABLE laim_waf_mode_changes (id INTEGER PRIMARY KEY AUTOINCREMENT, entorno TEXT NOT NULL,
       solicitado_por TEXT NOT NULL, solicitado_en TEXT DEFAULT CURRENT_TIMESTAMP, modo_anterior TEXT NOT NULL,
       modo_nuevo TEXT NOT NULL, paranoia INTEGER NOT NULL, umbral INTEGER NOT NULL, commit_entornos TEXT NOT NULL DEFAULT '',
       jenkins_build INTEGER, resultado TEXT NOT NULL DEFAULT 'solicitado', detalle TEXT NOT NULL DEFAULT '', resuelto_en TEXT)""",
]


@pytest.fixture
def repo():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _fk(conn, _rec):
        conn.execute("PRAGMA foreign_keys=ON")

    with engine.begin() as conn:
        for ddl in SQLITE_DDL:
            conn.execute(text(ddl))
    return repo_mod.LaimWafRepository(engine)


@pytest.fixture
def svc(repo):
    return svc_mod.LaimWafService(repository=repo, secret_fn=lambda: SECRET, previous_fn=lambda: "", auth=auth)


def _event(rid="r1", ip="203.0.113.7", accion="sospechosa", value="' OR 1=1--", **over):
    base = {
        "rid": rid, "ts": svc_mod._now().strftime("%Y-%m-%dT%H:%M:%S+00:00"), "app": "laimweb",
        "host": "www.laim.app", "port": 443, "method": "POST", "path": "/api/login?x=1", "status": 200,
        "uri_cifrada": auth.encrypt_waf_value("/api/login?token=TOKEN-CENTINELA", SECRET),
        "accion": accion, "origen": "modsecurity", "motor": "DetectionOnly", "reglas_sha256": "ab" * 32,
        "ip": ip, "visitor": "v1", "categoria": "attack-sqli", "anomalia": 10,
        "rules": [{
            "rule_id": 942100, "mensaje": "SQL Injection Attack Detected via libinjection", "severidad": "CRITICAL",
            "tags": ["attack-sqli", "OWASP_CRS"], "fase": 2, "fichero": "/etc/nginx/modsec-base/crs/rules/REQUEST-942.conf",
            "variable": "ARGS:password", "campo_sensible": True,
            "valor_cifrado": auth.encrypt_waf_value(value, SECRET), "valor_sha256": "cd" * 32, "valor_longitud": len(value),
        }],
    }
    base.update(over)
    return base


def test_ingest_is_idempotent_by_rid(svc):
    out = svc.ingest({"entorno": "pre", "events": [_event(), _event()]})
    assert (out["stored"], out["duplicates"]) == (1, 1)
    again = svc.ingest({"entorno": "pre", "events": [_event()]})
    assert again["duplicates"] == 1
    # Mismo rid en otro entorno es otro evento.
    assert svc.ingest({"entorno": "dev", "events": [_event()]})["stored"] == 1


def test_plain_value_is_rejected(svc):
    bad = _event()
    bad["rules"][0]["valor_cifrado"] = "' OR 1=1--"
    out = svc.ingest({"entorno": "pre", "events": [bad, _event(rid="ok", ip="not-an-ip")]})
    assert out["stored"] == 0 and out["rejected"] == 2
    assert "cifrado" in " ".join(out["reasons"])


def test_listing_never_carries_the_value_and_detail_decrypts_it(svc):
    secret_value = "password=Centinela-Clave-9f3a' OR 1=1--"
    svc.ingest({"entorno": "pre", "events": [_event(value=secret_value)]})
    listing = svc.list_events("pre", {})
    assert listing["events"][0]["ip"] == "203.0.113.7"
    assert listing["events"][0]["path"] == "/api/login"
    assert "Centinela" not in repr(listing) and "TOKEN-CENTINELA" not in repr(listing)
    assert "uri_cifrada" not in listing["events"][0]
    assert "valor_cifrado" not in listing["events"][0]["rules"][0]
    detail = svc.event_detail("pre", listing["events"][0]["id"])
    rule = detail["event"]["rules"][0]
    assert rule["valor"] == secret_value
    assert detail["event"]["uri"] == "/api/login?token=TOKEN-CENTINELA"
    assert "uri_cifrada" not in detail["event"]
    assert rule["campo_sensible"] is True
    assert rule["fichero"] == "REQUEST-942.conf"
    assert "valor_cifrado" not in rule


def test_summary_and_attackers(svc):
    svc.ingest({"entorno": "pre", "events": [
        _event("a", "198.51.100.1", "bloqueada"), _event("b", "198.51.100.1", "sospechosa", categoria="attack-xss"),
        _event("c", "192.0.2.9", "bloqueada")]})
    summ = svc.summary("pre", 48)
    assert (summ["total"], summ["bloqueadas"], summ["sospechosas"]) == (3, 2, 1)
    assert len(summ["por_hora"]) == 48
    assert sum(h["bloqueadas"] for h in summ["por_hora"]) == 2
    assert summ["top_ips"][0] == {"ip": "198.51.100.1", "eventos": 2}
    assert summ["top_reglas"][0]["rule_id"] == 942100
    svc.add_block({"entorno": "pre", "cidr": "198.51.100.0/24", "motivo": "escáner", "actor": "perico"})
    att = {a["ip"]: a for a in svc.attackers("pre", 30)["attackers"]}
    assert att["198.51.100.1"]["en_lista_negra"] is True
    assert att["192.0.2.9"]["en_lista_negra"] is False


def test_blocklist_is_logical_and_generates_geo(svc):
    first = svc.add_block({"entorno": "pre", "cidr": "203.0.113.7", "motivo": "fuerza bruta", "actor": "perico"})["block"]
    assert first["cidr"] == "203.0.113.7/32" and first["created"]
    assert svc.add_block({"entorno": "pre", "cidr": "203.0.113.7/32", "motivo": "otra", "actor": "x"})["block"]["created"] is False
    assert svc.blocklist_geo("pre")["lines"] == ["203.0.113.7/32 1;"]
    out = svc.remove_block(first["id"], {"entorno": "pre", "actor": "perico", "motivo": "falso positivo"})
    assert out["block"]["activa"] == 0 and out["block"]["baja_por"] == "perico"
    assert svc.blocklist_geo("pre")["lines"] == []
    assert len(svc.blocklist("pre")["blocklist"]) == 1  # nunca se borra
    with pytest.raises(svc_mod.WafValidationError):
        svc.add_block({"entorno": "pre", "cidr": "0.0.0.0/0", "motivo": "todo", "actor": "x"})
    with pytest.raises(svc_mod.WafValidationError):
        svc.add_block({"entorno": "pre", "cidr": "1.2.3.4", "motivo": "", "actor": "x"})


def test_request_approved_creates_block_once(svc):
    req = svc.request_block({"entorno": "pre", "cidr": "192.0.2.0/24", "motivo": "ataques", "actor": "ana"})["request"]
    out = svc.resolve_request(req["id"], {"entorno": "pre", "estado": "aprobada", "actor": "perico", "resolucion": "ok"})
    assert out["block"]["cidr"] == "192.0.2.0/24" and out["block"]["solicitud_id"] == req["id"]
    again = svc.resolve_request(req["id"], {"entorno": "pre", "estado": "rechazada", "actor": "x", "resolucion": "no"})
    assert again["http_status"] == 409


def test_mode_change_is_recorded(svc):
    change = svc.request_mode_change({"entorno": "silicon", "actor": "perico", "modo_anterior": "DetectionOnly",
                                      "modo_nuevo": "On", "paranoia": 1, "umbral": 5, "commit": "abc1234"})["change"]
    assert change["resultado"] == "solicitado"
    done = svc.mode_change_result(change["id"], {"entorno": "silicon", "resultado": "aplicado", "jenkins_build": 12,
                                                 "detalle": "reglas cargadas y prueba en 403"})["change"]
    assert done["resultado"] == "aplicado" and done["jenkins_build"] == 12
    with pytest.raises(svc_mod.WafValidationError):
        svc.request_mode_change({"entorno": "silicon", "actor": "p", "modo_anterior": "On", "modo_nuevo": "Off",
                                 "paranoia": 1, "umbral": 5, "commit": "abc1234"})


def test_ip_inherits_country_of_cached_network(svc, repo):
    net = ipaddress.ip_network("203.0.113.0/24")
    red = repo.add_network({"cidr": str(net), "ip_version": 4, "ip_inicio": net.network_address.packed,
                            "ip_fin": net.broadcast_address.packed, "pais": "ES", "rir": "ripe",
                            "handle": "NET-TEST", "nombre": "Red de prueba", "fuente": "rdap"})
    svc.ingest({"entorno": "pre", "events": [_event("g1", "203.0.113.50")]})
    ev = svc.list_events("pre", {})["events"][0]
    assert ev["pais"] == "ES" and ev["red_id"] == red


RDAP_SAMPLE = {
    "handle": "45.33.32.0 - 45.33.32.255", "name": "LINODE-TEST", "country": "US",
    "startAddress": "45.33.32.0", "endAddress": "45.33.32.255",
    "cidr0_cidrs": [{"v4prefix": "45.33.32.0", "length": 24}],
    "links": [{"href": "https://rdap.arin.net/ip/45.33.32.0/24"}],
}


def test_geo_resolves_once_per_network_and_never_blocks(repo, svc):
    svc.ingest({"entorno": "pre", "events": [_event("x1", "45.33.32.7"), _event("x2", "45.33.32.99"),
                                              _event("x3", "192.168.64.10"), _event("x4", "81.2.69.160")]})
    calls = []

    def fetch(ip):
        calls.append(ip)
        if ip.startswith("81.2."):
            raise TimeoutError("rdap caído")
        return RDAP_SAMPLE

    out = svc_mod.resolve_pending_geo(repo, fetch, sleep=lambda _s: None)
    assert sorted(calls) == ["45.33.32.7", "81.2.69.160"]  # 45.33.32.99 sale de la caché de su red
    assert out == {"cache": 1, "rdap": 1, "reservada": 1, "fallos": 1}
    by_ip = {e["ip"]: e["pais"] for e in svc.list_events("pre", {})["events"]}
    assert by_ip == {"45.33.32.7": "US", "45.33.32.99": "US", "192.168.64.10": "ZZ", "81.2.69.160": None}
    assert repo.pending_geo_ips(10) == ["81.2.69.160"]


def test_rotation_reencrypts_everything_and_never_loses_a_value(repo):
    old = svc_mod.LaimWafService(repository=repo, secret_fn=lambda: "viejo", previous_fn=lambda: "", auth=auth)
    for i in range(5):
        ev = _event(rid=f"rot{i}", value=f"valor-{i}")
        ev["rules"][0]["valor_cifrado"] = auth.encrypt_waf_value(f"valor-{i}", "viejo")
        ev["uri_cifrada"] = auth.encrypt_waf_value(f"/x?i={i}", "viejo")
        old.ingest({"entorno": "pre", "events": [ev]})
    lost = _event(rid="perdido")
    lost["rules"][0]["valor_cifrado"] = auth.encrypt_waf_value("de otro secreto", "otro")
    lost["uri_cifrada"] = auth.encrypt_waf_value("/y", "viejo")
    out = old.ingest({"entorno": "pre", "events": [lost]})
    assert out["stored"] == 1 and out["unreadable_values"] == 1  # se guarda igual y se informa

    new = svc_mod.LaimWafService(repository=repo, secret_fn=lambda: "nuevo", previous_fn=lambda: "viejo", auth=auth)
    before = svc_mod.rotation_status(new)
    assert (before["actual"], before["anterior"], before["otra"]) == (0, 11, 1)
    first = svc_mod.reencrypt(new, batch=2, max_batches=3)
    assert first["complete"] is False and first["reencrypted"] == 5
    second = svc_mod.reencrypt(new, batch=2, max_batches=50)
    assert second["reencrypted"] == 6 and second["unreadable"] == 1 and second["unreadable_ids"]
    after = svc_mod.rotation_status(new)
    assert (after["actual"], after["anterior"], after["otra"]) == (11, 0, 1)
    again = svc_mod.reencrypt(new)
    assert again["reencrypted"] == 0 and again["unreadable"] == 1  # idempotente
    only_new = svc_mod.LaimWafService(repository=repo, secret_fn=lambda: "nuevo", previous_fn=lambda: "", auth=auth)
    ids = [e["id"] for e in only_new.list_events("pre", {})["events"]]
    values = sorted(r["valor"] for i in ids for r in only_new.event_detail("pre", i)["event"]["rules"] if r["valor"])
    assert values == [f"valor-{i}" for i in range(5)]
    assert all(only_new.event_detail("pre", i)["event"]["uri"] for i in ids)
