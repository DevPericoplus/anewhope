"""Repositorio MariaDB del WAF (migración 039).

Solo lo usa backend_core: la ingesta del colector nginx_monitor
(operation=waf_ingest) y las rutas de operador (support_ops desde
laim_maintenance). SQL portable (las pruebas lo ejecutan sobre SQLite): sin
funciones de fecha de MariaDB; las agregaciones por hora se hacen en Python.

Nunca borra filas: no hay purga automática (decisión del usuario,
2026-12-22); la lista negra y las solicitudes tienen alta y baja lógicas.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

EVENT_COLUMNS = (
    "id, entorno, rid, ts, app, host, port, method, path, status, accion, origen, motor, "
    "reglas_sha256, ip, visitor, pais, red_id, categoria, anomalia, estado, clasificacion, created_at"
)
RULE_COLUMNS = (
    "id, event_id, rule_id, mensaje, severidad, tags, fase, fichero, variable, campo_sensible, "
    "valor_cifrado, valor_sha256, valor_longitud"
)


def _row(row: Any) -> dict[str, Any]:
    out = dict(row._mapping)
    for key, value in list(out.items()):
        if isinstance(value, datetime):
            out[key] = value.strftime("%Y-%m-%dT%H:%M:%SZ")
        elif isinstance(value, (bytes, bytearray)):
            out[key] = bytes(value).hex()
        elif isinstance(value, Decimal):
            # SUM()/AVG() de MariaDB llegan como DECIMAL y el JSON los
            # enviaba como texto: laim_maintenance no leía la lista de
            # atacantes (silicon, 2026-12-22).
            out[key] = int(value) if value == value.to_integral_value() else float(value)
    return out


class LaimWafRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._logger = logging.getLogger("LaimWafRepository")

    # --- ingesta ----------------------------------------------------------------
    def insert_event(self, entorno: str, event: dict[str, Any]) -> bool:
        """Inserta un evento y sus reglas. False si (entorno, rid) ya existía."""
        params = {k: event[k] for k in (
            "rid", "ts", "app", "host", "port", "method", "path", "status", "accion", "origen",
            "motor", "reglas_sha256", "ip", "visitor", "categoria", "anomalia")}
        params["entorno"] = entorno
        params["uri_cifrada"] = json.dumps(event["uri_cifrada"]) if event.get("uri_cifrada") else None
        params["uri_clave"] = event.get("uri_clave", "")
        try:
            with self._engine.begin() as conn:
                net = self._network_for(conn, event.get("ip_version", 4), event.get("ip_bytes", b""))
                params["pais"] = net["pais"] if net else None
                params["red_id"] = net["id"] if net else None
                result = conn.execute(
                    text(
                        "INSERT INTO laim_waf_events (entorno, rid, ts, app, host, port, method, path, uri_cifrada, uri_clave, status, "
                        "accion, origen, motor, reglas_sha256, ip, visitor, pais, red_id, categoria, anomalia) "
                        "VALUES (:entorno, :rid, :ts, :app, :host, :port, :method, :path, :uri_cifrada, :uri_clave, :status, :accion, "
                        ":origen, :motor, :reglas_sha256, :ip, :visitor, :pais, :red_id, :categoria, :anomalia)"
                    ),
                    params,
                )
                event_id = result.lastrowid
                for rule in event.get("rules", []):
                    conn.execute(
                        text(
                            "INSERT INTO laim_waf_event_rules (event_id, rule_id, mensaje, severidad, tags, fase, "
                            "fichero, variable, campo_sensible, valor_cifrado, valor_clave, valor_sha256, valor_longitud) "
                            "VALUES (:event_id, :rule_id, :mensaje, :severidad, :tags, :fase, :fichero, :variable, "
                            ":campo_sensible, :valor_cifrado, :valor_clave, :valor_sha256, :valor_longitud)"
                        ),
                        {
                            "event_id": event_id,
                            "rule_id": rule["rule_id"],
                            "mensaje": rule["mensaje"],
                            "severidad": rule["severidad"],
                            "tags": ",".join(rule["tags"]),
                            "fase": rule["fase"],
                            "fichero": rule["fichero"],
                            "variable": rule["variable"],
                            "campo_sensible": 1 if rule["campo_sensible"] else 0,
                            "valor_cifrado": json.dumps(rule["valor_cifrado"]) if rule.get("valor_cifrado") else None,
                            "valor_clave": rule.get("valor_clave", ""),
                            "valor_sha256": rule["valor_sha256"],
                            "valor_longitud": rule["valor_longitud"],
                        },
                    )
            return True
        except IntegrityError:
            return False

    # --- lectura ----------------------------------------------------------------
    def list_events(self, entorno: str, filters: dict[str, Any], limit: int, before_id: int | None) -> list[dict[str, Any]]:
        where = ["entorno = :entorno"]
        params: dict[str, Any] = {"entorno": entorno, "limit": int(limit)}
        for key in ("accion", "categoria", "app", "ip", "origen"):
            if filters.get(key):
                where.append(f"{key} = :{key}")
                params[key] = filters[key]
        if before_id:
            where.append("id < :before_id")
            params["before_id"] = int(before_id)
        sql = f"SELECT {EVENT_COLUMNS} FROM laim_waf_events WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT :limit"
        with self._engine.connect() as conn:
            rows = [_row(r) for r in conn.execute(text(sql), params)]
            ids = [r["id"] for r in rows]
            rules = self._rules_for(conn, ids, with_values=False)
        for row in rows:
            row["rules"] = rules.get(row["id"], [])
        return rows

    def get_event(self, entorno: str, event_id: int) -> dict[str, Any] | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                text(f"SELECT {EVENT_COLUMNS} FROM laim_waf_events WHERE entorno = :entorno AND id = :id"),
                {"entorno": entorno, "id": int(event_id)},
            ).fetchone()
            if row is None:
                return None
            event = _row(row)
            uri = conn.execute(text("SELECT uri_cifrada FROM laim_waf_events WHERE id = :id"), {"id": event["id"]}).scalar()
            event["uri_cifrada"] = json.loads(uri) if uri else None
            event["rules"] = self._rules_for(conn, [event["id"]], with_values=True).get(event["id"], [])
        return event

    def _rules_for(self, conn: Any, ids: list[int], with_values: bool) -> dict[int, list[dict[str, Any]]]:
        if not ids:
            return {}
        marks = ", ".join(f":i{n}" for n in range(len(ids)))
        params = {f"i{n}": v for n, v in enumerate(ids)}
        out: dict[int, list[dict[str, Any]]] = {}
        for r in conn.execute(text(f"SELECT {RULE_COLUMNS} FROM laim_waf_event_rules WHERE event_id IN ({marks}) ORDER BY id"), params):
            item = _row(r)
            item["tags"] = [t for t in (item["tags"] or "").split(",") if t]
            item["campo_sensible"] = bool(item["campo_sensible"])
            raw = item.pop("valor_cifrado")
            if with_values:
                item["valor_cifrado"] = json.loads(raw) if raw else None
            out.setdefault(item["event_id"], []).append(item)
        return out

    def events_since(self, entorno: str, since: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        sql = (
            "SELECT id, ts, app, accion, origen, categoria, ip, pais, path, status FROM laim_waf_events "
            "WHERE entorno = :entorno AND ts >= :since ORDER BY id"
        )
        with self._engine.connect() as conn:
            rows = [_row(r) for r in conn.execute(text(sql), {"entorno": entorno, "since": since})]
            rule_rows = []
            if rows:
                rule_rows = [
                    _row(r)
                    for r in conn.execute(
                        text(
                            "SELECT r.rule_id, r.mensaje FROM laim_waf_event_rules r JOIN laim_waf_events e "
                            "ON e.id = r.event_id WHERE e.entorno = :entorno AND e.ts >= :since"
                        ),
                        {"entorno": entorno, "since": since},
                    )
                ]
        return rows, rule_rows

    def attackers(self, entorno: str, since: str, limit: int) -> list[dict[str, Any]]:
        sql = (
            "SELECT ip, MAX(pais) AS pais, MAX(red_id) AS red_id, COUNT(*) AS eventos, "
            "SUM(CASE WHEN accion = 'bloqueada' THEN 1 ELSE 0 END) AS bloqueadas, "
            "SUM(CASE WHEN accion = 'sospechosa' THEN 1 ELSE 0 END) AS sospechosas, "
            "MIN(ts) AS primero, MAX(ts) AS ultimo "
            "FROM laim_waf_events WHERE entorno = :entorno AND ts >= :since "
            "GROUP BY ip ORDER BY eventos DESC, ip LIMIT :limit"
        )
        with self._engine.connect() as conn:
            rows = [_row(r) for r in conn.execute(text(sql), {"entorno": entorno, "since": since, "limit": int(limit)})]
            nets = {}
            ids = sorted({r["red_id"] for r in rows if r["red_id"]})
            if ids:
                marks = ", ".join(f":n{i}" for i in range(len(ids)))
                for n in conn.execute(
                    text(f"SELECT id, cidr, handle, nombre, rir FROM laim_waf_networks WHERE id IN ({marks})"),
                    {f"n{i}": v for i, v in enumerate(ids)},
                ):
                    nets[n.id] = _row(n)
        for row in rows:
            row["red"] = nets.get(row.pop("red_id"))
        return rows

    # --- lista negra -------------------------------------------------------------
    def blocklist(self, entorno: str, only_active: bool) -> list[dict[str, Any]]:
        sql = "SELECT * FROM laim_waf_blocklist WHERE entorno = :entorno"
        if only_active:
            sql += " AND activa = 1"
        with self._engine.connect() as conn:
            return [_row(r) for r in conn.execute(text(sql + " ORDER BY id DESC"), {"entorno": entorno})]

    def add_block(self, entorno: str, cidr: str, motivo: str, actor: str, evento_id: int | None, solicitud_id: int | None) -> dict[str, Any]:
        with self._engine.begin() as conn:
            existing = conn.execute(
                text("SELECT * FROM laim_waf_blocklist WHERE entorno = :e AND cidr = :c AND activa = 1"),
                {"e": entorno, "c": cidr},
            ).fetchone()
            if existing is not None:
                return {**_row(existing), "created": False}
            result = conn.execute(
                text(
                    "INSERT INTO laim_waf_blocklist (entorno, cidr, motivo, alta_por, activa, evento_id, solicitud_id) "
                    "VALUES (:e, :c, :m, :a, 1, :ev, :so)"
                ),
                {"e": entorno, "c": cidr, "m": motivo, "a": actor, "ev": evento_id, "so": solicitud_id},
            )
            row = conn.execute(text("SELECT * FROM laim_waf_blocklist WHERE id = :id"), {"id": result.lastrowid}).fetchone()
        return {**_row(row), "created": True}

    def deactivate_block(self, entorno: str, block_id: int, actor: str, motivo: str, now: str) -> dict[str, Any] | None:
        with self._engine.begin() as conn:
            row = conn.execute(
                text("SELECT * FROM laim_waf_blocklist WHERE entorno = :e AND id = :id"), {"e": entorno, "id": int(block_id)}
            ).fetchone()
            if row is None:
                return None
            if row.activa:
                conn.execute(
                    text(
                        "UPDATE laim_waf_blocklist SET activa = 0, baja_por = :a, baja_en = :n, baja_motivo = :m "
                        "WHERE id = :id"
                    ),
                    {"a": actor, "n": now, "m": motivo, "id": int(block_id)},
                )
            row = conn.execute(text("SELECT * FROM laim_waf_blocklist WHERE id = :id"), {"id": int(block_id)}).fetchone()
        return _row(row)

    # --- solicitudes de bloqueo ----------------------------------------------------
    def block_requests(self, entorno: str, estado: str | None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM laim_waf_block_requests WHERE entorno = :e"
        params: dict[str, Any] = {"e": entorno}
        if estado:
            sql += " AND estado = :s"
            params["s"] = estado
        with self._engine.connect() as conn:
            return [_row(r) for r in conn.execute(text(sql + " ORDER BY id DESC"), params)]

    def add_block_request(self, entorno: str, cidr: str, motivo: str, actor: str, evento_id: int | None) -> dict[str, Any]:
        with self._engine.begin() as conn:
            result = conn.execute(
                text(
                    "INSERT INTO laim_waf_block_requests (entorno, cidr, motivo, solicitado_por, estado, evento_id) "
                    "VALUES (:e, :c, :m, :a, 'pendiente', :ev)"
                ),
                {"e": entorno, "c": cidr, "m": motivo, "a": actor, "ev": evento_id},
            )
            row = conn.execute(text("SELECT * FROM laim_waf_block_requests WHERE id = :id"), {"id": result.lastrowid}).fetchone()
        return _row(row)

    def resolve_block_request(self, entorno: str, req_id: int, estado: str, actor: str, resolucion: str, now: str) -> dict[str, Any] | None:
        with self._engine.begin() as conn:
            row = conn.execute(
                text("SELECT * FROM laim_waf_block_requests WHERE entorno = :e AND id = :id"),
                {"e": entorno, "id": int(req_id)},
            ).fetchone()
            if row is None:
                return None
            if row.estado != "pendiente":
                return {**_row(row), "already": True}
            conn.execute(
                text(
                    "UPDATE laim_waf_block_requests SET estado = :s, resuelto_por = :a, resuelto_en = :n, "
                    "resolucion = :r WHERE id = :id"
                ),
                {"s": estado, "a": actor, "n": now, "r": resolucion, "id": int(req_id)},
            )
            row = conn.execute(text("SELECT * FROM laim_waf_block_requests WHERE id = :id"), {"id": int(req_id)}).fetchone()
        return _row(row)

    # --- cambios de modo -------------------------------------------------------------
    def mode_changes(self, entorno: str, limit: int) -> list[dict[str, Any]]:
        with self._engine.connect() as conn:
            return [
                _row(r)
                for r in conn.execute(
                    text("SELECT * FROM laim_waf_mode_changes WHERE entorno = :e ORDER BY id DESC LIMIT :l"),
                    {"e": entorno, "l": int(limit)},
                )
            ]

    def add_mode_change(self, entorno: str, data: dict[str, Any]) -> dict[str, Any]:
        with self._engine.begin() as conn:
            result = conn.execute(
                text(
                    "INSERT INTO laim_waf_mode_changes (entorno, solicitado_por, modo_anterior, modo_nuevo, paranoia, "
                    "umbral, commit_entornos, resultado) VALUES (:e, :a, :ma, :mn, :p, :u, :c, 'solicitado')"
                ),
                {"e": entorno, "a": data["actor"], "ma": data["modo_anterior"], "mn": data["modo_nuevo"],
                 "p": data["paranoia"], "u": data["umbral"], "c": data["commit"]},
            )
            row = conn.execute(text("SELECT * FROM laim_waf_mode_changes WHERE id = :id"), {"id": result.lastrowid}).fetchone()
        return _row(row)

    def set_mode_change_result(self, entorno: str, change_id: int, resultado: str, build: int | None, detalle: str, now: str) -> dict[str, Any] | None:
        with self._engine.begin() as conn:
            updated = conn.execute(
                text(
                    "UPDATE laim_waf_mode_changes SET resultado = :r, jenkins_build = :b, detalle = :d, resuelto_en = :n "
                    "WHERE entorno = :e AND id = :id"
                ),
                {"r": resultado, "b": build, "d": detalle, "n": now, "e": entorno, "id": int(change_id)},
            )
            if updated.rowcount == 0:
                return None
            row = conn.execute(text("SELECT * FROM laim_waf_mode_changes WHERE id = :id"), {"id": int(change_id)}).fetchone()
        return _row(row)

    # --- GeoIP por red -------------------------------------------------------------
    def _network_for(self, conn: Any, version: int, ip_bytes: bytes) -> dict[str, Any] | None:
        if not ip_bytes:
            return None
        row = conn.execute(
            text(
                "SELECT id, pais, cidr FROM laim_waf_networks WHERE ip_version = :v AND ip_inicio <= :b "
                "AND ip_fin >= :b ORDER BY ip_inicio DESC, ip_fin ASC LIMIT 1"
            ),
            {"v": int(version), "b": ip_bytes},
        ).fetchone()
        return dict(row._mapping) if row else None

    def network_for(self, version: int, ip_bytes: bytes) -> dict[str, Any] | None:
        with self._engine.connect() as conn:
            return self._network_for(conn, version, ip_bytes)

    def add_network(self, net: dict[str, Any]) -> int:
        with self._engine.begin() as conn:
            existing = conn.execute(text("SELECT id FROM laim_waf_networks WHERE cidr = :c"), {"c": net["cidr"]}).fetchone()
            if existing is not None:
                return int(existing.id)
            result = conn.execute(
                text(
                    "INSERT INTO laim_waf_networks (cidr, ip_version, ip_inicio, ip_fin, pais, rir, handle, nombre, fuente) "
                    "VALUES (:cidr, :v, :a, :b, :pais, :rir, :handle, :nombre, :fuente)"
                ),
                {"cidr": net["cidr"], "v": net["ip_version"], "a": net["ip_inicio"], "b": net["ip_fin"],
                 "pais": net["pais"], "rir": net["rir"], "handle": net["handle"][:128], "nombre": net["nombre"][:255],
                 "fuente": net["fuente"]},
            )
            return int(result.lastrowid)

    def pending_geo_ips(self, limit: int) -> list[str]:
        with self._engine.connect() as conn:
            return [
                r.ip
                for r in conn.execute(
                    text("SELECT DISTINCT ip FROM laim_waf_events WHERE pais IS NULL ORDER BY ip LIMIT :l"),
                    {"l": int(limit)},
                )
            ]

    def assign_network(self, ips: list[str], red_id: int, pais: str) -> int:
        if not ips:
            return 0
        marks = ", ".join(f":p{i}" for i in range(len(ips)))
        params = {f"p{i}": ip for i, ip in enumerate(ips)}
        params.update({"red": red_id, "pais": pais})
        with self._engine.begin() as conn:
            result = conn.execute(
                text(f"UPDATE laim_waf_events SET red_id = :red, pais = :pais WHERE pais IS NULL AND ip IN ({marks})"),
                params,
            )
        return int(result.rowcount or 0)

    # --- rotación del secreto del WAF ------------------------------------------------
    _CIPHER_TABLES = {
        "regla": ("laim_waf_event_rules", "valor_cifrado", "valor_clave"),
        "uri": ("laim_waf_events", "uri_cifrada", "uri_clave"),
    }

    def key_counts(self) -> dict[str, dict[str, int]]:
        """Cuántos valores cifrados hay con cada huella de clave."""
        out: dict[str, dict[str, int]] = {}
        with self._engine.connect() as conn:
            for kind, (table, col, key) in self._CIPHER_TABLES.items():
                rows = conn.execute(
                    text(f"SELECT {key} AS k, COUNT(*) AS n FROM {table} WHERE {col} IS NOT NULL GROUP BY {key}")
                )
                out[kind] = {str(r.k or ""): int(r.n) for r in rows}
        return out

    def cipher_batch(self, kind: str, not_key: str, after_id: int, limit: int) -> list[tuple[int, str]]:
        """Siguiente lote de valores que no tienen la clave not_key (por id)."""
        table, col, key = self._CIPHER_TABLES[kind]
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    f"SELECT id, {col} AS v FROM {table} WHERE {col} IS NOT NULL AND {key} <> :k "
                    f"AND id > :a ORDER BY id LIMIT :l"
                ),
                {"k": not_key, "a": int(after_id), "l": int(limit)},
            )
            return [(int(r.id), str(r.v)) for r in rows]

    def set_cipher(self, kind: str, row_id: int, envelope: dict[str, Any], key_fp: str, expected: str) -> bool:
        """Sustituye un valor solo si sigue siendo el que se leyó (idempotente)."""
        table, col, key = self._CIPHER_TABLES[kind]
        with self._engine.begin() as conn:
            result = conn.execute(
                text(f"UPDATE {table} SET {col} = :v, {key} = :k WHERE id = :id AND {col} = :old"),
                {"v": json.dumps(envelope), "k": key_fp, "id": int(row_id), "old": expected},
            )
        return bool(result.rowcount)
