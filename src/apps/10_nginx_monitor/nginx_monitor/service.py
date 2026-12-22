"""Proceso único: sigue el log JSON, consulta stub_status y sirve la API.

Pensado para copiarse a otro proyecto que publique con nginx: un
contenedor, un volumen /data/nginx_monitor y el log monitor.json.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCK = threading.Lock()
PROC = os.environ.get("NGINX_MONITOR_PROC", "/proc")

from nginx_monitor import waf
from nginx_monitor.parse import APPS, load_visitor_salt, parse_line, parse_stub, visitor_of
from nginx_monitor.store import (
    ack_waf, connect, due_waf, enqueue_waf, insert_requests, insert_status, list_errors, purge,
    retry_waf, stats, waf_backlog,
)

DB = os.environ.get("NGINX_MONITOR_DB", "/data/nginx_monitor/nginx.db")
LOG = os.environ.get("NGINX_MONITOR_LOG", "/var/log/nginx/monitor.json")
STATUS_URL = os.environ.get("NGINX_STATUS_URL", "http://nginx:8088/nginx_status")
LISTEN = os.environ.get("NGINX_MONITOR_LISTEN", "0.0.0.0:8096")
OFFSET = os.environ.get("NGINX_MONITOR_OFFSET", "")
# WAF (migración 039 de anewhope). Sin WAF_LOG no se sigue ningún registro de
# auditoría ni se envía nada.
WAF_LOG = os.environ.get("NGINX_MONITOR_WAF_LOG", "")
WAF_STATE = os.environ.get("NGINX_MONITOR_WAF_STATE", "/etc/nginx/modsec/waf_state.json")
WAF_SINK = os.environ.get("NGINX_MONITOR_WAF_SINK", "")
ENVIRONMENT = os.environ.get("NGINX_MONITOR_ENVIRONMENT", "")


def _offset_path() -> str:
    if OFFSET:
        return OFFSET
    return os.path.join(os.path.dirname(DB) or ".", "monitor.offset")


def read_host() -> tuple[float, float]:
    """CPU y RAM del host si /proc está montado. Si no, ceros."""
    try:
        with open(os.path.join(PROC, "meminfo"), encoding="utf-8") as fh:
            mem = {}
            for line in fh:
                key, _, rest = line.partition(":")
                mem[key] = int(rest.strip().split()[0])
        total = mem.get("MemTotal", 0)
        avail = mem.get("MemAvailable", total)
        mem_pct = round(100 * (total - avail) / total, 1) if total else 0.0
    except OSError:
        mem_pct = 0.0
    try:
        def snap():
            with open(os.path.join(PROC, "stat"), encoding="utf-8") as fh:
                parts = fh.readline().split()[1:]
            nums = [int(x) for x in parts]
            idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
            return sum(nums), idle
        a, b = snap(), None
        time.sleep(0.2)
        b = snap()
        total = b[0] - a[0]
        idle = b[1] - a[1]
        cpu = round(100 * (total - idle) / total, 1) if total else 0.0
    except OSError:
        cpu = 0.0
    return cpu, mem_pct


def follow(conn) -> None:
    path = _offset_path()
    pos = 0
    if os.path.exists(path):
        try:
            pos = int(open(path, encoding="utf-8").read().strip() or "0")
        except ValueError:
            pos = 0
    pending: list[dict] = []
    waf_pos = _read_offset(_waf_offset_path())
    last_flush = time.time()
    last_status = 0.0
    last_purge = 0.0
    while True:
        if os.path.exists(LOG):
            size = os.path.getsize(LOG)
            if pos > size:
                pos = 0
            with open(LOG, encoding="utf-8", errors="replace") as fh:
                fh.seek(pos)
                blocked = []
                for line in fh:
                    row = parse_line(line)
                    if row:
                        pending.append(row)
                    if WAF_LOG and '"waf_bl":"1"' in line:
                        event = waf.blocklist_event(line, visitor_of, waf.read_state(WAF_STATE))
                        if event:
                            blocked.append(event)
                pos = fh.tell()
            if blocked:
                with LOCK:
                    enqueue_waf(conn, blocked)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(str(pos))
        if WAF_LOG:
            waf_pos = follow_waf(conn, waf_pos)
        now = time.time()
        if pending and now - last_flush >= 2:
            with LOCK:
                insert_requests(conn, pending)
            pending.clear()
            last_flush = now
        if now - last_status >= 15:
            sample_status(conn)
            last_status = now
        if now - last_purge >= 3600:
            with LOCK:
                purge(conn)
            last_purge = now
        time.sleep(1)


def _waf_offset_path() -> str:
    return os.path.join(os.path.dirname(DB) or ".", "modsec_audit.offset")


def _read_offset(path: str) -> int:
    try:
        with open(path, encoding="utf-8") as fh:
            return int(fh.read().strip() or "0")
    except (OSError, ValueError):
        return 0


def follow_waf(conn, pos: int, log: str | None = None, offset_path: str | None = None,
               secret: str | None = None, state_path: str | None = None) -> int:
    """Lee las líneas nuevas del registro de auditoría y las deja en la cola.

    Si el fichero encoge (rotación con copytruncate), vuelve al principio.
    El offset solo avanza tras dejar los eventos en la cola: nada se pierde
    si el proceso muere a mitad.
    """
    log = log or WAF_LOG
    offset_path = offset_path or _waf_offset_path()
    secret = secret if secret is not None else os.environ.get("LAIM_SUPPORT_SECRET", "")
    if not log or not os.path.exists(log):
        return pos
    if not secret:
        return pos  # sin secreto no se puede cifrar el valor: se espera
    if pos > os.path.getsize(log):
        pos = 0
    state = waf.read_state(state_path or WAF_STATE)
    events = []
    with open(log, encoding="utf-8", errors="replace") as fh:
        fh.seek(pos)
        while True:
            line = fh.readline()
            if not line or not line.endswith("\n"):
                break  # línea a medio escribir: la siguiente vuelta
            event = waf.parse_audit(line, secret, visitor_of, state)
            if event:
                events.append(event)
            pos = fh.tell()
    if events:
        with LOCK:
            enqueue_waf(conn, events)
    with open(offset_path, "w", encoding="utf-8") as fh:
        fh.write(str(pos))
    return pos


def send_waf(conn, sink: str | None = None, secret: str | None = None, environment: str | None = None,
             now: float | None = None, opener=urllib.request.urlopen) -> dict:
    """Entrega un lote a middleware (→ broker → backend_core). Reintenta si falla."""
    sink = sink if sink is not None else WAF_SINK
    secret = secret if secret is not None else os.environ.get("LAIM_SUPPORT_SECRET", "")
    environment = environment if environment is not None else ENVIRONMENT
    now = now if now is not None else time.time()
    if not sink or not secret or not environment:
        return {"sent": 0, "reason": "sin destino, secreto o entorno"}
    with LOCK:
        due = due_waf(conn, now)
    if not due:
        return {"sent": 0}
    ids = [i for i, _ in due]
    body = json.dumps({"entorno": environment, "events": [e for _, e in due]}).encode("utf-8")
    req = urllib.request.Request(sink, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + waf.mint_ingest_token(secret, int(now)),
        "X-Laim-Caller": "nginx_monitor",
        "X-Client-App": "nginx_monitor",
    })
    try:
        with opener(req, timeout=20) as resp:
            result = json.loads(resp.read() or b"{}")
    except (OSError, ValueError) as exc:
        with LOCK:
            retry_waf(conn, ids, now)
        # Nunca el cuerpo ni el token en el log: solo el tipo de fallo.
        print(f"nginx_monitor: entrega WAF pendiente ({type(exc).__name__}), {len(ids)} eventos en cola", flush=True)
        return {"sent": 0, "retry": len(ids)}
    with LOCK:
        ack_waf(conn, ids)
    return {"sent": len(ids), "stored": result.get("stored", 0), "duplicates": result.get("duplicates", 0),
            "rejected": result.get("rejected", 0)}


def deliver(conn) -> None:
    while True:
        try:
            send_waf(conn)
        except Exception as exc:  # noqa: BLE001 - el hilo nunca muere
            print(f"nginx_monitor: entrega WAF con error {type(exc).__name__}", flush=True)
        time.sleep(5)


def sample_status(conn) -> None:
    body = ""
    try:
        with urllib.request.urlopen(STATUS_URL, timeout=3) as resp:
            body = resp.read().decode("utf-8", "replace")
    except OSError:
        body = ""
    parsed = parse_stub(body) if body else None
    cpu, mem = read_host()
    row = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
        "active": 0, "reading": 0, "writing": 0, "waiting": 0,
        "accepts": 0, "handled": 0, "requests": 0,
        "cpu_pct": cpu, "mem_pct": mem,
    }
    if parsed:
        row.update(parsed)
    with LOCK:
        insert_status(conn, row)


class Handler(BaseHTTPRequestHandler):
    conn = None

    def log_message(self, fmt, *args):
        return

    def _send(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/health":
            with LOCK:
                backlog = waf_backlog(self.conn)
            self._send(200, {"ok": True, "database": "nginx", "waf_backlog": backlog})
            return
        if path == "/api/v1/waf/state":
            # Estado del WAF que nginx cargó (sin secretos): modo, paranoia,
            # umbral, sha de las reglas, commit y hora. Para Entornos, Modsec
            # Rules y la sonda de laim_nagios.
            with LOCK:
                backlog = waf_backlog(self.conn)
            self._send(200, {"enabled": bool(WAF_LOG), "state": waf.read_state(WAF_STATE), "backlog": backlog})
            return
        query = self.path.split("?", 1)[1] if "?" in self.path else ""
        app = _app_from_query(query)
        if path == "/api/v1/errors":
            if app not in APPS:
                self._send(400, {"error": "aplicación desconocida"})
                return
            with LOCK:
                payload = {"errors": list_errors(self.conn, app)}
            self._send(200, payload)
            return
        if path != "/api/v1/stats":
            self._send(404, {"error": "no encontrado"})
            return
        if app not in APPS:
            self._send(400, {"error": "aplicación desconocida"})
            return
        with LOCK:
            payload = stats(self.conn, app)
        self._send(200, payload)


def _app_from_query(query: str) -> str:
    app = "laimweb"
    for part in query.split("&"):
        if part.startswith("app="):
            app = part.split("=", 1)[1]
    return app


def main() -> None:
    conn = connect(DB)
    load_visitor_salt(os.path.join(os.path.dirname(DB) or ".", "visitor.salt"))
    Handler.conn = conn
    threading.Thread(target=follow, args=(conn,), daemon=True).start()
    if WAF_LOG:
        threading.Thread(target=deliver, args=(conn,), daemon=True).start()
    host, _, port = LISTEN.rpartition(":")
    server = ThreadingHTTPServer((host or "0.0.0.0", int(port or "8096")), Handler)
    server.serve_forever()
