"""Operador laim_maintenance: listar/editar cuentas de laimweb (laim_users)."""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from typing import Any

_AUTH = Path(__file__).resolve().parent / "laim_auth_service.py"
_spec = importlib.util.spec_from_file_location("laim_auth_service_users_ops", _AUTH)
if _spec is None or _spec.loader is None:
    raise ImportError("No se pudo cargar laim_auth_service")
_auth = importlib.util.module_from_spec(_spec)
sys.modules["laim_auth_service_users_ops"] = _auth
_spec.loader.exec_module(_auth)

encrypt_password = _auth.encrypt_password
MSG_RESET_MISMATCH = _auth.MSG_RESET_MISMATCH
MSG_RESET_TOO_SHORT = _auth.MSG_RESET_TOO_SHORT
LaimAuthService = _auth.LaimAuthService  # fallback a laim_core_db en runtime
EVENT_ACCOUNT_DEACTIVATED = _auth.EVENT_ACCOUNT_DEACTIVATED

MSG_PASSWORD_UPDATED = "La contraseña se ha actualizado con éxito"
MSG_STATUS_BLOCKED = "La cuenta queda bloqueada."
MSG_STATUS_ACTIVE = "La cuenta queda activa."
MSG_USER_TAKEN = "El nombre de usuario ya existe"
MSG_EMAIL_TAKEN = "La dirección de e-mail ya está registrada"
MSG_NOT_FOUND = "Usuario no encontrado"
MSG_USERNAME_REQUIRED = "El usuario es obligatorio."
MSG_EMAIL_REQUIRED = "El e-mail es obligatorio."
MSG_ALREADY_CLOSED = "La cuenta ya está dada de baja."
MSG_CLOSED_NO_PASSWORD = (
    "La cuenta está dada de baja: no se puede cambiar su contraseña."
)
MSG_CLOSED_NO_STATUS = "La cuenta está dada de baja: no se puede bloquear ni activar."
MSG_OWN_ACCOUNT = (
    "No puedes dar de baja tu propia cuenta desde aquí. Usa «Darme de baja» en tu sesión."
)
MSG_ADMIN_ACCOUNT = "Una cuenta de administrador no se puede dar de baja desde aquí."
# Mismas identidades que laimweb trata como administrador (config_ops).
ADMIN_IDENTITY_TYPE_IDS = frozenset({1, 2})
DEFAULT_OPERATOR = "soporte"


def _split_full_name(full_name: str) -> tuple[str | None, str | None]:
    parts = (full_name or "").strip().split()
    if not parts:
        return None, None
    if len(parts) == 1:
        return parts[0], None
    return parts[0], " ".join(parts[1:])


class LaimUsersOpsService:
    """Misma persistencia y Fernet que el alta público; sin devolver la clave."""

    def __init__(self, user_repo: Any | None = None) -> None:
        self._logger = logging.getLogger("LaimUsersOpsService")
        if user_repo is not None:
            self._user_repo = user_repo
            return
        self._user_repo = LaimAuthService()._user_repo

    def list_users(self, query: str = "") -> dict[str, Any]:
        items = self._user_repo.list_portal_users(query)
        return {"success": True, "items": items}

    def get_user(self, user_id: int) -> dict[str, Any]:
        item = self._user_repo.get_portal_account(user_id)
        if item is None:
            return {"success": False, "error": MSG_NOT_FOUND}
        return {"success": True, "item": item}

    def update_profile(
        self,
        user_id: int,
        user_name: str,
        user_email: str,
        user_mobile: str | None = None,
        full_name: str = "",
    ) -> dict[str, Any]:
        current = self._user_repo.get_portal_account(user_id)
        if current is None:
            return {"success": False, "error": MSG_NOT_FOUND}
        name = (user_name or "").strip()
        email = (user_email or "").strip()
        if len(name) < 3:
            return {"success": False, "error": MSG_USERNAME_REQUIRED}
        if len(email) < 5:
            return {"success": False, "error": MSG_EMAIL_REQUIRED}
        mobile = (user_mobile or "").strip()
        if len(mobile) > 20:
            return {"success": False, "error": "El móvil no puede superar 20 caracteres"}
        if self._user_repo.username_taken_by_other(name, user_id):
            return {"success": False, "error": MSG_USER_TAKEN}
        if self._user_repo.email_taken_by_other(email, user_id):
            return {"success": False, "error": MSG_EMAIL_TAKEN}
        first_name, sur_name = _split_full_name(full_name)
        self._user_repo.update_portal_profile(
            user_id=user_id,
            user_name=name,
            user_email=email,
            user_mobile=mobile or None,
            first_name=first_name,
            sur_name=sur_name,
        )
        self._user_repo.append_auth_log(
            user_name=name,
            event="profile_change",
            status="success",
            details={"action": "operator_update", "user_id": user_id},
        )
        item = self._user_repo.get_portal_account(user_id)
        return {"success": True, "item": item}

    def update_password(
        self, user_id: int, password: str, password_confirm: str
    ) -> dict[str, Any]:
        current = self._user_repo.get_user_by_id(user_id)
        if current is None:
            return {"success": False, "error": MSG_NOT_FOUND}
        if not current.active:
            return {"success": False, "error": MSG_CLOSED_NO_PASSWORD}
        if password != password_confirm:
            return {"success": False, "error": MSG_RESET_MISMATCH}
        if len(password) < 8:
            return {"success": False, "error": MSG_RESET_TOO_SHORT}
        encrypted = encrypt_password(password)
        self._user_repo.update_user_password(user_id, encrypted)
        # Un bloqueo por intentos fallidos no se levanta solo: el operador
        # acaba de fijar la clave y el usuario tiene que poder entrar con ella.
        self._user_repo.set_user_blocked(current.user_name, blocked=False)
        self._user_repo.append_auth_log(
            user_name=current.user_name,
            event="password_change",
            status="success",
            details={
                "action": "operator_password",
                "user_id": user_id,
                "unblocked": True,
            },
        )
        return {"success": True, "message": MSG_PASSWORD_UPDATED}

    def set_blocked(self, user_id: int, blocked: bool) -> dict[str, Any]:
        """Bloquea o desbloquea. El login mira `blocked` antes de la clave."""
        current = self._user_repo.get_user_by_id(user_id)
        if current is None:
            return {"success": False, "error": MSG_NOT_FOUND}
        if not current.active:
            return {"success": False, "error": MSG_CLOSED_NO_STATUS}
        self._user_repo.set_user_blocked(current.user_name, blocked=bool(blocked))
        # login_blocked / success|blocked ya están en el enum de laim_auth_logs.
        self._user_repo.append_auth_log(
            user_name=current.user_name,
            event="login_blocked",
            status="blocked" if blocked else "success",
            details={
                "action": "operator_status",
                "user_id": user_id,
                "blocked": bool(blocked),
            },
        )
        item = self._user_repo.get_portal_account(user_id)
        message = MSG_STATUS_BLOCKED if blocked else MSG_STATUS_ACTIVE
        return {"success": True, "message": message, "item": item}

    def deactivate_user(
        self,
        user_id: int,
        requested_by_user_id: int | None = None,
        requested_by: str = "",
    ) -> dict[str, Any]:
        """Baja lógica por un administrador: ``active = 0``, datos intactos.

        Rechaza la cuenta de quien la pide (usa «Darme de baja»), las cuentas
        de administrador y las que ya están de baja. Revoca sus sesiones y
        los enlaces de recuperación pendientes.
        """
        current = self._user_repo.get_user_by_id(int(user_id))
        if current is None:
            return {"success": False, "error": MSG_NOT_FOUND}
        if not current.active:
            return {"success": False, "error": MSG_ALREADY_CLOSED}
        if requested_by_user_id is not None and int(requested_by_user_id) == current.user_id:
            return {"success": False, "error": MSG_OWN_ACCOUNT}
        if int(current.identity_type_id) in ADMIN_IDENTITY_TYPE_IDS:
            return {"success": False, "error": MSG_ADMIN_ACCOUNT}
        operator = (requested_by or "").strip() or DEFAULT_OPERATOR
        if not self._user_repo.deactivate_user(current.user_id, operator):
            return {"success": False, "error": MSG_ALREADY_CLOSED}
        revoked = self._user_repo.revoke_user_sessions(current.user_id)
        self._user_repo.invalidate_pending_reset_tokens(current.user_id)
        self._user_repo.append_auth_log(
            user_name=current.user_name,
            event=EVENT_ACCOUNT_DEACTIVATED,
            status="success",
            details={
                "action": "operator_deactivate",
                "user_id": current.user_id,
                "by": operator,
                "revoked_sessions": revoked,
            },
        )
        return {
            "success": True,
            "message": f"La cuenta «{current.user_name}» se ha dado de baja.",
            "user_id": current.user_id,
            "user_name": current.user_name,
        }
