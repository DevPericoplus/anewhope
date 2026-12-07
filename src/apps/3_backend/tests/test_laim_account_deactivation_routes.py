"""Rutas de backend_core para la baja lógica de cuentas de laimweb."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

_BACKEND = Path(__file__).resolve().parents[1]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _BACKEND / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


def _ops_client(monkeypatch: pytest.MonkeyPatch, service: MagicMock) -> TestClient:
    mod = _load("router_laim_users_ops_deactivate_test", "router_laim_users_ops.py")
    monkeypatch.setattr(mod, "require_support_caller", lambda *a, **k: None)
    monkeypatch.setattr(mod, "_users_service", service)
    app = FastAPI()
    app.include_router(mod.router)
    return TestClient(app)


def test_support_deactivate_route_passes_who_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    service = MagicMock()
    service.deactivate_user.return_value = {
        "success": True,
        "message": "La cuenta «ana» se ha dado de baja.",
    }
    client = _ops_client(monkeypatch, service)
    response = client.post(
        "/laim/support/users/7/deactivate",
        json={"requested_by_user_id": 1, "requested_by": "root"},
    )
    assert response.status_code == 200
    assert response.json()["success"] is True
    service.deactivate_user.assert_called_once_with(
        7, requested_by_user_id=1, requested_by="root"
    )


def test_support_deactivate_route_rejections_are_readable(monkeypatch: pytest.MonkeyPatch) -> None:
    service = MagicMock()
    service.deactivate_user.return_value = {
        "success": False,
        "error": "La cuenta ya está dada de baja.",
    }
    client = _ops_client(monkeypatch, service)
    response = client.post("/laim/support/users/7/deactivate", json={})
    assert response.status_code == 200
    assert response.json() == {"success": False, "error": "La cuenta ya está dada de baja."}
    service.deactivate_user.return_value = {"success": False, "error": "Usuario no encontrado"}
    assert client.post("/laim/support/users/9/deactivate", json={}).status_code == 404


def test_support_deactivate_route_requires_support_ops(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load("router_laim_users_ops_deactivate_guard", "router_laim_users_ops.py")
    service = MagicMock()
    monkeypatch.setattr(mod, "_users_service", service)
    app = FastAPI()
    app.include_router(mod.router)
    response = TestClient(app).post("/laim/support/users/7/deactivate", json={})
    assert response.status_code == 401
    service.deactivate_user.assert_not_called()


def _auth_client(monkeypatch: pytest.MonkeyPatch, service: MagicMock) -> TestClient:
    mod = _load("router_laim_auth_deactivate_test", "router_laim_auth.py")
    monkeypatch.setattr(mod, "_auth_service", service)
    app = FastAPI()
    app.include_router(mod.router)
    return TestClient(app)


def test_self_deactivate_route_uses_the_session_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    service = MagicMock()
    service.deactivate_self.return_value = {
        "success": True,
        "message": "Tu cuenta se ha dado de baja.",
    }
    client = _auth_client(monkeypatch, service)
    response = client.post(
        "/laim/auth/deactivate",
        json={"password": "ClaveValida1"},
        headers={"Authorization": "Bearer acc", "X-Session-Token": "ses"},
    )
    assert response.status_code == 200
    assert response.json()["message"] == "Tu cuenta se ha dado de baja."
    kwargs = service.deactivate_self.call_args.kwargs
    assert kwargs["access_token"] == "acc"
    assert kwargs["session_token"] == "ses"
    assert kwargs["password"] == "ClaveValida1"


def test_self_deactivate_route_without_session_is_401(monkeypatch: pytest.MonkeyPatch) -> None:
    service = MagicMock()
    client = _auth_client(monkeypatch, service)
    response = client.post("/laim/auth/deactivate", json={"password": "x"})
    assert response.status_code == 401
    service.deactivate_self.assert_not_called()


def test_self_deactivate_wrong_password_is_a_readable_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    service = MagicMock()
    service.deactivate_self.return_value = {"success": False, "error": "Contraseña incorrecta"}
    client = _auth_client(monkeypatch, service)
    response = client.post(
        "/laim/auth/deactivate",
        json={"password": "mala"},
        headers={"Authorization": "Bearer acc", "X-Session-Token": "ses"},
    )
    assert response.status_code == 200
    assert response.json() == {"success": False, "error": "Contraseña incorrecta"}
