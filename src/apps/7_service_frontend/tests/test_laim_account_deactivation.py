"""Middleware: baja lógica de cuentas de laimweb (propia y por administrador)."""

from __future__ import annotations

from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from apife import app, get_router_middleware
from broker_backend_client import BrokerBackendClient, BrokerBackendCommunicationError
import routermiddleware
from routermiddleware import RouterMiddleware

CLOSED = "Esta cuenta está dada de baja. Si quieres recuperarla, contacta con soporte."
BROKER = "Error del broker backend: "


def _client_with(router: object) -> TestClient:
    app.dependency_overrides[get_router_middleware] = lambda: router
    return TestClient(app)


def teardown_function() -> None:
    app.dependency_overrides.pop(get_router_middleware, None)


def test_closed_account_login_message_passes_through() -> None:
    message = routermiddleware._laim_login_user_message(BROKER + "403 - " + CLOSED)
    assert message == CLOSED
    assert message == routermiddleware.MSG_LAIM_ACCOUNT_CLOSED
    assert routermiddleware.laim_login_http_status(CLOSED) == 403


def test_support_deactivate_route_reaches_the_broker() -> None:
    router = MagicMock()
    router.laim_support_request.return_value = {"success": True}
    response = _client_with(router).post(
        "/laim/support/users/7/deactivate",
        json={"requested_by_user_id": 1, "requested_by": "root"},
        headers={"Authorization": "Bearer t", "X-Laim-Caller": "laim_maintenance"},
    )
    assert response.status_code == 200
    call = router.laim_support_request.call_args
    assert call.args[:2] == ("POST", "/laim/support/users/7/deactivate")
    assert call.kwargs["payload"] == {"requested_by_user_id": 1, "requested_by": "root"}
    assert call.kwargs["caller"] == "laim_maintenance"


def test_self_deactivate_route_forwards_session_and_password() -> None:
    router = MagicMock()
    router.laim_account_deactivate.return_value = {
        "success": True,
        "message": "Tu cuenta se ha dado de baja.",
    }
    response = _client_with(router).post(
        "/laim/auth/deactivate",
        json={"password": "ClaveValida1"},
        headers={"Authorization": "Bearer acc", "X-Session-Token": "ses"},
    )
    assert response.status_code == 200
    assert response.json()["message"] == "Tu cuenta se ha dado de baja."
    kwargs = router.laim_account_deactivate.call_args.kwargs
    assert kwargs == {
        "payload": {"password": "ClaveValida1"},
        "authorization": "Bearer acc",
        "session_token": "ses",
    }


def test_self_deactivate_route_without_session_is_401() -> None:
    router = MagicMock()
    response = _client_with(router).post("/laim/auth/deactivate", json={"password": "x"})
    assert response.status_code == 401
    router.laim_account_deactivate.assert_not_called()


def test_router_and_client_chain() -> None:
    client = MagicMock()
    client.laim_account_deactivate.return_value = {"success": False, "error": "Contraseña incorrecta"}
    router = RouterMiddleware.__new__(RouterMiddleware)
    router._broker_client = client
    result = router.laim_account_deactivate(
        payload={"password": "x"}, authorization="Bearer acc", session_token="ses"
    )
    assert result == {"success": False, "error": "Contraseña incorrecta"}
    client.set_security_context.assert_called_once_with(
        authorization="Bearer acc", session_token="ses"
    )
    client.laim_account_deactivate.side_effect = BrokerBackendCommunicationError("caído")
    try:
        router.laim_account_deactivate(payload={}, authorization="a", session_token="s")
    except routermiddleware.BusinessRuleError as exc:
        assert "caído" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("debía fallar")

    broker = BrokerBackendClient.__new__(BrokerBackendClient)
    broker._request = MagicMock(return_value={"success": True})
    assert broker.laim_account_deactivate({"password": "x"}) == {"success": True}
    broker._request.assert_called_once_with("POST", "/laim/auth/deactivate", payload={"password": "x"})
