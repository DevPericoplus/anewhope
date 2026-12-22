"""WAF nginx + ModSecurity: ingesta, consulta, lista negra, modo y GeoIP (migración 039).

Decisiones del usuario (2026-12-22, laim_maintenance
internal/docs/WAF_ModSecurity.md § 9):

- se detecta siempre; cada transacción con reglas es «bloqueada» o
  «sospechosa» (clasificación editable más adelante);
- IP del atacante en claro en estos eventos (interés legítimo, registro de
  actividades de tratamiento);
- el valor exacto del ataque se guarda TODO, también si casó en un campo de
  contraseña, token, Authorization o cookie («no perder detalles»), cifrado en
  reposo (lo cifra el colector con laim_waf_auth.encrypt_waf_value). Solo se
  descifra en el detalle de un evento que una persona abre en laim_maintenance
  (event_detail); nunca en listados, agregados ni logs;
- sin purga automática; lista negra y solicitudes con alta y baja lógicas;
- cada cambio de modo y de nivel de CRS queda escrito (quién, cuándo, modo,
  entorno, commit, build);
- GeoIP con caché por red: las IPs de una red heredan su país.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import logging
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

_logger = logging.getLogger(__name__)

ENTORNOS = frozenset({"silicon", "dev", "pre", "pro"})
APPS = frozenset({"laimweb", "frontend", "backoffice", "middleware", "fmanagement", "artifactory", "otra"})
ACCIONES = frozenset({"bloqueada", "sospechosa"})
ORIGENES = frozenset({"modsecurity", "lista_negra"})
MOTORES = frozenset({"DetectionOnly", "On", ""})
CATEGORIAS = frozenset({
    "attack-sqli", "attack-rce", "attack-xss", "attack-lfi", "attack-rfi", "attack-php",
    "attack-java", "attack-generic", "attack-protocol", "attack-scanner", "attack-reputation-scanner",
    "attack-fixation", "attack-multipart-header", "lista_negra", "otros",
})
MAX_BATCH = 500
MAX_RULES = 50
MAX_ENVELOPE = 12000
_HEX = re.compile(r"^[0-9a-f]{0,64}$")
_RID = re.compile(r"^[0-9A-Za-z._-]{1,64}$")
_B64 = re.compile(r"^[A-Za-z0-9+/=]+$")


class WafValidationError(ValueError):
    """El dato no se guarda."""


def _load_module(relative_path: str, module_name: str) -> Any:
    module_path = Path(__file__).resolve().parents[3] / relative_path
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"No se pudo cargar {relative_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _str(value: Any, limit: int) -> str:
    return str(value if value is not None else "")[:limit]


def _int(value: Any, lo: int = 0, hi: int = 2**31 - 1) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return lo
    return max(lo, min(hi, number))


def normalize_cidr(raw: Any) -> str:
    """IP o red en forma canónica (IP suelta → /32 o /128). Rechaza lo demás."""
    try:
        net = ipaddress.ip_network(str(raw or "").strip(), strict=False)
    except ValueError as exc:
        raise WafValidationError("IP o red no válida") from exc
    if net.prefixlen < (8 if net.version == 4 else 32):
        raise WafValidationError("red demasiado grande para la lista negra")
    return str(net)


def _ts(raw: Any) -> str:
    text = str(raw or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if dt.tzinfo:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return _fmt(dt)
    raise WafValidationError("hora del evento no válida")


def _envelope(raw: Any) -> dict[str, str] | None:
    if raw in (None, "", {}):
        return None
    if not isinstance(raw, dict) or set(raw) != {"v", "iv", "ct"}:
        raise WafValidationError("el valor del ataque tiene que llegar cifrado")
    iv, ct = str(raw["iv"]), str(raw["ct"])
    if raw["v"] != "1" or not _B64.match(iv) or not _B64.match(ct) or len(ct) > MAX_ENVELOPE:
        raise WafValidationError("sobre cifrado no válido")
    return {"v": "1", "iv": iv, "ct": ct}


def validate_event(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise WafValidationError("evento no válido")
    rid = str(raw.get("rid") or "")
    if not _RID.match(rid):
        raise WafValidationError("rid no válido")
    try:
        ip = ipaddress.ip_address(str(raw.get("ip") or "").strip())
    except ValueError as exc:
        raise WafValidationError("IP no válida") from exc
    accion = str(raw.get("accion") or "")
    origen = str(raw.get("origen") or "")
    if accion not in ACCIONES or origen not in ORIGENES:
        raise WafValidationError("acción u origen no válidos")
    motor = str(raw.get("motor") or "")
    if motor not in MOTORES:
        raise WafValidationError("modo del motor no válido")
    app = str(raw.get("app") or "otra")
    categoria = str(raw.get("categoria") or "otros")
    sha = str(raw.get("reglas_sha256") or "").lower()
    if not _HEX.match(sha):
        raise WafValidationError("reglas_sha256 no válido")
    rules_raw = raw.get("rules") or []
    if not isinstance(rules_raw, list) or len(rules_raw) > MAX_RULES:
        raise WafValidationError("reglas no válidas")
    rules = []
    for item in rules_raw:
        if not isinstance(item, dict):
            raise WafValidationError("regla no válida")
        tags = item.get("tags") or []
        if not isinstance(tags, list):
            raise WafValidationError("tags no válidos")
        value_sha = str(item.get("valor_sha256") or "").lower()
        if not _HEX.match(value_sha):
            raise WafValidationError("valor_sha256 no válido")
        rules.append({
            "rule_id": _int(item.get("rule_id")),
            "mensaje": _str(item.get("mensaje"), 255),
            "severidad": _str(item.get("severidad"), 16),
            "tags": [_str(t, 64) for t in tags][:20],
            "fase": _int(item.get("fase"), 0, 5),
            "fichero": _str(Path(str(item.get("fichero") or "")).name, 128),
            "variable": _str(item.get("variable"), 128),
            "campo_sensible": bool(item.get("campo_sensible")),
            "valor_cifrado": _envelope(item.get("valor_cifrado")),
            "valor_sha256": value_sha,
            "valor_longitud": _int(item.get("valor_longitud")),
        })
    return {
        "rid": rid,
        "ts": _ts(raw.get("ts")),
        "app": app if app in APPS else "otra",
        "host": _str(raw.get("host"), 255),
        "port": _int(raw.get("port"), 0, 65535),
        "method": _str(raw.get("method"), 16),
        "path": _str(str(raw.get("path") or "").split("?", 1)[0], 512),
        "uri_cifrada": _envelope(raw.get("uri_cifrada")),
        "status": _int(raw.get("status"), 0, 999),
        "accion": accion,
        "origen": origen,
        "motor": motor,
        "reglas_sha256": sha,
        "ip": str(ip),
        "ip_version": ip.version,
        "ip_bytes": ip.packed,
        "visitor": _str(raw.get("visitor"), 64),
        "categoria": categoria if categoria in CATEGORIAS else "otros",
        "anomalia": _int(raw.get("anomalia"), 0, 100000),
        "rules": rules,
    }


def _entorno(raw: Any) -> str:
    value = str(raw or "")
    if value not in ENTORNOS:
        raise WafValidationError("entorno no válido")
    return value


def _actor(raw: Any) -> str:
    value = str(raw or "").strip()
    if not value or len(value) > 128:
        raise WafValidationError("falta quién lo hace")
    return value


def _motivo(raw: Any) -> str:
    value = str(raw or "").strip()
    if not value or len(value) > 300:
        raise WafValidationError("motivo obligatorio (≤ 300 caracteres)")
    return value


class LaimWafService:
    def __init__(self, repository: Any | None = None, secret_fn: Callable[[], str] | None = None,
                 decrypt_fn: Callable[[dict, str], str] | None = None) -> None:
        if repository is None:
            repo_mod = _load_module("src/2_shared_application/adapters/laim_waf_repository.py", "laim_waf_repository_svc")
            session_mod = _load_module(
                "src/2_shared_application/adapters/laim_mariadb_session_repository.py", "laim_session_repo_waf"
            )
            storage = _load_module("src/apps/3_backend/4_infrastructure/persistence/storage_adapter.py", "laim_storage_waf")
            engine = session_mod.create_laim_session_engine(storage.load_laim_mariadb_settings())
            repository = repo_mod.LaimWafRepository(engine)
        if secret_fn is None or decrypt_fn is None:
            auth = _load_module("src/2_shared_application/security/laim_waf_auth.py", "laim_waf_auth_svc")
            secret_fn = secret_fn or auth.waf_secret
            decrypt_fn = decrypt_fn or auth.decrypt_waf_value
        self._repo = repository
        self._secret = secret_fn
        self._decrypt = decrypt_fn

    # --- ingesta ----------------------------------------------------------------
    def ingest(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise WafValidationError("cuerpo no válido")
        entorno = _entorno(payload.get("entorno"))
        events = payload.get("events")
        if not isinstance(events, list) or len(events) > MAX_BATCH:
            raise WafValidationError(f"events tiene que ser una lista de ≤ {MAX_BATCH}")
        stored = duplicates = rejected = 0
        reasons: list[str] = []
        for raw in events:
            try:
                event = validate_event(raw)
            except WafValidationError as exc:
                rejected += 1
                reasons.append(str(exc))
                continue
            if self._repo.insert_event(entorno, event):
                stored += 1
            else:
                duplicates += 1
        return {"success": True, "stored": stored, "duplicates": duplicates, "rejected": rejected,
                "reasons": sorted(set(reasons))[:10]}

    # --- lectura ----------------------------------------------------------------
    def list_events(self, entorno: Any, filters: dict[str, Any], limit: Any = 200, before_id: Any = None) -> dict[str, Any]:
        env = _entorno(entorno)
        clean = {k: str(v) for k, v in filters.items() if v and k in {"accion", "categoria", "app", "ip", "origen"}}
        size = _int(limit, 1, 200) if limit is not None else 200
        rows = self._repo.list_events(env, clean, size, _int(before_id) or None)
        return {"success": True, "events": rows, "next_before_id": rows[-1]["id"] if len(rows) == size else None}

    def event_detail(self, entorno: Any, event_id: Any) -> dict[str, Any]:
        """Detalle de un evento CON el valor del ataque descifrado (solo aquí)."""
        event = self._repo.get_event(_entorno(entorno), _int(event_id))
        if event is None:
            return {"success": False, "error": "evento no encontrado", "http_status": 404}
        secret = self._secret()
        uri_env = event.pop("uri_cifrada", None)
        event["uri"] = None
        if uri_env is not None and secret:
            try:
                event["uri"] = self._decrypt(uri_env, secret)
            except Exception:
                event["uri"] = None
        for rule in event["rules"]:
            envelope = rule.pop("valor_cifrado", None)
            rule["valor"] = None
            rule["valor_legible"] = envelope is None
            if envelope is not None and secret:
                try:
                    rule["valor"] = self._decrypt(envelope, secret)
                    rule["valor_legible"] = True
                except Exception:
                    rule["valor_legible"] = False
        return {"success": True, "event": event}

    def attackers(self, entorno: Any, days: Any = 30, limit: Any = 100) -> dict[str, Any]:
        env = _entorno(entorno)
        since = _fmt(_now() - timedelta(days=_int(days, 1, 3650)))
        rows = self._repo.attackers(env, since, _int(limit, 1, 500))
        active = {b["cidr"] for b in self._repo.blocklist(env, only_active=True)}
        for row in rows:
            row["en_lista_negra"] = any(
                ipaddress.ip_address(row["ip"]) in ipaddress.ip_network(c) for c in active
            )
        return {"success": True, "attackers": rows}

    def summary(self, entorno: Any, hours: Any = 48) -> dict[str, Any]:
        env = _entorno(entorno)
        span = _int(hours, 1, 24 * 31)
        now = _now()
        start = (now - timedelta(hours=span - 1)).replace(minute=0, second=0, microsecond=0)
        rows, rule_rows = self._repo.events_since(env, _fmt(start))
        buckets = {(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00"): {"bloqueadas": 0, "sospechosas": 0}
                   for i in range(span)}
        by_cat: Counter = Counter()
        by_app: dict[str, Counter] = {}
        ips: Counter = Counter()
        for r in rows:
            key = str(r["ts"]).replace(" ", "T")[:13] + ":00"
            accion = "bloqueadas" if r["accion"] == "bloqueada" else "sospechosas"
            if key in buckets:
                buckets[key][accion] += 1
            by_cat[r["categoria"]] += 1
            by_app.setdefault(r["app"], Counter())[accion] += 1
            ips[r["ip"]] += 1
        top_rules = Counter((rr["rule_id"], rr["mensaje"]) for rr in rule_rows).most_common(10)
        total = len(rows)
        blocked = sum(1 for r in rows if r["accion"] == "bloqueada")
        return {
            "success": True,
            "hours": span,
            "total": total,
            "bloqueadas": blocked,
            "sospechosas": total - blocked,
            "lista_negra": sum(1 for r in rows if r["origen"] == "lista_negra"),
            "por_hora": [{"hour": k, **v} for k, v in buckets.items()],
            "por_categoria": [{"categoria": k, "eventos": n} for k, n in by_cat.most_common()],
            "por_app": [{"app": a, "bloqueadas": c["bloqueadas"], "sospechosas": c["sospechosas"]} for a, c in sorted(by_app.items())],
            "top_reglas": [{"rule_id": rid, "mensaje": msg, "eventos": n} for (rid, msg), n in top_rules],
            "top_ips": [{"ip": ip, "eventos": n} for ip, n in ips.most_common(10)],
        }

    # --- lista negra --------------------------------------------------------------
    def blocklist(self, entorno: Any, only_active: bool = False) -> dict[str, Any]:
        return {"success": True, "blocklist": self._repo.blocklist(_entorno(entorno), only_active)}

    def blocklist_geo(self, entorno: Any) -> dict[str, Any]:
        """Redes activas para generar blocklist.geo (formato geo de nginx)."""
        nets = sorted({normalize_cidr(b["cidr"]) for b in self._repo.blocklist(_entorno(entorno), True)})
        return {"success": True, "cidrs": nets, "lines": [f"{c} 1;" for c in nets]}

    def add_block(self, payload: Any) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        row = self._repo.add_block(
            _entorno(p.get("entorno")), normalize_cidr(p.get("cidr")), _motivo(p.get("motivo")),
            _actor(p.get("actor")), _int(p.get("evento_id")) or None, _int(p.get("solicitud_id")) or None,
        )
        return {"success": True, "block": row}

    def remove_block(self, block_id: Any, payload: Any) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        row = self._repo.deactivate_block(_entorno(p.get("entorno")), _int(block_id), _actor(p.get("actor")),
                                          _motivo(p.get("motivo")), _fmt(_now()))
        if row is None:
            return {"success": False, "error": "entrada no encontrada", "http_status": 404}
        return {"success": True, "block": row}

    # --- solicitudes de bloqueo -----------------------------------------------------
    def block_requests(self, entorno: Any, estado: Any = None) -> dict[str, Any]:
        state = str(estado or "") or None
        if state and state not in {"pendiente", "aprobada", "rechazada"}:
            raise WafValidationError("estado no válido")
        return {"success": True, "requests": self._repo.block_requests(_entorno(entorno), state)}

    def request_block(self, payload: Any) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        row = self._repo.add_block_request(_entorno(p.get("entorno")), normalize_cidr(p.get("cidr")),
                                           _motivo(p.get("motivo")), _actor(p.get("actor")), _int(p.get("evento_id")) or None)
        return {"success": True, "request": row}

    def resolve_request(self, req_id: Any, payload: Any) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        env = _entorno(p.get("entorno"))
        estado = str(p.get("estado") or "")
        if estado not in {"aprobada", "rechazada"}:
            raise WafValidationError("estado tiene que ser aprobada o rechazada")
        actor = _actor(p.get("actor"))
        resolucion = _motivo(p.get("resolucion"))
        row = self._repo.resolve_block_request(env, _int(req_id), estado, actor, resolucion, _fmt(_now()))
        if row is None:
            return {"success": False, "error": "solicitud no encontrada", "http_status": 404}
        if row.get("already"):
            return {"success": False, "error": "la solicitud ya estaba resuelta", "http_status": 409}
        block = None
        if estado == "aprobada":
            block = self._repo.add_block(env, normalize_cidr(row["cidr"]), row["motivo"], actor,
                                         row.get("evento_id"), int(row["id"]))
        return {"success": True, "request": row, "block": block}

    # --- cambios de modo ------------------------------------------------------------
    def mode_changes(self, entorno: Any, limit: Any = 50) -> dict[str, Any]:
        return {"success": True, "changes": self._repo.mode_changes(_entorno(entorno), _int(limit, 1, 500))}

    def request_mode_change(self, payload: Any) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        env = _entorno(p.get("entorno"))
        modes = {"DetectionOnly", "On"}
        if p.get("modo_anterior") not in modes or p.get("modo_nuevo") not in modes:
            raise WafValidationError("modo tiene que ser DetectionOnly u On")
        paranoia = _int(p.get("paranoia"), 0, 99)
        umbral = _int(p.get("umbral"), 0, 1000)
        if paranoia not in (1, 2, 3, 4) or not 1 <= umbral <= 100:
            raise WafValidationError("paranoia 1-4 y umbral 1-100")
        commit = str(p.get("commit") or "")
        if not re.match(r"^[0-9a-f]{7,40}$", commit):
            raise WafValidationError("commit de anh_ansible_environments no válido")
        row = self._repo.add_mode_change(env, {"actor": _actor(p.get("actor")), "modo_anterior": p["modo_anterior"],
                                               "modo_nuevo": p["modo_nuevo"], "paranoia": paranoia, "umbral": umbral,
                                               "commit": commit})
        return {"success": True, "change": row}

    def mode_change_result(self, change_id: Any, payload: Any) -> dict[str, Any]:
        p = payload if isinstance(payload, dict) else {}
        resultado = str(p.get("resultado") or "")
        if resultado not in {"aplicado", "fallido"}:
            raise WafValidationError("resultado tiene que ser aplicado o fallido")
        row = self._repo.set_mode_change_result(_entorno(p.get("entorno")), _int(change_id), resultado,
                                                _int(p.get("jenkins_build")) or None, _str(p.get("detalle"), 500), _fmt(_now()))
        if row is None:
            return {"success": False, "error": "cambio no encontrado", "http_status": 404}
        return {"success": True, "change": row}


# --- GeoIP con caché por red (decisión 10 del usuario, 2026-12-22) -----------------
RDAP_URL = "https://rdap.org/ip/{ip}"
GEO_MAX_PER_RUN = 20


def rdap_network(ip: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Red, país y titular de una respuesta RDAP (RFC 9083 + cidr0)."""
    addr = ipaddress.ip_address(ip)
    nets = []
    for item in data.get("cidr0_cidrs") or []:
        prefix = item.get("v4prefix") or item.get("v6prefix")
        if prefix and item.get("length") is not None:
            try:
                nets.append(ipaddress.ip_network(f"{prefix}/{int(item['length'])}", strict=False))
            except ValueError:
                continue
    if not nets and data.get("startAddress") and data.get("endAddress"):
        try:
            start = ipaddress.ip_address(data["startAddress"])
            end = ipaddress.ip_address(data["endAddress"])
            nets = list(ipaddress.summarize_address_range(start, end))
        except (ValueError, TypeError):
            nets = []
    nets = [n for n in nets if addr in n]
    if not nets:
        return None
    net = max(nets, key=lambda n: n.prefixlen)
    country = str(data.get("country") or "ZZ").upper()[:2]
    if not re.match(r"^[A-Z]{2}$", country):
        country = "ZZ"
    links = " ".join(str(link.get("href") or "") for link in data.get("links") or [] if isinstance(link, dict))
    rir = next((r for r in ("ripe", "arin", "apnic", "lacnic", "afrinic") if r in links.lower() or r in str(data.get("port43") or "").lower()), "")
    return {"cidr": str(net), "ip_version": net.version, "ip_inicio": net.network_address.packed,
            "ip_fin": net.broadcast_address.packed, "pais": country, "rir": rir,
            "handle": str(data.get("handle") or ""), "nombre": str(data.get("name") or ""), "fuente": "rdap"}


def reserved_network(ip: str) -> dict[str, Any] | None:
    """IP privada o reservada: red local sin consulta (país ZZ)."""
    addr = ipaddress.ip_address(ip)
    if addr.is_global:
        return None
    net = ipaddress.ip_network(f"{ip}/{24 if addr.version == 4 else 64}", strict=False)
    return {"cidr": str(net), "ip_version": net.version, "ip_inicio": net.network_address.packed,
            "ip_fin": net.broadcast_address.packed, "pais": "ZZ", "rir": "", "handle": "",
            "nombre": "red privada o reservada", "fuente": "reservada"}


def fetch_rdap(ip: str, timeout: float = 8.0) -> dict[str, Any]:
    """Consulta RDAP pública. Solo viaja la IP del atacante (nunca otro dato)."""
    import json
    import urllib.request

    req = urllib.request.Request(RDAP_URL.format(ip=ip), headers={"Accept": "application/rdap+json", "User-Agent": "anewhope-waf-geoip"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - URL fija https
        return json.loads(resp.read(512 * 1024))


def resolve_pending_geo(repo: Any, fetch: Callable[[str], dict[str, Any]] = fetch_rdap,
                        limit: int = GEO_MAX_PER_RUN, sleep: Callable[[float], None] | None = None,
                        min_interval: float = 1.0) -> dict[str, int]:
    """Da país a los eventos sin él: primero la caché por red, luego RDAP.

    Una consulta por segundo como mucho (min_interval); un fallo del servicio
    no para nada: la IP sigue pendiente y se reintenta en la siguiente pasada.
    """
    import time as _time

    wait = sleep or _time.sleep
    done = {"cache": 0, "rdap": 0, "reservada": 0, "fallos": 0}
    for ip in repo.pending_geo_ips(limit):
        addr = ipaddress.ip_address(ip)
        cached = repo.network_for(addr.version, addr.packed)
        if cached:
            repo.assign_network([ip], int(cached["id"]), cached["pais"])
            done["cache"] += 1
            continue
        net = reserved_network(ip)
        kind = "reservada"
        if net is None:
            kind = "rdap"
            try:
                net = rdap_network(ip, fetch(ip))
            except Exception:  # noqa: BLE001 - el servicio externo nunca para la ingesta
                net = None
            wait(min_interval)
        if net is None:
            done["fallos"] += 1
            continue
        red_id = repo.add_network(net)
        repo.assign_network([ip], red_id, net["pais"])
        done[kind] += 1
    return done
