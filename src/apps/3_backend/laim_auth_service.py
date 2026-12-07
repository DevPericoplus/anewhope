"""Servicio de autenticación LAIM (login, registro, sesiones JWT)."""

from __future__ import annotations

import importlib.util
import logging
import os
import secrets
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _load_module(relative_path: str, module_name: str) -> Any:
    """Carga módulo desde ruta relativa al repo."""
    module_path = Path(__file__).resolve().parents[3] / relative_path
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"No se pudo cargar {relative_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_jwt_mod = _load_module(
    "src/2_shared_application/services/jwt_service.py", "laim_jwt_service"
)
_session_mod = _load_module(
    "src/2_shared_application/services/session_service.py", "laim_session_service"
)
_session_entities = _load_module(
    "src/1_shared_domain/entities/session.py", "laim_session_entities_svc"
)
_storage_adapter = _load_module(
    "src/apps/3_backend/4_infrastructure/persistence/storage_adapter.py",
    "laim_storage_adapter",
)
_env_settings = _load_module(
    "src/2_shared_application/config/env_settings.py", "laim_env_settings_auth"
)
_cap_siteverify = _load_module(
    "src/apps/3_backend/4_infrastructure/captcha/cap_siteverify.py",
    "laim_cap_siteverify",
)

JwtService = _jwt_mod.JwtService
JwtSettings = _jwt_mod.JwtSettings
JwtAlgorithm = _session_entities.JwtAlgorithm
SessionService = _session_mod.SessionService
CreateSessionRequest = _session_mod.CreateSessionRequest
SessionExpiredError = _session_mod.SessionExpiredError
InvalidTokenError = _session_mod.InvalidTokenError
SessionStatus = _session_entities.SessionStatus
load_laim_mariadb_settings = _storage_adapter.load_laim_mariadb_settings

_laim_session_repo_mod = _load_module(
    "src/2_shared_application/adapters/laim_mariadb_session_repository.py",
    "laim_mariadb_session_repository_svc",
)
_laim_user_repo_mod = _load_module(
    "src/2_shared_application/adapters/laim_user_repository.py",
    "laim_user_repository_svc",
)
_laim_crypto_mod = _load_module(
    "src/2_shared_application/security/laim_password_crypto.py",
    "laim_password_crypto_svc",
)

LaimMariaDbSessionRepository = _laim_session_repo_mod.LaimMariaDbSessionRepository
create_laim_session_engine = _laim_session_repo_mod.create_laim_session_engine
LaimUserRepository = _laim_user_repo_mod.LaimUserRepository
hash_reset_token = _laim_user_repo_mod.hash_reset_token
decrypt_password = _laim_crypto_mod.decrypt_password
encrypt_password = _laim_crypto_mod.encrypt_password

MSG_INVALID_CREDENTIALS = "Usuario o credenciales inválidas"
# La cadena middleware/broker reconoce «bloqueada por seguridad» y laimweb lo
# muestra con la vía de desbloqueo (menú Contacto).
MSG_ACCOUNT_LOCKED = (
    "Cuenta bloqueada por seguridad tras demasiados intentos fallidos"
)
MSG_USER_DISABLED = "El usuario no está habilitado"
# Baja lógica (active = 0). Solo se muestra con la contraseña correcta; con
# una errónea, MSG_INVALID_CREDENTIALS. La cadena reconoce «dada de baja».
MSG_ACCOUNT_CLOSED = (
    "Esta cuenta está dada de baja. Si quieres recuperarla, contacta con soporte."
)
MSG_ACCOUNT_CLOSED_EN = (
    "This account has been closed. If you want it back, contact support."
)
MSG_SELF_DEACTIVATED = "Tu cuenta se ha dado de baja."
MSG_WRONG_PASSWORD = "Contraseña incorrecta"
MSG_SESSION_REQUIRED = "Se requiere sesión"
EVENT_ACCOUNT_DEACTIVATED = "account_deactivated"
DEACTIVATED_BY_SELF = "self"
LOCK_REASON_TOO_MANY_ATTEMPTS = "TOO_MANY_ATTEMPTS"
MSG_RESET_MISMATCH = "Las contraseñas no coinciden"
MSG_RESET_TOO_SHORT = "La contraseña debe tener al menos 8 caracteres"
MSG_RESET_INVALID = "El enlace no es válido o ha caducado"
MSG_RESET_CHANGED = "La contraseña ha sido cambiada"


class LaimAuthError(Exception):
    """Error de autenticación LAIM."""

    pass


@dataclass(frozen=True)
class LaimTokenResponse:
    """Respuesta de tokens LAIM."""

    success: bool
    user_id: int = 0
    user_name: str = ""
    organization_id: int = 0
    identity_type_id: int = 0
    access_token: str = ""
    session_token: str = ""
    access_expires_at: int = 0
    session_expires_at: int = 0
    session_id: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serializa a diccionario."""
        payload = {
            "success": self.success,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "organization_id": self.organization_id,
            "identity_type_id": self.identity_type_id,
            "access_token": self.access_token,
            "session_token": self.session_token,
            "access_expires_at": self.access_expires_at,
            "session_expires_at": self.session_expires_at,
            "session_id": self.session_id,
        }
        if not self.success:
            payload["error"] = self.error
        return payload


class LaimAuthService:
    """Orquesta autenticación LAIM contra laim_core_db."""

    DEFAULT_ORG_NAME = "laim"
    DEFAULT_IDENTITY_TYPE_ID = 4
    # Fallos de clave seguidos desde el último login correcto o desbloqueo.
    MAX_FAILED_ATTEMPTS = 5

    def __init__(self, user_repo: Any | None = None, auditoria: Any | None = None) -> None:
        self._logger = logging.getLogger("LaimAuthService")
        self._auditoria = auditoria
        if user_repo is not None:
            self._user_repo = user_repo
            self._session_repo = None
            self._session_service = None
            return
        settings = load_laim_mariadb_settings()
        engine = create_laim_session_engine(settings)
        self._user_repo = LaimUserRepository(engine)
        self._session_repo = LaimMariaDbSessionRepository(engine)
        self._session_service = SessionService(
            jwt_service=self._build_jwt_service(),
            session_repository=self._session_repo,
        )
        if self._auditoria is None:
            self._auditoria = self._build_auditoria(engine)

    def _build_jwt_service(self) -> JwtService:
        """Construye JwtService con secretos dedicados LAIM."""
        protected = _env_settings.load_protected_settings() or {}
        access_secret = os.environ.get(
            "LAIM_JWT_ACCESS_SECRET",
            protected.get("laim_jwt_access_secret_key")
            or protected.get("jwt_access_secret_key", "laim-access-secret"),
        )
        session_secret = os.environ.get(
            "LAIM_JWT_SESSION_SECRET",
            protected.get("laim_jwt_session_secret_key")
            or protected.get("jwt_session_secret_key", "laim-session-secret"),
        )
        algorithm = os.environ.get(
            "LAIM_JWT_ALGORITHM",
            protected.get("laim_jwt_algorithm")
            or protected.get("jwt_algorithm", "HS256"),
        )
        access_ttl = int(
            os.environ.get(
                "LAIM_JWT_ACCESS_TTL_SECONDS",
                protected.get("laim_jwt_access_expiration_seconds")
                or protected.get("jwt_access_expiration_seconds", 900),
            )
        )
        session_ttl = int(
            os.environ.get(
                "LAIM_JWT_SESSION_TTL_SECONDS",
                protected.get("laim_jwt_session_expiration_seconds")
                or protected.get("jwt_session_expiration_seconds", 2700),
            )
        )
        return JwtService(
            JwtSettings(
                access_secret=str(access_secret),
                session_secret=str(session_secret),
                access_ttl_seconds=access_ttl,
                session_ttl_seconds=session_ttl,
                algorithm=JwtAlgorithm(str(algorithm)),
            )
        )

    def login(
        self,
        user_name: str,
        password: str,
        ip_address: str = "",
        user_agent: str = "",
    ) -> LaimTokenResponse:
        """Autentica usuario LAIM (sin OTP).

        Cada clave errónea queda en ``laim_auth_logs`` con el nombre de la
        cuenta; la quinta seguida bloquea (``login_blocked``).
        """
        user = self._user_repo.get_user_by_name(user_name.strip())
        if user is None:
            self._log_failure(user_name, "USER_NOT_FOUND", "Usuario no existe", ip_address, user_agent)
            return LaimTokenResponse(success=False, error=MSG_INVALID_CREDENTIALS)
        user_name = user.user_name

        if not user.active:
            return self._closed_account_login(user, password, ip_address, user_agent)

        if user.blocked:
            self._log_failure(user_name, "USER_BLOCKED", "Usuario bloqueado o inactivo", ip_address, user_agent)
            if (
                user.blocked
                and self._user_repo.last_block_reason(user_name)
                == LOCK_REASON_TOO_MANY_ATTEMPTS
            ):
                return LaimTokenResponse(success=False, error=MSG_ACCOUNT_LOCKED)
            return LaimTokenResponse(success=False, error=MSG_USER_DISABLED)

        try:
            decrypted = decrypt_password(user.user_password)
        except ValueError:
            self._log_failure(user_name, "DECRYPT_ERROR", "Error al descifrar contraseña", ip_address, user_agent)
            return LaimTokenResponse(success=False, error=MSG_INVALID_CREDENTIALS)

        if decrypted != password:
            self._log_failure(user_name, "INVALID_PASSWORD", "Contraseña inválida", ip_address, user_agent)
            failed = self._user_repo.count_failed_password_attempts(user_name)
            if failed >= self.MAX_FAILED_ATTEMPTS:
                self._user_repo.set_user_blocked(user_name, blocked=True)
                self._user_repo.append_auth_log(
                    user_name=user_name,
                    event="login_blocked",
                    status="blocked",
                    ip_address=ip_address,
                    user_agent=user_agent,
                    details={
                        "reason": LOCK_REASON_TOO_MANY_ATTEMPTS,
                        "failed_attempts": failed,
                    },
                )
                self._record_auditoria_usuario(
                    "bloqueo", user_name=user_name, user_id=user.user_id
                )
                return LaimTokenResponse(success=False, error=MSG_ACCOUNT_LOCKED)
            return LaimTokenResponse(success=False, error=MSG_INVALID_CREDENTIALS)

        try:
            response = self._session_service.create_session(
                CreateSessionRequest(
                    user_id=user.user_id,
                    organization_id=user.organization_id,
                    identity_type_id=user.identity_type_id,
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
            )
        except Exception as exc:
            self._logger.error("Error creando sesión LAIM: %s", exc, exc_info=True)
            return LaimTokenResponse(success=False, error="No se pudo iniciar sesión")

        token_pair = response.token_pair
        self._user_repo.append_auth_log(
            user_name=user_name,
            event="login_success",
            status="success",
            ip_address=ip_address,
            session_id=response.session.session_id,
            user_agent=user_agent,
        )
        self._record_auditoria_usuario(
            "login",
            user_name=user.user_name,
            user_id=user.user_id,
            session_id=response.session.session_id,
        )
        self._logger.info(
            "[laimweb] Login exitoso user_id=%s org_id=%s",
            user.user_id,
            user.organization_id,
        )
        return LaimTokenResponse(
            success=True,
            user_id=user.user_id,
            user_name=user.user_name,
            organization_id=user.organization_id,
            identity_type_id=user.identity_type_id,
            access_token=token_pair.access_token,
            session_token=token_pair.session_token,
            access_expires_at=token_pair.access_expires_at,
            session_expires_at=token_pair.session_expires_at,
            session_id=token_pair.session_id,
        )

    def _closed_account_login(
        self, user: Any, password: str, ip_address: str, user_agent: str
    ) -> LaimTokenResponse:
        """Cuenta dada de baja: solo la clave correcta lo revela.

        Con clave errónea responde como siempre. Esos fallos no cuentan para
        el bloqueo de 5 intentos (``error_code`` distinto de
        INVALID_PASSWORD): ``blocked`` de una cuenta de baja no se toca.
        """
        try:
            matches = decrypt_password(user.user_password) == password
        except ValueError:
            matches = False
        if not matches:
            self._log_failure(
                user.user_name,
                "DEACTIVATED_INVALID_PASSWORD",
                "Contraseña inválida en cuenta dada de baja",
                ip_address,
                user_agent,
            )
            return LaimTokenResponse(success=False, error=MSG_INVALID_CREDENTIALS)
        self._log_failure(
            user.user_name, "USER_DEACTIVATED", "Cuenta dada de baja", ip_address, user_agent
        )
        return LaimTokenResponse(success=False, error=MSG_ACCOUNT_CLOSED)

    def deactivate_self(
        self,
        access_token: str,
        session_token: str,
        password: str,
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        """El usuario de la sesión da de baja su cuenta (pide la clave actual).

        Baja lógica: ``active = 0``. Se revocan sus sesiones y los enlaces de
        recuperación pendientes; ningún dato se borra ni se anonimiza.
        """
        ctx = self.resolve_optional_session_context(access_token, session_token)
        user_id = int(ctx.get("user_id") or 0)
        user = self._user_repo.get_user_by_id(user_id) if user_id else None
        if user is None or not user.active:
            return {"success": False, "error": MSG_SESSION_REQUIRED, "http_status": 401}
        try:
            matches = decrypt_password(user.user_password) == (password or "")
        except ValueError:
            matches = False
        if not matches:
            self._user_repo.append_auth_log(
                user_name=user.user_name,
                event="login_attempt",
                status="failed",
                ip_address=ip_address,
                user_agent=user_agent,
                details={
                    "error_code": "DEACTIVATE_INVALID_PASSWORD",
                    "detail": "Contraseña inválida al darse de baja",
                },
            )
            return {"success": False, "error": MSG_WRONG_PASSWORD}
        if not self._user_repo.deactivate_user(user.user_id, DEACTIVATED_BY_SELF):
            return {"success": False, "error": MSG_SESSION_REQUIRED, "http_status": 401}
        revoked = self._user_repo.revoke_user_sessions(user.user_id)
        self._user_repo.invalidate_pending_reset_tokens(user.user_id)
        self._user_repo.append_auth_log(
            user_name=user.user_name,
            event=EVENT_ACCOUNT_DEACTIVATED,
            status="success",
            ip_address=ip_address,
            session_id=str(ctx.get("session_id") or "") or None,
            user_agent=user_agent,
            details={
                "action": "self_deactivate",
                "user_id": user.user_id,
                "by": DEACTIVATED_BY_SELF,
                "revoked_sessions": revoked,
            },
        )
        self._logger.info("[laimweb] Baja lógica por el usuario user_id=%s", user.user_id)
        return {"success": True, "message": MSG_SELF_DEACTIVATED}

    def refresh(self, session_token: str) -> LaimTokenResponse:
        """Renueva tokens LAIM."""
        try:
            token_pair = self._session_service.refresh_access_token(session_token)
        except SessionExpiredError:
            return LaimTokenResponse(success=False, error="Sesión expirada")
        except InvalidTokenError:
            return LaimTokenResponse(success=False, error="Token inválido")
        except Exception as exc:
            self._logger.error("Error renovando tokens LAIM: %s", exc, exc_info=True)
            return LaimTokenResponse(success=False, error="No se pudo renovar la sesión")

        return LaimTokenResponse(
            success=True,
            user_id=token_pair.user_id,
            organization_id=token_pair.organization_id,
            identity_type_id=token_pair.identity_type_id,
            access_token=token_pair.access_token,
            session_token=token_pair.session_token,
            access_expires_at=token_pair.access_expires_at,
            session_expires_at=token_pair.session_expires_at,
            session_id=token_pair.session_id,
        )

    def logout(self, session_token: str) -> dict[str, Any]:
        """Invalida sesión LAIM."""
        try:
            payload = self._session_service._jwt_service.validate_session_token(
                session_token
            )
            self._session_service.invalidate_session(
                payload.session_id, reason="logout"
            )
            self._record_auditoria_usuario(
                "logout",
                user_name=str(getattr(payload, "user_name", "") or ""),
                user_id=int(getattr(payload, "user_id", 0) or 0) or None,
                session_id=payload.session_id,
            )
            if self._auditoria is not None:
                try:
                    self._auditoria.safe_close_session(payload.session_id)
                except Exception as audit_exc:
                    self._logger.warning("auditoría logout visita: %s", audit_exc)
            return {"success": True}
        except Exception as exc:
            self._logger.warning("Logout LAIM fallido: %s", exc)
            return {"success": False, "error": str(exc)}

    def get_session_permissions(self, identity_type_id: int) -> dict[str, Any]:
        """Obtiene permisos de bajo nivel para el rol."""
        permissions = self._user_repo.get_low_level_permissions(identity_type_id)
        return {"success": True, "permissions": permissions}

    def register(
        self,
        user_name: str,
        password: str,
        password_confirm: str,
        user_email: str,
        full_name: str,
        user_mobile: str | None = None,
        hcaptcha_token: str = "",
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        """Registro público de usuario LAIM (rol Lector)."""
        if password != password_confirm:
            return {"success": False, "error": "Las contraseñas no coinciden"}

        if len(password) < 8:
            return {"success": False, "error": "La contraseña debe tener al menos 8 caracteres"}

        if not self._verify_hcaptcha(hcaptcha_token, ip_address):
            return {"success": False, "error": "Verificación CAPTCHA fallida"}

        org_id = self._user_repo.get_organization_id_by_name(self.DEFAULT_ORG_NAME)
        if org_id is None:
            return {"success": False, "error": "Organización LAIM no configurada"}

        if self._user_repo.user_exists(user_name.strip(), user_email):
            return {"success": False, "error": "Usuario o email ya registrados"}

        first_name, sur_name = self._split_full_name(full_name)
        encrypted_password = encrypt_password(password)
        user_id = self._user_repo.create_user(
            organization_id=org_id,
            identity_type_id=self.DEFAULT_IDENTITY_TYPE_ID,
            user_name=user_name.strip(),
            encrypted_password=encrypted_password,
            user_email=user_email,
            user_mobile=user_mobile,
            first_name=first_name,
            sur_name=sur_name,
        )
        self._user_repo.append_auth_log(
            user_name=user_name,
            event="login_success",
            status="success",
            ip_address=ip_address,
            user_agent=user_agent,
            details={"action": "register", "user_id": user_id},
        )
        self._record_auditoria_usuario("alta", user_name=user_name, user_id=user_id)
        return {
            "success": True,
            "user_id": user_id,
            "message": "Registro completado. Ya puede iniciar sesión.",
        }

    def get_status(self) -> dict[str, Any]:
        """Estado básico del subsistema LAIM."""
        org_id = self._user_repo.get_organization_id_by_name(self.DEFAULT_ORG_NAME)
        return {
            "success": True,
            "service": "laim_auth",
            "organization_configured": org_id is not None,
            "organization_id": org_id,
        }

    def request_password_reset(
        self,
        user_email: str,
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Busca usuario activo y, si existe, emite un token raw una sola vez."""
        user = self._user_repo.get_user_by_email(user_email.strip())
        if user is None:
            return {"accepted": True, "found": False}
        if not user.active or user.blocked:
            # La respuesta al usuario sigue siendo genérica. El log usa
            # valores ya declarados en el enum de laim_auth_logs: no hubo
            # token ni correo.
            self._user_repo.append_auth_log(
                user_name=user.user_name,
                event="login_blocked",
                status="blocked",
                ip_address=ip_address,
                details={
                    "reason": "password_reset_skipped",
                    "cause": "blocked" if user.blocked else "inactive",
                },
            )
            return {"accepted": True, "found": False}
        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_reset_token(raw_token)
        self._user_repo.invalidate_pending_reset_tokens(user.user_id)
        self._user_repo.create_password_reset_token(
            user_id=user.user_id,
            token_hash=token_hash,
            request_ip=ip_address,
        )
        return {
            "accepted": True,
            "found": True,
            "user_name": user.user_name,
            "token": raw_token,
        }

    def password_reset_status(self, raw_token: str) -> dict[str, Any]:
        """Valida hash + TTL + no usado. Nunca devuelve el secreto."""
        token_hash = hash_reset_token((raw_token or "").strip())
        record = self._user_repo.get_reset_token_by_hash(token_hash)
        if record is None:
            return {"valid": False, "reason": "missing"}
        if record.used_at is not None:
            return {"valid": False, "reason": "used"}
        expires = record.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(timezone.utc):
            return {"valid": False, "reason": "expired"}
        return {"valid": True}

    def confirm_password_reset(
        self,
        raw_token: str,
        password: str,
        password_confirm: str,
        ip_address: str = "",
    ) -> dict[str, Any]:
        """Cambia la contraseña con Fernet y audita password_change sin clave."""
        if password != password_confirm:
            return {"success": False, "error": MSG_RESET_MISMATCH}
        if len(password) < 8:
            return {"success": False, "error": MSG_RESET_TOO_SHORT}
        status = self.password_reset_status(raw_token)
        if not status.get("valid"):
            return {"success": False, "error": MSG_RESET_INVALID}
        token_hash = hash_reset_token(raw_token.strip())
        record = self._user_repo.get_reset_token_by_hash(token_hash)
        if record is None:
            return {"success": False, "error": MSG_RESET_INVALID}
        owner = self._user_repo.get_user_by_id(record.user_id)
        if owner is not None and not owner.active:
            # Un enlace emitido antes de la baja no cambia la clave ni reactiva.
            self._user_repo.mark_reset_token_used(record.id)
            return {"success": False, "error": MSG_ACCOUNT_CLOSED}
        encrypted_password = encrypt_password(password)
        self._user_repo.update_user_password(record.user_id, encrypted_password)
        self._user_repo.mark_reset_token_used(record.id)
        self._user_repo.invalidate_pending_reset_tokens(record.user_id)
        user = self._user_repo.get_user_by_id(record.user_id)
        user_name = user.user_name if user is not None else ""
        self._user_repo.append_auth_log(
            user_name=user_name,
            event="password_change",
            status="success",
            ip_address=ip_address,
            details={"action": "password_reset", "user_id": record.user_id},
        )
        return {"success": True, "message": MSG_RESET_CHANGED}

    def _log_failure(
        self,
        user_name: str,
        error_code: str,
        detail: str,
        ip_address: str,
        user_agent: str,
    ) -> None:
        """Registra intento fallido."""
        self._user_repo.append_auth_log(
            user_name=user_name,
            event="login_attempt",
            status="failed",
            ip_address=ip_address,
            user_agent=user_agent,
            details={"error_code": error_code, "detail": detail},
        )
        self._record_auditoria_usuario("login_fallido", user_name=user_name)

    def _split_full_name(self, full_name: str) -> tuple[str | None, str | None]:
        """Divide nombre completo en nombre y apellidos."""
        parts = full_name.strip().split()
        if not parts:
            return None, None
        if len(parts) == 1:
            return parts[0], None
        return parts[0], " ".join(parts[1:])

    def _build_auditoria(self, engine: Any) -> Any | None:
        try:
            path = Path(__file__).resolve().parent / "laim_auditoria_service.py"
            spec = importlib.util.spec_from_file_location("laim_auditoria_service_auth", path)
            if spec is None or spec.loader is None:
                return None
            module = importlib.util.module_from_spec(spec)
            sys.modules["laim_auditoria_service_auth"] = module
            spec.loader.exec_module(module)
            repo_path = (
                Path(__file__).resolve().parents[2]
                / "2_shared_application"
                / "adapters"
                / "laim_auditoria_repository.py"
            )
            repo_spec = importlib.util.spec_from_file_location(
                "laim_auditoria_repository_auth", repo_path
            )
            repo_mod = importlib.util.module_from_spec(repo_spec)
            sys.modules["laim_auditoria_repository_auth"] = repo_mod
            repo_spec.loader.exec_module(repo_mod)
            return module.LaimAuditoriaService(
                repository=repo_mod.LaimAuditoriaRepository(engine)
            )
        except Exception as exc:
            self._logger.warning("auditoría de portal no disponible: %s", exc)
            return None

    def _record_auditoria_usuario(
        self,
        accion: str,
        user_name: str,
        user_id: int | None = None,
        session_id: str | None = None,
    ) -> None:
        if self._auditoria is None:
            return
        try:
            self._auditoria.safe_record_usuario(
                accion=accion,
                user_name=user_name,
                user_id=user_id,
                session_id=session_id,
            )
        except Exception as exc:
            self._logger.warning("auditoría usuario no persistida: %s", exc)

    def _verify_hcaptcha(self, token: str, remote_ip: str) -> bool:
        """Valida token Cap CAPTCHA contra el servidor self-hosted.

        Mantiene el nombre ``_verify_hcaptcha`` por compatibilidad con
        las llamadas existentes en ``register()``. La lógica (ruta interna,
        proxy, CA, motivos en el registro) vive en ``cap_siteverify``.
        """
        result = _cap_siteverify.verify_token(token, self._cap_config(), self._logger)
        if not result.ok:
            self._logger.warning(
                "Alta rechazada por Cap (ip=%s): %s", remote_ip or "-", result.reason
            )
        return result.ok

    @staticmethod
    def _cap_config() -> Any:
        """Valores de Cap del entorno; las variables del proceso ganan."""

        def pick(env_name: str, file_value: object) -> str:
            from_env = os.environ.get(env_name, "")
            if not _cap_siteverify.is_placeholder(from_env):
                return from_env.strip()
            return str(file_value or "").strip()

        protected = _env_settings.load_protected_settings() or {}
        return _cap_siteverify.CapConfig(
            public_endpoint=pick(
                "LAIM_CAP_API_ENDPOINT",
                _env_settings.get_env_value("laim_cap_api_endpoint", ""),
            ),
            verify_endpoint=pick(
                "LAIM_CAP_VERIFY_ENDPOINT",
                _env_settings.get_env_value("laim_cap_verify_endpoint", ""),
            ),
            secret=pick(
                "LAIM_CAP_SECRET",
                protected.get("laim_cap_secret") or protected.get("laim_hcaptcha_secret"),
            ),
            proxy_url=str(_env_settings.get_env_value("proxy_url", "") or "").strip(),
            no_proxy=str(_env_settings.get_env_value("proxy_no_proxy", "") or "").strip(),
            ca_bundle=str(_env_settings.get_env_value("laim_cap_ca_bundle", "") or "").strip(),
        )

    def resolve_optional_session_context(
        self,
        access_token: str,
        session_token: str,
    ) -> dict[str, Any]:
        """Devuelve contexto de usuario si los tokens LAIM son válidos."""
        if not access_token.strip() or not session_token.strip():
            return {}

        try:
            access_payload = self._session_service._jwt_service.validate_access_token(
                access_token.strip()
            )
            session_payload = self._session_service._jwt_service.validate_session_token(
                session_token.strip()
            )
            if access_payload.session_id != session_payload.session_id:
                return {}

            context = self._session_service.get_session_context(access_token.strip())
            user = self._user_repo.get_user_by_id(context.user_id)
            return {
                "user_id": context.user_id,
                "user_name": user.user_name if user else "",
                "organization_id": context.organization_id,
                "session_id": getattr(context, "session_id", "") or "",
            }
        except Exception as exc:
            self._logger.debug("Sesión LAIM opcional no válida en contacto: %s", exc)
            return {}
