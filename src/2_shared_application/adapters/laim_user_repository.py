"""Repositorio de usuarios y auth logs LAIM (laim_core_db)."""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine


@dataclass(frozen=True)
class LaimUserRecord:
    """Registro de usuario LAIM."""

    user_id: int
    organization_id: int
    identity_type_id: int
    user_name: str
    user_password: str
    user_email: str
    user_mobile: str
    user_otp: str
    active: bool
    blocked: bool


@dataclass(frozen=True)
class LaimResetTokenRecord:
    """Token de recuperación (solo hash, nunca el secreto)."""

    id: int
    user_id: int
    token_hash: str
    expires_at: datetime
    used_at: datetime | None


RESET_TOKEN_TTL = timedelta(minutes=15)

# Marcas literales de ``details`` (json.dumps con separadores por defecto),
# las mismas en MariaDB y SQLite: JSON_VALUE no existe en SQLite.
_INVALID_PASSWORD_LIKE = '%"error_code": "INVALID_PASSWORD"%'
_RESET_SKIPPED_LIKE = '%"reason": "password_reset_skipped"%'


def hash_reset_token(raw_token: str) -> str:
    """SHA-256 hex del secreto opaco (64 caracteres)."""
    return hashlib.sha256(raw_token.encode("ascii")).hexdigest()


class LaimUserRepository:
    """Acceso a laim_users, laim_organizations y laim_auth_logs."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._logger = logging.getLogger("LaimUserRepository")

    def get_user_by_name(self, user_name: str) -> LaimUserRecord | None:
        """Obtiene usuario por nombre."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT user_id, organization_id, identity_type_id,
                           user_name, user_password, user_email, user_mobile,
                           user_otp, active, blocked
                    FROM laim_users
                    WHERE user_name = :user_name
                    LIMIT 1
                    """
                ),
                {"user_name": user_name},
            ).mappings().fetchone()
        if row is None:
            return None
        return self._row_to_user(dict(row))

    def get_user_by_email(self, user_email: str) -> LaimUserRecord | None:
        """Obtiene usuario por email."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT user_id, organization_id, identity_type_id,
                           user_name, user_password, user_email, user_mobile,
                           user_otp, active, blocked
                    FROM laim_users
                    WHERE LOWER(user_email) = LOWER(:user_email)
                    LIMIT 1
                    """
                ),
                {"user_email": user_email.strip()},
            ).mappings().fetchone()
        if row is None:
            return None
        return self._row_to_user(dict(row))

    def get_user_by_id(self, user_id: int) -> LaimUserRecord | None:
        """Obtiene usuario por identificador."""
        if user_id <= 0:
            return None
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT user_id, organization_id, identity_type_id,
                           user_name, user_password, user_email, user_mobile,
                           user_otp, active, blocked
                    FROM laim_users
                    WHERE user_id = :user_id
                    LIMIT 1
                    """
                ),
                {"user_id": user_id},
            ).mappings().fetchone()
        if row is None:
            return None
        return self._row_to_user(dict(row))

    def user_exists(self, user_name: str, user_email: str) -> bool:
        """Verifica unicidad de username o email."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT COUNT(*) AS total
                    FROM laim_users
                    WHERE user_name = :user_name
                       OR LOWER(user_email) = LOWER(:user_email)
                    """
                ),
                {"user_name": user_name, "user_email": user_email.strip()},
            ).mappings().fetchone()
        return bool(row and int(row["total"]) > 0)

    def get_organization_id_by_name(self, organization_name: str) -> int | None:
        """Obtiene ID de organización por nombre."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT organization_id
                    FROM laim_organizations
                    WHERE LOWER(organization_name) = LOWER(:name)
                      AND active = 1
                    LIMIT 1
                    """
                ),
                {"name": organization_name},
            ).mappings().fetchone()
        if row is None:
            return None
        return int(row["organization_id"])

    def create_user(
        self,
        organization_id: int,
        identity_type_id: int,
        user_name: str,
        encrypted_password: str,
        user_email: str,
        user_mobile: str | None,
        first_name: str | None,
        sur_name: str | None,
    ) -> int:
        """Crea usuario LAIM con contact info."""
        user_otp = f"{secrets.randbelow(10000):04d}"
        with self._engine.begin() as conn:
            result = conn.execute(
                text(
                    """
                    INSERT INTO laim_users (
                        organization_id, identity_type_id, user_name, user_password,
                        user_email, user_mobile, user_otp, active, blocked
                    ) VALUES (
                        :organization_id, :identity_type_id, :user_name, :user_password,
                        :user_email, :user_mobile, :user_otp, 1, 0
                    )
                    """
                ),
                {
                    "organization_id": organization_id,
                    "identity_type_id": identity_type_id,
                    "user_name": user_name.strip(),
                    "user_password": encrypted_password,
                    "user_email": user_email.strip().lower(),
                    "user_mobile": (user_mobile or "").strip() or None,
                    "user_otp": user_otp,
                },
            )
            user_id = int(result.lastrowid)
            conn.execute(
                text(
                    """
                    INSERT INTO laim_user_contact_info (
                        user_id, first_name, sur_name
                    ) VALUES (:user_id, :first_name, :sur_name)
                    """
                ),
                {
                    "user_id": user_id,
                    "first_name": first_name,
                    "sur_name": sur_name,
                },
            )
        self._logger.info(
            "Usuario LAIM creado user_id=%s user_name=%s org_id=%s",
            user_id,
            user_name,
            organization_id,
        )
        return user_id

    def set_user_blocked(self, user_name: str, blocked: bool = True) -> None:
        """Marca usuario como bloqueado."""
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE laim_users SET blocked = :blocked WHERE user_name = :user_name"
                ),
                {"blocked": 1 if blocked else 0, "user_name": user_name},
            )

    def deactivate_user(self, user_id: int, deactivated_by: str) -> bool:
        """Baja lógica: ``active = 0`` con fecha y autor. Nunca borra nada.

        Solo cambia una cuenta activa; devuelve False si ya estaba de baja o
        no existe. Los datos de la cuenta (contacto, tickets, foro, logs)
        no se tocan: la baja no es un borrado ni una anonimización.
        """
        with self._engine.begin() as conn:
            result = conn.execute(
                text(
                    """
                    UPDATE laim_users
                    SET active = 0,
                        deactivated_at = CURRENT_TIMESTAMP,
                        deactivated_by = :deactivated_by
                    WHERE user_id = :user_id
                      AND COALESCE(active, 1) = 1
                    """
                ),
                {"user_id": user_id, "deactivated_by": deactivated_by},
            )
        return int(result.rowcount or 0) == 1

    def revoke_user_sessions(self, user_id: int) -> int:
        """Revoca todas las sesiones activas de la cuenta (laim_sessions)."""
        with self._engine.begin() as conn:
            result = conn.execute(
                text(
                    """
                    UPDATE laim_sessions
                    SET status = 'revoked'
                    WHERE user_id = :user_id
                      AND status = 'active'
                    """
                ),
                {"user_id": user_id},
            )
        return int(result.rowcount or 0)

    def count_failed_password_attempts(self, user_name: str) -> int:
        """Fallos de contraseña seguidos desde el último reinicio del contador.

        Reinician: login correcto, bloqueo o desbloqueo (``login_blocked``,
        también el del operador) y cambio de clave. Sin ventana de tiempo
        (esperar no borra los fallos) y por ``id``, no por ``timestamp``: la
        columna es la hora de la sesión MariaDB y no se compara con un
        ``datetime`` de Python. Solo cuenta ``INVALID_PASSWORD``: usuario
        inexistente, cuenta bloqueada o clave ilegible no son fallos de clave.
        """
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT COUNT(*) AS total
                    FROM laim_auth_logs
                    WHERE user_name = :user_name
                      AND event = 'login_attempt'
                      AND status = 'failed'
                      AND details LIKE :invalid_password
                      AND id > (
                          SELECT COALESCE(MAX(id), 0)
                          FROM laim_auth_logs
                          WHERE user_name = :user_name
                            AND (
                                event = 'login_success'
                                OR (event = 'login_blocked'
                                    AND COALESCE(details, '') NOT LIKE :reset_skipped)
                                OR (event = 'password_change' AND status = 'success')
                            )
                      )
                    """
                ),
                {
                    "user_name": user_name,
                    "invalid_password": _INVALID_PASSWORD_LIKE,
                    "reset_skipped": _RESET_SKIPPED_LIKE,
                },
            ).mappings().fetchone()
        return int(row["total"]) if row else 0

    def last_block_reason(self, user_name: str) -> str:
        """``reason`` del último bloqueo, o "" si lo último fue un desbloqueo.

        La recuperación pedida por una cuenta bloqueada deja un
        ``login_blocked`` (``password_reset_skipped``) que no cambia el estado:
        no cuenta ni aquí ni como reinicio del contador.
        """
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT status, details
                    FROM laim_auth_logs
                    WHERE user_name = :user_name
                      AND event = 'login_blocked'
                      AND status IN ('blocked', 'success')
                      AND COALESCE(details, '') NOT LIKE :reset_skipped
                    ORDER BY id DESC
                    LIMIT 1
                    """
                ),
                {"user_name": user_name, "reset_skipped": _RESET_SKIPPED_LIKE},
            ).mappings().fetchone()
        if row is None or row["status"] != "blocked":
            return ""
        try:
            details = json.loads(row["details"] or "{}")
        except (TypeError, ValueError):
            return ""
        return str(details.get("reason") or "") if isinstance(details, dict) else ""

    def append_auth_log(
        self,
        user_name: str,
        event: str,
        status: str,
        ip_address: str = "",
        session_id: str | None = None,
        user_agent: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        """Registra evento de autenticación."""
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO laim_auth_logs (
                        user_name, event, status, ip_address, session_id, user_agent, details
                    ) VALUES (
                        :user_name, :event, :status, :ip_address, :session_id, :user_agent, :details
                    )
                    """
                ),
                {
                    "user_name": user_name,
                    "event": event,
                    "status": status,
                    "ip_address": ip_address or None,
                    "session_id": session_id,
                    "user_agent": user_agent or None,
                    "details": json.dumps(details or {}, ensure_ascii=False),
                },
            )

    def list_portal_users(self, query: str = "") -> list[dict[str, Any]]:
        """Listado operador: id, nombre, email, móvil y bloqueo. Sin contraseña.

        Las cuentas dadas de baja (``active = 0``) no salen.
        """
        needle = (query or "").strip()
        like = f"%{needle.lower()}%"
        sql = """
            SELECT u.user_id, u.user_name, u.user_email, u.user_mobile,
                   u.blocked, c.first_name, c.sur_name
            FROM laim_users u
            LEFT JOIN laim_user_contact_info c ON c.user_id = u.user_id
            WHERE COALESCE(u.active, 1) = 1
        """
        params: dict[str, Any] = {}
        if needle:
            sql += """
              AND (LOWER(u.user_name) LIKE :like
                   OR LOWER(u.user_email) LIKE :like)
            """
            params["like"] = like
        sql += " ORDER BY u.user_id ASC"
        with self._engine.connect() as conn:
            rows = conn.execute(text(sql), params).mappings().fetchall()
        return [self._row_to_portal_account(dict(row)) for row in rows]

    def get_portal_account(self, user_id: int) -> dict[str, Any] | None:
        """Detalle operador (campos del alta, sin contraseña). None si es baja."""
        if user_id <= 0:
            return None
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT u.user_id, u.user_name, u.user_email, u.user_mobile,
                           u.blocked, c.first_name, c.sur_name
                    FROM laim_users u
                    LEFT JOIN laim_user_contact_info c ON c.user_id = u.user_id
                    WHERE u.user_id = :user_id
                      AND COALESCE(u.active, 1) = 1
                    LIMIT 1
                    """
                ),
                {"user_id": user_id},
            ).mappings().fetchone()
        if row is None:
            return None
        return self._row_to_portal_account(dict(row))

    def username_taken_by_other(self, user_name: str, user_id: int) -> bool:
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT user_id FROM laim_users
                    WHERE user_name = :user_name AND user_id <> :user_id
                    LIMIT 1
                    """
                ),
                {"user_name": user_name.strip(), "user_id": user_id},
            ).mappings().fetchone()
        return row is not None

    def email_taken_by_other(self, user_email: str, user_id: int) -> bool:
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT user_id FROM laim_users
                    WHERE LOWER(user_email) = LOWER(:user_email)
                      AND user_id <> :user_id
                    LIMIT 1
                    """
                ),
                {"user_email": user_email.strip(), "user_id": user_id},
            ).mappings().fetchone()
        return row is not None

    def update_portal_profile(
        self,
        user_id: int,
        user_name: str,
        user_email: str,
        user_mobile: str | None,
        first_name: str | None,
        sur_name: str | None,
    ) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE laim_users
                    SET user_name = :user_name,
                        user_email = :user_email,
                        user_mobile = :user_mobile
                    WHERE user_id = :user_id
                    """
                ),
                {
                    "user_id": user_id,
                    "user_name": user_name.strip(),
                    "user_email": user_email.strip().lower(),
                    "user_mobile": (user_mobile or "").strip() or None,
                },
            )
            existing = conn.execute(
                text("SELECT user_id FROM laim_user_contact_info WHERE user_id = :user_id"),
                {"user_id": user_id},
            ).mappings().fetchone()
            if existing is None:
                conn.execute(
                    text(
                        """
                        INSERT INTO laim_user_contact_info (user_id, first_name, sur_name)
                        VALUES (:user_id, :first_name, :sur_name)
                        """
                    ),
                    {"user_id": user_id, "first_name": first_name, "sur_name": sur_name},
                )
            else:
                conn.execute(
                    text(
                        """
                        UPDATE laim_user_contact_info
                        SET first_name = :first_name, sur_name = :sur_name
                        WHERE user_id = :user_id
                        """
                    ),
                    {"user_id": user_id, "first_name": first_name, "sur_name": sur_name},
                )

    @staticmethod
    def _row_to_portal_account(row: dict[str, Any]) -> dict[str, Any]:
        first = str(row.get("first_name") or "").strip()
        sur = str(row.get("sur_name") or "").strip()
        full_name = " ".join(part for part in (first, sur) if part)
        blocked = bool(row.get("blocked"))
        return {
            "user_id": int(row["user_id"]),
            "user_name": str(row["user_name"]),
            "user_email": str(row["user_email"]),
            "user_mobile": str(row.get("user_mobile") or ""),
            "full_name": full_name,
            "blocked": blocked,
            "estado": "bloqueado" if blocked else "activo",
        }

    def update_user_password(self, user_id: int, encrypted_password: str) -> None:
        """Actualiza la contraseña Fernet del usuario."""
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE laim_users
                    SET user_password = :user_password
                    WHERE user_id = :user_id
                    """
                ),
                {"user_password": encrypted_password, "user_id": user_id},
            )

    def create_password_reset_token(
        self,
        user_id: int,
        token_hash: str,
        request_ip: str = "",
        expires_at: datetime | None = None,
    ) -> int:
        """Guarda el hash SHA-256 de un token de recuperación (15 min)."""
        expires = expires_at or (datetime.now(timezone.utc) + RESET_TOKEN_TTL)
        if expires.tzinfo is not None:
            expires = expires.replace(tzinfo=None)
        with self._engine.begin() as conn:
            result = conn.execute(
                text(
                    """
                    INSERT INTO laim_password_reset_tokens (
                        user_id, token_hash, expires_at, request_ip
                    ) VALUES (
                        :user_id, :token_hash, :expires_at, :request_ip
                    )
                    """
                ),
                {
                    "user_id": user_id,
                    "token_hash": token_hash,
                    "expires_at": expires,
                    "request_ip": request_ip or None,
                },
            )
            return int(result.lastrowid)

    def get_reset_token_by_hash(self, token_hash: str) -> LaimResetTokenRecord | None:
        """Obtiene un token de recuperación por hash."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT id, user_id, token_hash, expires_at, used_at
                    FROM laim_password_reset_tokens
                    WHERE token_hash = :token_hash
                    LIMIT 1
                    """
                ),
                {"token_hash": token_hash},
            ).mappings().fetchone()
        if row is None:
            return None
        expires_at = row["expires_at"]
        used_at = row["used_at"]
        if isinstance(expires_at, str):
            expires_at = datetime.fromisoformat(expires_at)
        if isinstance(used_at, str):
            used_at = datetime.fromisoformat(used_at)
        return LaimResetTokenRecord(
            id=int(row["id"]),
            user_id=int(row["user_id"]),
            token_hash=str(row["token_hash"]),
            expires_at=expires_at,
            used_at=used_at,
        )

    def mark_reset_token_used(self, token_id: int) -> None:
        """Marca el token como usado (el enlace deja de servir)."""
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE laim_password_reset_tokens
                    SET used_at = CURRENT_TIMESTAMP
                    WHERE id = :token_id
                    """
                ),
                {"token_id": token_id},
            )

    def invalidate_pending_reset_tokens(self, user_id: int) -> None:
        """Invalida tokens pendientes del mismo usuario."""
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE laim_password_reset_tokens
                    SET used_at = CURRENT_TIMESTAMP
                    WHERE user_id = :user_id
                      AND used_at IS NULL
                    """
                ),
                {"user_id": user_id},
            )

    def get_low_level_permissions(self, identity_type_id: int) -> dict[str, bool]:
        """Obtiene permisos de bajo nivel para un rol."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text("SELECT * FROM laim_low_level_permissions WHERE id_permissions = :id"),
                {"id": identity_type_id},
            ).mappings().fetchone()
        if row is None:
            return {}
        permissions: dict[str, bool] = {}
        for key, value in dict(row).items():
            if key == "id_permissions":
                continue
            permissions[key] = bool(value)
        return permissions

    @staticmethod
    def _row_to_user(row: dict[str, Any]) -> LaimUserRecord:
        """Convierte fila SQL a LaimUserRecord."""
        return LaimUserRecord(
            user_id=int(row["user_id"]),
            organization_id=int(row["organization_id"]),
            identity_type_id=int(row["identity_type_id"]),
            user_name=str(row["user_name"]),
            user_password=str(row["user_password"]),
            user_email=str(row["user_email"]),
            user_mobile=str(row.get("user_mobile") or ""),
            user_otp=str(row.get("user_otp") or ""),
            active=bool(row.get("active")),
            blocked=bool(row.get("blocked")),
        )
