"""El broker encadena la baja lógica de cuentas de laimweb hacia backend_core."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

_BASE = Path(__file__).resolve().parents[1]
CLOSED = "Esta cuenta está dada de baja. Si quieres recuperarla, contacta con soporte."


def _load(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, _BASE / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


routerbroker = _load("routerbroker_deactivation_test", "routerbroker.py")
apibe = _load("apibe_deactivation_test", "apibe.py")
interfacetocore = _load("interfacetocore_deactivation_test", "interfacetocore.py")


def teardown_function() -> None:
    apibe.app.dependency_overrides.pop(apibe.get_router_broker, None)


def _client(router: MagicMock) -> TestClient:
    apibe.app.dependency_overrides[apibe.get_router_broker] = lambda: router
    return TestClient(apibe.app)


def test_closed_account_login_passes_through_as_403() -> None:
    message = routerbroker._laim_login_user_message(
        "Error del backend core: 400 - " + CLOSED
    )
    assert message == CLOSED
    assert message == routerbroker.MSG_LAIM_ACCOUNT_CLOSED
    assert routerbroker.laim_login_http_status(CLOSED) == 403


def test_support_deactivate_route_reaches_core_with_its_body() -> None:
    router = MagicMock()
    router.laim_support_request.return_value = {"success": True, "message": "ok"}
    response = _client(router).post(
        "/laim/support/users/7/deactivate",
        json={"requested_by_user_id": 1, "requested_by": "root"},
        headers={"Authorization": "Bearer t", "X-Laim-Caller": "laim_maintenance"},
    )
    assert response.status_code == 200
    args = router.laim_support_request.call_args
    assert args.args[:2] == ("POST", "/laim/support/users/7/deactivate")
    assert args.kwargs["payload"] == {"requested_by_user_id": 1, "requested_by": "root"}


def test_self_deactivate_route_keeps_the_session() -> None:
    router = MagicMock()
    router.laim_account_deactivate.return_value = {"success": False, "error": "Contraseña incorrecta"}
    response = _client(router).post(
        "/laim/auth/deactivate",
        json={"password": "x"},
        headers={"Authorization": "Bearer acc", "X-Session-Token": "ses"},
    )
    assert response.status_code == 200
    assert response.json() == {"success": False, "error": "Contraseña incorrecta"}
    router.set_security_context.assert_called_with(authorization="Bearer acc", session_token="ses")
    assert router.laim_account_deactivate.call_args.args[0] == {"password": "x"}


def test_self_deactivate_route_without_session_is_401() -> None:
    router = MagicMock()
    response = _client(router).post("/laim/auth/deactivate", json={"password": "x"})
    assert response.status_code == 401
    router.laim_account_deactivate.assert_not_called()


def test_core_client_posts_to_the_core_route() -> None:
    client = interfacetocore.CoreBackendClient.__new__(interfacetocore.CoreBackendClient)
    client._request = MagicMock(return_value={"success": True})
    assert client.laim_account_deactivate({"password": "x"}) == {"success": True}
    client._request.assert_called_once_with(
        "POST", "/laim/auth/deactivate", payload={"password": "x"}, extra_headers=None
    )


def test_router_wraps_core_errors() -> None:
    core = MagicMock()
    core.laim_account_deactivate.side_effect = routerbroker.CoreBackendCommunicationError("boom")
    router = routerbroker.BrokerBackendRouter.__new__(routerbroker.BrokerBackendRouter)
    router._core_client = core
    try:
        router.laim_account_deactivate({"password": "x"})
    except routerbroker.BrokerBusinessError as exc:
        assert "boom" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("debía fallar")
