"""WAF (migración 039): la ingesta y la gestión recorren 7 → 8 → 3; laimweb solo la gestión."""

from __future__ import annotations

from pathlib import Path

_MW = Path(__file__).resolve().parents[1]
_BROKER = Path(__file__).resolve().parents[2] / "8_service_backend"
_CORE = Path(__file__).resolve().parents[2] / "3_backend"
_WEB = Path(__file__).resolve().parents[2] / "9_laimweb"


def test_ingest_path_middleware_to_core() -> None:
    assert '@app.post("/laim/waf/events")' in (_MW / "apife.py").read_text(encoding="utf-8")
    assert '@app.post("/laim/waf/events"' in (_BROKER / "apibe.py").read_text(encoding="utf-8")
    core = (_CORE / "router_laim_waf.py").read_text(encoding="utf-8")
    assert 'APIRouter(prefix="/laim/waf"' in core and '@ingest_router.post("/events")' in core
    assert "require_waf_ingest_caller" in core
    assert "_laim_waf_module.ingest_router" in (_CORE / "apicore.py").read_text(encoding="utf-8")


def test_management_path_core_to_laimweb_and_never_the_ingest() -> None:
    for path, needle in {
        _CORE / "router_laim_waf.py": 'APIRouter(prefix="/laim/support/waf"',
        _BROKER / "apibe.py": '"/laim/support/waf/{subpath:path}"',
        _MW / "apife.py": '"/laim/support/waf/{subpath:path}"',
        _WEB / "laim_web" / "support_gateway.py": 'f"/laim/support/waf/{subpath}"',
        _WEB / "laim_web" / "laim_web.py": '"/api/support/waf/{subpath:path}"',
    }.items():
        assert needle in path.read_text(encoding="utf-8"), path.name
    for path in (_WEB / "laim_web" / "support_gateway.py", _WEB / "laim_web" / "laim_web.py"):
        assert "/laim/waf/events" not in path.read_text(encoding="utf-8").replace("La ingesta del\n    colector (/laim/waf/events)", "")


def test_every_management_route_checks_support_ops() -> None:
    core = (_CORE / "router_laim_waf.py").read_text(encoding="utf-8")
    routes = core.count("@router.")
    assert routes >= 12
    assert core.count("    _support_guard(authorization, caller, client_app)") == routes
