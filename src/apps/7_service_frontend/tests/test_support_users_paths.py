"""El canal de cuentas reutiliza support_ops 7→8→3, nunca nginx público."""

from __future__ import annotations

from pathlib import Path

_MW = Path(__file__).resolve().parents[1]
_BROKER = Path(__file__).resolve().parents[2] / "8_service_backend"
_CORE = Path(__file__).resolve().parents[2] / "3_backend"
_WEB = Path(__file__).resolve().parents[2] / "9_laimweb"


def test_support_users_path_core_to_laimweb() -> None:
    files = {
        _CORE / "router_laim_users_ops.py": "/laim/support/users",
        _CORE / "apicore.py": "router_laim_users_ops",
        _BROKER / "apibe.py": "/laim/support/users",
        _MW / "apife.py": "/laim/support/users",
        _WEB / "laim_web" / "support_gateway.py": "/laim/support/users",
        _WEB / "laim_web" / "laim_web.py": "/api/support/users",
    }
    for path, needle in files.items():
        text = path.read_text(encoding="utf-8")
        assert needle in text, path.name
    gateway = (_WEB / "laim_web" / "support_gateway.py").read_text(encoding="utf-8")
    assert "el cuerpo debe ir cifrado" in gateway
    assert "encrypt_support_payload" in gateway
    web = (_WEB / "laim_web" / "laim_web.py").read_text(encoding="utf-8")
    assert "location /laim/users" not in web
    assert "/api/support/users/{user_id:int}/password" in web
    assert "/api/support/users/{user_id:int}/status" in web
    for path, needle in files.items():
        if needle != "/laim/support/users":
            continue
        assert "/status" in path.read_text(encoding="utf-8"), path.name


def test_deactivate_paths_core_to_laimweb() -> None:
    """Baja lógica: /deactivate por support_ops y /laim/auth/deactivate por sesión."""
    for path in (
        _CORE / "router_laim_users_ops.py",
        _BROKER / "apibe.py",
        _MW / "apife.py",
        _WEB / "laim_web" / "support_gateway.py",
    ):
        assert "/deactivate" in path.read_text(encoding="utf-8"), path.name
    web = (_WEB / "laim_web" / "laim_web.py").read_text(encoding="utf-8")
    assert "/api/support/users/{user_id:int}/deactivate" in web
    assert '"/auth/deactivate"' in (_CORE / "router_laim_auth.py").read_text(encoding="utf-8")
    for path in (
        _BROKER / "apibe.py",
        _BROKER / "interfacetocore.py",
        _MW / "apife.py",
        _MW / "broker_backend_client.py",
        _WEB / "laim_web" / "adapters" / "laim_api_client.py",
    ):
        assert "/laim/auth/deactivate" in path.read_text(encoding="utf-8"), path.name
