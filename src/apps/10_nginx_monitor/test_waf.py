"""Colector: registro de auditoría REAL de ModSecurity 3.0.19 + CRS 4.25.2 → eventos.

Las fixtures de testdata/modsec_audit/ las escribió la prueba con el motor real
(anh_ansible_environments test/test_nginx_modsec_engine.py, WAF_CAPTURE_FIXTURES)
en DetectionOnly y en On, con el mismo main.conf que genera el rol.
"""

import base64
import hashlib
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from nginx_monitor import parse, waf
from nginx_monitor.service import follow_waf, send_waf
from nginx_monitor.store import connect, due_waf, waf_backlog

DATA = Path(__file__).resolve().parent / "testdata" / "modsec_audit"
SECRET = "secreto-colector"
STATE = {"mode": "On", "rules_sha256": "ab" * 32}


def decrypt(env):
    key = waf.hkdf_sha256(SECRET.encode(), waf.WAF_VALUE_INFO)
    return AESGCM(key).decrypt(base64.b64decode(env["iv"]), base64.b64decode(env["ct"]), None).decode()


def audits(mode):
    return [line for line in (DATA / f"{mode}_modsec_audit.json").read_text().splitlines() if line.strip()]


class ParseAuditTest(unittest.TestCase):
    def events(self, mode):
        return [e for e in (waf.parse_audit(l, SECRET, parse.visitor_of, STATE) for l in audits(mode)) if e]

    def test_on_blocks_and_detection_only_is_suspicious(self):
        on = [e for e in self.events("on") if e["path"] != "/ping"]
        det = [e for e in self.events("detectiononly") if e["path"] != "/ping"]
        self.assertTrue(on and det)
        self.assertEqual({e["accion"] for e in on}, {"bloqueada"})
        self.assertEqual({e["status"] for e in on}, {403})
        self.assertEqual({e["accion"] for e in det}, {"sospechosa"})

    def test_categories_apps_and_anomaly(self):
        events = self.events("detectiononly")
        sqli = next(e for e in events if e["path"].startswith("/attack-") and e["categoria"] == "attack-sqli")
        self.assertEqual(sqli["app"], "frontend")
        self.assertGreaterEqual(sqli["anomalia"], 5)
        env = next(e for e in events if e["path"].startswith("/.env"))
        self.assertEqual(env["app"], "laimweb")
        self.assertIn(env["categoria"], ("attack-lfi", "attack-scanner"))
        ids = {r["rule_id"] for r in env["rules"]}
        self.assertIn(140002, ids)

    def test_everything_is_kept_but_encrypted(self):
        for event in self.events("detectiononly"):
            raw = json.dumps(event)
            self.assertNotIn("?q=", raw)  # la URI con query solo cifrada
            self.assertNotIn("<script>", raw)
            self.assertEqual(set(event["uri_cifrada"]), {"v", "k", "iv", "ct"})
            self.assertIn(event["path"].split("/")[1] or "", decrypt(event["uri_cifrada"]))
            for rule in event["rules"]:
                if rule["valor_cifrado"]:
                    plain = decrypt(rule["valor_cifrado"])
                    self.assertEqual(hashlib.sha256(plain.encode()).hexdigest(), rule["valor_sha256"])
        xss = next(e for e in self.events("detectiononly") if e["categoria"] == "attack-xss" and e["path"].startswith("/attack-"))
        values = [decrypt(r["valor_cifrado"]) for r in xss["rules"] if r["valor_cifrado"]]
        self.assertTrue(any("<script>alert(1)</script>" in v for v in values))

    def test_sensitive_variable_is_marked_not_hidden(self):
        line = json.dumps({"transaction": {
            "client_ip": "45.33.32.7", "time_stamp": "Tue Dec 22 13:33:31 2026", "host_port": 443,
            "unique_id": "rid-sens", "is_interrupted": False,
            "request": {"method": "POST", "hostname": "www.laim.app", "uri": "/api/login"},
            "response": {"http_code": 200},
            "messages": [{"message": "SQL Injection", "details": {
                "ruleId": "942100", "data": "Matched Data: s&1c found within ARGS:password: Hunter2' OR 1=1--",
                "match": "detected SQLi using libinjection.", "severity": "2", "tags": ["attack-sqli"], "file": "/x/REQUEST-942.conf"}}]}})
        event = waf.parse_audit(line, SECRET, parse.visitor_of, STATE)
        rule = event["rules"][0]
        self.assertEqual(rule["variable"], "ARGS:password")
        self.assertTrue(rule["campo_sensible"])
        self.assertIn("Hunter2' OR 1=1--", decrypt(rule["valor_cifrado"]))
        self.assertNotIn("Hunter2", json.dumps(event))
        self.assertEqual(event["ip"], "45.33.32.7")
        self.assertNotIn("45.33.32.7", event["visitor"])

    def test_cut_line_and_no_messages_are_ignored(self):
        self.assertIsNone(waf.parse_audit(audits("on")[0][:80], SECRET, parse.visitor_of, STATE))
        self.assertIsNone(waf.parse_audit('{"transaction":{"messages":[]}}', SECRET, parse.visitor_of, STATE))

    def test_blocklist_line_from_monitor(self):
        line = next(l for l in (DATA / "on_monitor.json").read_text().splitlines() if '"waf_bl":"1"' in l)
        event = waf.blocklist_event(line, parse.visitor_of, STATE)
        self.assertEqual((event["accion"], event["origen"], event["categoria"]), ("bloqueada", "lista_negra", "lista_negra"))
        self.assertEqual(event["status"], 403)
        self.assertIsNone(waf.blocklist_event(line.replace('"waf_bl":"1"', '"waf_bl":"0"'), parse.visitor_of, STATE))


class VisitorTest(unittest.TestCase):
    def test_visitor_is_salted_hmac_not_plain_sha256(self):
        with tempfile.TemporaryDirectory() as tmp:
            salt_path = os.path.join(tmp, "visitor.salt")
            salt = parse.load_visitor_salt(salt_path)
            self.assertEqual(os.stat(salt_path).st_mode & 0o777, 0o600)
            self.assertEqual(parse.load_visitor_salt(salt_path), salt)
            ip = "203.0.113.8"
            self.assertNotEqual(parse.visitor_of(ip), hashlib.sha256(ip.encode()).hexdigest()[:16])
            self.assertNotIn(hashlib.sha256(ip.encode()).hexdigest()[:16], parse.visitor_of(ip))


class FollowAndSendTest(unittest.TestCase):
    def test_follow_enqueues_once_and_survives_partial_lines_and_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(os.path.join(tmp, "nginx.db"))
            log = os.path.join(tmp, "modsec_audit.json")
            off = os.path.join(tmp, "off")
            lines = audits("detectiononly")
            with open(log, "w") as fh:
                fh.write("\n".join(lines[:3]) + "\n" + lines[3][:50])
            pos = follow_waf(conn, 0, log=log, offset_path=off, secret=SECRET, state_path="/nonexistent")
            first = waf_backlog(conn)
            pos = follow_waf(conn, pos, log=log, offset_path=off, secret=SECRET, state_path="/nonexistent")
            self.assertEqual(waf_backlog(conn), first)
            with open(log, "a") as fh:
                fh.write(lines[3][50:] + "\n")
            pos = follow_waf(conn, pos, log=log, offset_path=off, secret=SECRET, state_path="/nonexistent")
            self.assertGreater(waf_backlog(conn), first)
            with open(log, "w") as fh:  # rotación con copytruncate
                fh.write(lines[0] + "\n")
            follow_waf(conn, pos, log=log, offset_path=off, secret=SECRET, state_path="/nonexistent")
            self.assertEqual(int(open(off).read()), len(lines[0]) + 1)

    def test_no_secret_means_no_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(os.path.join(tmp, "nginx.db"))
            log = os.path.join(tmp, "a.json")
            Path(log).write_text("\n".join(audits("on")) + "\n")
            self.assertEqual(follow_waf(conn, 0, log=log, offset_path=os.path.join(tmp, "o"), secret=""), 0)
            self.assertEqual(waf_backlog(conn), 0)

    def test_send_authenticates_retries_and_acks(self):
        received = []

        class Fake(BaseHTTPRequestHandler):
            fail = True

            def log_message(self, *a):
                return

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received.append((dict(self.headers), json.loads(body)))
                if Fake.fail:
                    Fake.fail = False
                    self.send_response(503)
                    self.end_headers()
                    return
                out = json.dumps({"success": True, "stored": 2}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        server = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        sink = f"http://127.0.0.1:{server.server_port}/laim/waf/events"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                conn = connect(os.path.join(tmp, "nginx.db"))
                log = os.path.join(tmp, "a.json")
                Path(log).write_text("\n".join(audits("on")[:2]) + "\n")
                follow_waf(conn, 0, log=log, offset_path=os.path.join(tmp, "o"), secret=SECRET, state_path="/x")
                n = waf_backlog(conn)
                out = send_waf(conn, sink=sink, secret=SECRET, environment="pre", now=1000.0)
                self.assertEqual(out["retry"], n)
                self.assertEqual(due_waf(conn, 1001.0), [])  # espera antes de reintentar
                out = send_waf(conn, sink=sink, secret=SECRET, environment="pre", now=2000.0)
                self.assertEqual(out["sent"], n)
                self.assertEqual(waf_backlog(conn), 0)
                headers, body = received[-1]
                self.assertEqual(headers["X-Laim-Caller"], "nginx_monitor")
                self.assertTrue(headers["Authorization"].startswith("Bearer "))
                self.assertEqual(body["entorno"], "pre")
                self.assertEqual(len(body["events"]), n)
        finally:
            server.shutdown()


class CompatibleWithBackendTest(unittest.TestCase):
    def test_token_and_envelope_match_anewhope_shared_code(self):
        import importlib.util
        import sys

        sec = Path(__file__).resolve().parents[2] / "2_shared_application" / "security" / "laim_waf_auth.py"
        spec = importlib.util.spec_from_file_location("laim_waf_auth_collector_t", sec)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["laim_waf_auth_collector_t"] = mod
        spec.loader.exec_module(mod)
        token = waf.mint_ingest_token(SECRET, 1_700_000_000)
        claims = mod.require_waf_ingest_caller(f"Bearer {token}", "nginx_monitor", "nginx_monitor", secret=SECRET, now=1_700_000_001)
        self.assertEqual(claims["operation"], "waf_ingest")
        env = waf.encrypt_value("valor", SECRET)
        self.assertEqual(mod.decrypt_waf_value(env, SECRET), "valor")
        self.assertEqual(env["k"], mod.key_fingerprint(SECRET))

    def test_the_collector_uses_its_own_secret(self):
        src = (Path(__file__).resolve().parent / "nginx_monitor" / "service.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("LAIM_WAF_SECRET", "")', src)
        self.assertNotIn("LAIM_SUPPORT_SECRET", src)


if __name__ == "__main__":
    unittest.main()
