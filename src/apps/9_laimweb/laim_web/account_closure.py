"""Baja lógica de cuentas en laimweb: textos y reglas sin Reflex.

Una cuenta dada de baja es ``laim_users.active = 0`` en backend_core: no se
borra ni se anonimiza nada. Aquí solo se decide qué se muestra y qué se
envía; la regla vive en backend_core (``LaimUsersOpsService.deactivate_user``
y ``LaimAuthService.deactivate_self``).

laimweb no tiene todavía selector de idioma: la interfaz usa ``es`` y los
textos en inglés quedan junto a ellos para cuando lo tenga.
"""

from __future__ import annotations

from typing import Any

from laim_web.config_ops import support_admin_call

DEFAULT_LANG = "es"

ACCOUNT_TEXTS: dict[str, dict[str, str]] = {
    "es": {
        "admin_button": "Dar de baja",
        "admin_title": "Dar de baja la cuenta",
        "admin_question": (
            "¿Dar de baja la cuenta «{user}»? Ya no podrá iniciar sesión. "
            "Sus datos se conservan."
        ),
        "admin_confirm": "Dar de baja",
        "cancel": "Cancelar",
        "admin_done": "La cuenta «{user}» se ha dado de baja.",
        "admin_failed": "No se pudo dar de baja la cuenta.",
        "self_button": "Darme de baja",
        "self_title": "Darme de baja",
        "self_hint": "Ya no podrás iniciar sesión. Tus datos se conservan.",
        "self_password": "Contraseña",
        "self_confirm": "Darme de baja",
        "self_done": "Tu cuenta se ha dado de baja.",
        "wrong_password": "Contraseña incorrecta",
        "password_required": "Introduzca su contraseña.",
        "self_failed": "No se pudo dar de baja la cuenta. Inténtelo más tarde.",
        "login_closed": (
            "Esta cuenta está dada de baja. Si quieres recuperarla, contacta con soporte."
        ),
        "close": "Cerrar",
    },
    "en": {
        "admin_button": "Close account",
        "admin_title": "Close the account",
        "admin_question": (
            "Close the account “{user}”? It will no longer be able to sign in. "
            "Its data is kept."
        ),
        "admin_confirm": "Close account",
        "cancel": "Cancel",
        "admin_done": "The account “{user}” has been closed.",
        "admin_failed": "The account could not be closed.",
        "self_button": "Close my account",
        "self_title": "Close my account",
        "self_hint": "You will no longer be able to sign in. Your data is kept.",
        "self_password": "Password",
        "self_confirm": "Close my account",
        "self_done": "Your account has been closed.",
        "wrong_password": "Wrong password",
        "password_required": "Enter your password.",
        "self_failed": "The account could not be closed. Try again later.",
        "login_closed": "This account has been closed. If you want it back, contact support.",
        "close": "Close",
    },
}


def account_text(key: str, lang: str = DEFAULT_LANG, **values: str) -> str:
    """Texto de la baja en ``lang`` (``es`` si no existe)."""
    table = ACCOUNT_TEXTS.get(lang) or ACCOUNT_TEXTS[DEFAULT_LANG]
    return table[key].format(**values) if values else table[key]


def deactivate_by_admin(
    identity_type_id: int,
    target_user_id: int,
    session_user_id: int,
    session_user_name: str,
) -> dict[str, Any]:
    """Pide la baja de otra cuenta por support_ops con quién la pide.

    backend_core rechaza la propia cuenta, las de administrador y las que ya
    están de baja; aquí solo se manda quién la pide.
    """
    return support_admin_call(
        identity_type_id,
        "POST",
        f"/laim/support/users/{int(target_user_id)}/deactivate",
        {
            "requested_by_user_id": int(session_user_id or 0) or None,
            "requested_by": str(session_user_name or ""),
        },
    )


def apply_admin_deactivation(
    rows: list[dict[str, Any]],
    target_user_id: int,
    target_user_name: str,
    result: dict[str, Any],
) -> tuple[list[dict[str, Any]], str, str]:
    """(filas, aviso, error) tras la respuesta remota.

    Solo si el remoto confirma, la fila sale del listado. Si falla, las filas
    quedan como estaban y se muestra el error.
    """
    if not result.get("success"):
        error = str(result.get("error") or "").strip() or account_text("admin_failed")
        return list(rows), "", error
    kept = [row for row in rows if int(row.get("user_id") or 0) != int(target_user_id)]
    return kept, account_text("admin_done", user=target_user_name), ""


def self_deactivation_outcome(result: dict[str, Any]) -> tuple[bool, str]:
    """(baja hecha, mensaje) de ``POST /laim/auth/deactivate``."""
    if result.get("success"):
        return True, account_text("self_done")
    error = str(result.get("error") or "")
    if error == account_text("wrong_password"):
        return False, error
    return False, account_text("self_failed")
