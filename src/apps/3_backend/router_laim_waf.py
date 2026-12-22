"""Rutas del WAF en backend_core (migración 039).

- POST /laim/waf/events: ingesta del colector nginx_monitor
  (operation=waf_ingest, caller nginx_monitor; laim_waf_auth).
- /laim/support/waf/rotation[/reencrypt]: estado y re-cifrado tras rotar
  LAIM_WAF_SECRET (laim_maintenance nunca tiene el secreto del WAF).
- /laim/support/waf/*: lectura y gestión para laim_maintenance (support_ops,
  el mismo canal que Usuarios y Registro: util01 → laimweb:8010 → middleware →
  broker → aquí). El valor del ataque solo sale descifrado en
  GET /laim/support/waf/events/{id}; nunca en listados ni agregados.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, Query, status

logger = logging.getLogger(__name__)


def _load(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_SEC = Path(__file__).resolve().parents[2] / "2_shared_application" / "security"
_support_auth = _load(_SEC / "laim_support_auth.py", "laim_support_auth_waf_router")
_waf_auth = _load(_SEC / "laim_waf_auth.py", "laim_waf_auth_router")
_svc_mod = _load(Path(__file__).resolve().parent / "laim_waf_service.py", "laim_waf_service_router")

ingest_router = APIRouter(prefix="/laim/waf", tags=["laim-waf"])
router = APIRouter(prefix="/laim/support/waf", tags=["laim-support-waf"])

_service = None
_geo_lock = threading.Lock()
_geo_running = False


def get_waf_service():
    global _service
    if _service is None:
        _service = _svc_mod.LaimWafService()
    return _service


def _support_guard(authorization: str | None, caller: str | None, client_app: str | None) -> None:
    try:
        _support_auth.require_support_caller(authorization, caller, client_app)
    except _support_auth.SupportAuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc


def _call(fn, *args, **kwargs) -> dict[str, Any]:
    try:
        result = fn(*args, **kwargs)
    except _svc_mod.WafValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if isinstance(result, dict) and result.get("http_status"):
        raise HTTPException(status_code=int(result["http_status"]), detail=result.get("error", ""))
    return result


def _start_geo() -> None:
    """Una pasada de GeoIP en segundo plano tras cada ingesta (una a la vez)."""
    global _geo_running
    if os.environ.get("LAIM_WAF_GEOIP", "1") != "1":
        return
    with _geo_lock:
        if _geo_running:
            return
        _geo_running = True

    def run() -> None:
        global _geo_running
        try:
            out = _svc_mod.resolve_pending_geo(get_waf_service()._repo)
            logger.info("WAF GeoIP: %s", out)
        except Exception as exc:  # noqa: BLE001
            logger.warning("WAF GeoIP sin completar: %s", type(exc).__name__)
        finally:
            time.sleep(0)
            with _geo_lock:
                _geo_running = False

    threading.Thread(target=run, name="waf-geoip", daemon=True).start()


Auth = Annotated[str | None, Header()]
Caller = Annotated[str | None, Header(alias="X-Laim-Caller")]
ClientApp = Annotated[str | None, Header(alias="X-Client-App")]


@ingest_router.post("/events")
def ingest_events(payload: dict[str, Any], authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    try:
        _waf_auth.require_waf_ingest_caller(authorization, caller, client_app)
    except _waf_auth.WafAuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    result = _call(get_waf_service().ingest, payload)
    if result.get("stored"):
        _start_geo()
    return result


@router.get("/events")
def list_events(entorno: str, accion: str = "", categoria: str = "", app: str = "", ip: str = "", origen: str = "",
                limit: int = 200, before_id: int | None = None,
                authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    filters = {"accion": accion, "categoria": categoria, "app": app, "ip": ip, "origen": origen}
    return _call(get_waf_service().list_events, entorno, filters, limit, before_id)


@router.get("/events/{event_id}")
def event_detail(event_id: int, entorno: str, authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().event_detail, entorno, event_id)


@router.get("/summary")
def summary(entorno: str, hours: int = 48, authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().summary, entorno, hours)


@router.get("/attackers")
def attackers(entorno: str, days: int = 30, limit: int = 100, authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().attackers, entorno, days, limit)


@router.get("/blocklist")
def blocklist(entorno: str, active: bool = Query(False), authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().blocklist, entorno, active)


@router.get("/blocklist/geo")
def blocklist_geo(entorno: str, authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().blocklist_geo, entorno)


@router.post("/blocklist")
def add_block(payload: dict[str, Any], authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().add_block, payload)


@router.post("/blocklist/{block_id}/deactivate")
def remove_block(block_id: int, payload: dict[str, Any], authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().remove_block, block_id, payload)


@router.get("/block-requests")
def block_requests(entorno: str, estado: str = "", authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().block_requests, entorno, estado)


@router.post("/block-requests")
def request_block(payload: dict[str, Any], authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().request_block, payload)


@router.post("/block-requests/{req_id}/resolve")
def resolve_request(req_id: int, payload: dict[str, Any], authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().resolve_request, req_id, payload)


@router.get("/rotation")
def rotation(authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(_svc_mod.rotation_status, get_waf_service())


@router.post("/rotation/reencrypt")
def rotation_reencrypt(payload: dict[str, Any], authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    if payload.get("confirm") is not True:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='re-cifrar necesita {"confirm": true}')
    return _call(_svc_mod.reencrypt, get_waf_service())


@router.get("/mode-changes")
def mode_changes(entorno: str, limit: int = 50, authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().mode_changes, entorno, limit)


@router.post("/mode-changes")
def request_mode_change(payload: dict[str, Any], authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().request_mode_change, payload)


@router.post("/mode-changes/{change_id}/result")
def mode_change_result(change_id: int, payload: dict[str, Any], authorization: Auth = None, caller: Caller = None, client_app: ClientApp = None) -> dict[str, Any]:
    _support_guard(authorization, caller, client_app)
    return _call(get_waf_service().mode_change_result, change_id, payload)
