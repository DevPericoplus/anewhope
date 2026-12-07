"""Baja lógica de cuentas en laimweb (laim_qa D00871559da39, usuario 2026-12-07).

Textos del contrato con laim_qa: no se cambian sin cambiar su prueba.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

laimweb_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(laimweb_root))

_WEB = laimweb_root / "laim_web"
CLOSED = "Esta cuenta está dada de baja. Si quieres recuperarla, contacta con soporte."
CLOSED_EN = "This account has been closed. If you want it back, contact support."


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


def test_contract_texts_in_spanish_and_english() -> None:
    from laim_web.account_closure import account_text

    assert account_text("admin_button") == "Dar de baja"
    assert account_text("admin_button", "en") == "Close account"
    assert account_text("admin_title") == "Dar de baja la cuenta"
    assert account_text("admin_question", user="ana") == (
        "¿Dar de baja la cuenta «ana»? Ya no podrá iniciar sesión. Sus datos se conservan."
    )
    assert account_text("admin_confirm") == "Dar de baja"
    assert account_text("cancel") == "Cancelar"
    assert account_text("admin_done", user="ana") == "La cuenta «ana» se ha dado de baja."
    assert account_text("self_button") == "Darme de baja"
    assert account_text("self_button", "en") == "Close my account"
    assert account_text("self_title") == "Darme de baja"
    assert account_text("self_password") == "Contraseña"
    assert account_text("self_confirm") == "Darme de baja"
    assert account_text("self_done") == "Tu cuenta se ha dado de baja."
    assert account_text("wrong_password") == "Contraseña incorrecta"
    assert account_text("login_closed") == CLOSED
    assert account_text("login_closed", "en") == CLOSED_EN
    assert account_text("cancel", "fr") == "Cancelar"


def test_login_shows_the_closed_account_message() -> None:
    from laim_web.adapters import laim_api_client

    raw = "Error del broker backend: 403 - " + CLOSED
    assert laim_api_client._sanitize_login_error(raw) == CLOSED
    assert laim_api_client.MSG_ACCOUNT_CLOSED == CLOSED
    # Con clave errónea backend_core responde lo de siempre.
    assert laim_api_client._sanitize_login_error("Credenciales no válidas") == "Credenciales no válidas"


def test_self_deactivation_client_uses_the_session() -> None:
    from laim_web.adapters import laim_api_client

    with patch.object(laim_api_client, "_request_middleware", return_value={"success": True}) as req:
        assert laim_api_client.laim_deactivate_own_account("Clave1", "acc", "ses") == {"success": True}
    req.assert_called_once_with(
        "POST",
        "/laim/auth/deactivate",
        payload={"password": "Clave1"},
        access_token="acc",
        session_token="ses",
    )


def test_admin_deactivation_sends_who_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    from laim_web import account_closure

    seen: dict = {}

    def fake(identity, method, path, payload=None):
        seen.update(identity=identity, method=method, path=path, payload=payload)
        return {"success": True}

    monkeypatch.setattr(account_closure, "support_admin_call", fake)
    account_closure.deactivate_by_admin(1, 7, 3, "root")
    assert seen == {
        "identity": 1,
        "method": "POST",
        "path": "/laim/support/users/7/deactivate",
        "payload": {"requested_by_user_id": 3, "requested_by": "root"},
    }


def test_lector_cannot_deactivate_others(monkeypatch: pytest.MonkeyPatch) -> None:
    from laim_web import account_closure

    def fail_forward(*_args, **_kwargs):
        raise AssertionError("un lector no puede reenviar support_ops")

    monkeypatch.setattr("laim_web.config_ops.laim_support_forward", fail_forward)
    result = account_closure.deactivate_by_admin(4, 7, 9, "ana")
    assert result["success"] is False


def test_row_leaves_the_listing_only_when_the_remote_confirms() -> None:
    from laim_web.account_closure import apply_admin_deactivation

    rows = [{"user_id": 1, "user_name": "root"}, {"user_id": 7, "user_name": "ana"}]
    kept, notice, error = apply_admin_deactivation(rows, 7, "ana", {"success": True})
    assert [r["user_id"] for r in kept] == [1]
    assert notice == "La cuenta «ana» se ha dado de baja."
    assert error == ""
    kept, notice, error = apply_admin_deactivation(
        rows, 7, "ana", {"success": False, "error": "La cuenta ya está dada de baja."}
    )
    assert kept == rows
    assert notice == ""
    assert error == "La cuenta ya está dada de baja."
    kept, _notice, error = apply_admin_deactivation(rows, 7, "ana", {"success": False})
    assert kept == rows
    assert error == "No se pudo dar de baja la cuenta."


def test_self_outcome_messages() -> None:
    from laim_web.account_closure import self_deactivation_outcome

    assert self_deactivation_outcome({"success": True}) == (True, "Tu cuenta se ha dado de baja.")
    assert self_deactivation_outcome({"success": False, "error": "Contraseña incorrecta"}) == (
        False,
        "Contraseña incorrecta",
    )
    assert self_deactivation_outcome({"success": False, "error": "Error de conexión: x"}) == (
        False,
        "No se pudo dar de baja la cuenta. Inténtelo más tarde.",
    )


def test_support_gateway_route_for_laim_maintenance() -> None:
    gateway = (_WEB / "support_gateway.py").read_text(encoding="utf-8")
    web = (_WEB / "laim_web.py").read_text(encoding="utf-8")
    assert "/laim/support/users/{user_id}/deactivate" in gateway
    assert '"/api/support/users/{user_id:int}/deactivate", support_user_deactivate, methods=["POST"]' in web


def test_admin_ui_has_the_button_and_the_confirmation() -> None:
    panel = (_WEB / "components" / "config_general_panel.py").read_text(encoding="utf-8")
    mixin = (_WEB / "laim_config_mixin.py").read_text(encoding="utf-8")
    for element_id in (
        "cfg-user-deactivate-btn",
        "cfg-deactivate-modal",
        "cfg-deactivate-question",
        "cfg-deactivate-confirm",
        "cfg-deactivate-cancel",
        "cfg-users-notice",
        "cfg-users-error",
    ):
        assert f'id="{element_id}"' in panel, element_id
    for key in ("admin_button", "admin_title", "admin_confirm", "cancel"):
        assert f'account_text("{key}")' in panel, key
    assert "ask_cfg_user_deactivate" in panel
    assert "confirm_cfg_user_deactivate" in panel
    assert "cancel_cfg_user_deactivate" in panel
    assert "deactivate_by_admin" in mixin
    assert "apply_admin_deactivation" in mixin


def test_self_ui_is_in_the_session_panels_and_closes_the_session() -> None:
    component = (_WEB / "components" / "account_closure.py").read_text(encoding="utf-8")
    index = (_WEB / "pages" / "index.py").read_text(encoding="utf-8")
    shell = (_WEB / "components" / "portal_shell.py").read_text(encoding="utf-8")
    auth = (_WEB / "components" / "auth_modals.py").read_text(encoding="utf-8")
    mixin = (_WEB / "laim_config_mixin.py").read_text(encoding="utf-8")
    for element_id in (
        "self-close-account-btn",
        "self-close-modal",
        "self-close-password",
        "self-close-confirm",
        "self-close-cancel",
        "self-close-error",
        "account-closed-notice",
        "account-closed-notice-close",
    ):
        assert f'id="{element_id}"' in component, element_id
    for key in ("self_button", "self_title", "self_password", "self_confirm", "cancel"):
        assert f'account_text("{key}")' in component, key
    assert "close_my_account_button()" in index
    assert "close_my_account_button()" in shell
    assert "account_closure_modals()" in auth
    assert "laim_deactivate_own_account" in mixin
    assert "self_deactivation_outcome" in mixin
    assert "handle_logout" in mixin
