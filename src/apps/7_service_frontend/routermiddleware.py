"""Capa de orquestación con reglas de negocio y validaciones."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import importlib.util
import json
import logging
import os
import secrets
import shlex
import uuid
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

try:
    from .broker_backend_client import (
        BrokerBackendClient,
        BrokerBackendCommunicationError,
    )
    from .interfacetobackend import InterfaceToBackend
except ImportError:  # pragma: no cover - soporte para ejecuciones fuera de paquete
    from broker_backend_client import (
        BrokerBackendClient,
        BrokerBackendCommunicationError,
    )
    from interfacetobackend import InterfaceToBackend

# Importar servicios DDD (Domain-Driven Design) usando importlib
# Los directorios numerados (1_shared_domain, 2_shared_application) no pueden
# importarse directamente en Python, por lo que usamos carga dinámica


def _load_dto_module(module_name: str, filename: str) -> Any:
    """Carga un módulo de DTOs desde el paquete compartido."""

    module_path = (
        Path(__file__).resolve().parents[3]
        / "src/2_shared_application/dtos"
        / filename
    )
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise BusinessRuleError(
            "No se pudo cargar el módulo de DTOs compartidos"
        )
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _load_env_settings_module(module_name: str) -> Any:
    """Carga el módulo de configuración compartida."""

    module_path = (
        Path(__file__).resolve().parents[3]
        / "src/2_shared_application/config/env_settings.py"
    )
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise BusinessRuleError("No se pudo cargar el módulo de configuración")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_domain_dtos = _load_dto_module("shared_domain_dtos", "domain_dtos.py")
_security_dtos = _load_dto_module("shared_security_dtos", "security_dtos.py")

OrganizationDto = _domain_dtos.OrganizationDto
UserDto = _domain_dtos.UserDto
RoleDto = _security_dtos.RoleDto
BasicPermissionDto = _security_dtos.BasicPermissionDto
LowLevelPermissionDto = _security_dtos.LowLevelPermissionDto
ManageRoleByOrgDto = _security_dtos.ManageRoleByOrgDto


# ============================================================================
# Cargar módulos DDD (Domain-Driven Design) dinámicamente
# ============================================================================

def _load_ddd_module(module_name: str, relative_path: str) -> Any:
    """Carga un módulo DDD desde la estructura numerada."""
    module_path = Path(__file__).resolve().parents[3] / relative_path
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"No se pudo cargar el módulo DDD: {relative_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


# Cargar servicios DDD
_jwt_service_module = _load_ddd_module(
    "ddd_jwt_service", "src/2_shared_application/services/jwt_service.py"
)
_session_service_module = _load_ddd_module(
    "ddd_session_service", "src/2_shared_application/services/session_service.py"
)
_json_session_repository_module = _load_ddd_module(
    "ddd_json_session_repository",
    "src/2_shared_application/adapters/json_session_repository.py",
)
_session_entities_module = _load_ddd_module(
    "ddd_session_entities", "src/1_shared_domain/entities/session.py"
)
_account_identity_module = _load_ddd_module(
    "ddd_account_identity", "src/1_shared_domain/account_identity.py"
)

# Extraer clases de los módulos cargados
JwtService = _jwt_service_module.JwtService
DddJwtSettings = _jwt_service_module.JwtSettings
DddTokenExpiredError = _jwt_service_module.TokenExpiredError
DddTokenValidationError = _jwt_service_module.TokenValidationError

SessionService = _session_service_module.SessionService
CreateSessionRequest = _session_service_module.CreateSessionRequest
DddSessionExpiredError = _session_service_module.SessionExpiredError
DddInvalidTokenError = _session_service_module.InvalidTokenError

JsonSessionRepository = _json_session_repository_module.JsonSessionRepository

JwtAlgorithm = _session_entities_module.JwtAlgorithm
TokenType = _session_entities_module.TokenType
UserSessionContext = _session_entities_module.UserSessionContext

AccountIdentityError = _account_identity_module.AccountIdentityError
IDENTITY_INDIVIDUAL = _account_identity_module.IDENTITY_INDIVIDUAL
IDENTITY_ORG_ADMIN = _account_identity_module.IDENTITY_ORG_ADMIN
parse_login_identifier = _account_identity_module.parse_login_identifier
generate_organization_acronym = _account_identity_module.generate_organization_acronym
resolve_public_registration_identity = (
    _account_identity_module.resolve_public_registration_identity
)
reject_internal_identity_from_public_ui = (
    _account_identity_module.reject_internal_identity_from_public_ui
)
match_user_record_for_login = _account_identity_module.match_user_record_for_login

MSG_UNSUPPORTED_TOKEN_ALGORITHM = "Algoritmo de token no soportado"
MSG_INVALID_CREDENTIALS = "Usuario o credenciales inválidas"
MSG_LAIM_INVALID_CREDENTIALS = "Credenciales no válidas"
MSG_LAIM_LOGIN_UNAVAILABLE = "No se pudo iniciar sesión. Inténtelo más tarde."
MSG_LAIM_ACCOUNT_LOCKED = (
    "Cuenta bloqueada por seguridad tras demasiados intentos fallidos"
)
MSG_LAIM_USER_DISABLED = "El usuario no está habilitado. Contacta con soporte."
MSG_LAIM_ACCOUNT_CLOSED = (
    "Esta cuenta está dada de baja. Si quieres recuperarla, contacta con soporte."
)
MSG_USER_BLOCKED_OR_INACTIVE = "Usuario bloqueado o inactivo"
MSG_USER_BLOCKED_TOO_MANY_ATTEMPTS = "Usuario bloqueado por intentos fallidos"
MSG_INVALID_OTP = "OTP inválido"
MSG_USER_NOT_FOUND = "Usuario no encontrado"
MSG_EMAIL_ALREADY_REGISTERED = "Ese email ya está registrado"
MSG_USERNAME_ALREADY_EXISTS = "Ese nombre de usuario ya existe en este ámbito"
MSG_INTERNAL_ROLE_FORBIDDEN = "No se puede asignar un rol interno desde esta interfaz"


def _normalize_otp_code(value: str | int | None) -> str:
    """Normaliza un OTP a 4 dígitos (conserva ceros a la izquierda)."""
    text = str(value or "").strip()
    if text.isdigit() and 1 <= len(text) <= 4:
        return text.zfill(4)
    return text


def _otp_codes_match(stored: str | int | None, submitted: str | int | None) -> bool:
    """Compara OTP almacenado y enviado sin perder ceros iniciales."""
    left = _normalize_otp_code(stored)
    right = _normalize_otp_code(submitted)
    return bool(left) and left == right


def _laim_login_user_message(detail: str) -> str:
    """Traduce fallos de login LAIM a un mensaje seguro para el usuario.

    «Credenciales no válidas» solo cuando el broker devolvió 400 con
    «credenciales» (backend_core rechazó la clave). Bloqueo e inhabilitación
    pasan; red, 5xx, 422 o fallo de sesión son «inténtelo más tarde».
    """
    lowered = detail.lower()
    if "bloqueada por seguridad" in lowered:
        return MSG_LAIM_ACCOUNT_LOCKED
    if "dada de baja" in lowered:
        return MSG_LAIM_ACCOUNT_CLOSED
    if "no está habilitado" in lowered or "no esta habilitado" in lowered:
        return MSG_LAIM_USER_DISABLED
    if " 400 - " in detail and "credenciales" in lowered:
        return MSG_LAIM_INVALID_CREDENTIALS
    return MSG_LAIM_LOGIN_UNAVAILABLE


def laim_login_http_status(message: str) -> int:
    """Código HTTP de /laim/login para cada mensaje de `_laim_login_user_message`."""
    if message == MSG_LAIM_INVALID_CREDENTIALS:
        return 400
    if message in (MSG_LAIM_ACCOUNT_LOCKED, MSG_LAIM_USER_DISABLED, MSG_LAIM_ACCOUNT_CLOSED):
        return 403
    return 502


@dataclass(frozen=True)
class JwtSettings:
    """Configura los secretos y algoritmos JWT desde variables de entorno."""

    access_secret: str
    session_secret: str
    algorithm: str
    access_ttl_seconds: int
    session_ttl_seconds: int


def get_jwt_settings() -> JwtSettings:
    """Obtiene la configuración JWT desde el entorno."""

    protected = _load_protected_jwt_settings()
    return JwtSettings(
        access_secret=os.environ.get(
            "JWT_ACCESS_SECRET",
            protected.get("jwt_access_secret_key", "access-secret"),
        ),
        session_secret=os.environ.get(
            "JWT_SESSION_SECRET",
            protected.get("jwt_session_secret_key", "session-secret"),
        ),
        algorithm=os.environ.get(
            "JWT_ALGORITHM",
            protected.get("jwt_algorithm", "HS256"),
        ),
        access_ttl_seconds=int(
            os.environ.get(
                "JWT_ACCESS_TTL_SECONDS",
                protected.get("jwt_access_expiration_seconds", 900),
            )
        ),
        session_ttl_seconds=int(
            os.environ.get(
                "JWT_SESSION_TTL_SECONDS",
                protected.get("jwt_session_expiration_seconds", 2700),
            )
        ),
    )


class TokenValidationError(Exception):
    """Error de validación de token JWT."""


class TokenExpiredError(Exception):
    """Error de expiración de token JWT."""


class BusinessRuleError(Exception):
    """Error por incumplimiento de reglas de negocio."""


def _load_protected_jwt_settings() -> dict[str, str]:
    """Carga secretos JWT desde protected_values.py si existe."""

    env_settings = _load_env_settings_module("middleware_env_settings")
    return {
        "jwt_access_secret_key": env_settings.get_protected_value(
            "jwt_access_secret_key"
        ),
        "jwt_session_secret_key": env_settings.get_protected_value(
            "jwt_session_secret_key"
        ),
        "jwt_algorithm": env_settings.get_protected_value("jwt_algorithm"),
        "jwt_access_expiration_seconds": env_settings.get_protected_value(
            "jwt_access_expiration_seconds"
        ),
        "jwt_session_expiration_seconds": env_settings.get_protected_value(
            "jwt_session_expiration_seconds"
        ),
    }


def _load_protected_storage_settings() -> dict[str, str]:
    """Carga la configuración de almacenamiento desde protected_values.py."""

    env_settings = _load_env_settings_module("middleware_env_settings")
    return {
        "broker_backend_base_url": env_settings.get_protected_value(
            "broker_backend_base_url", "http://localhost:8008"
        ),
        "storage_mode": env_settings.get_env_value("STORAGE_MODE", "mock"),
        "active_sync_db_jsons": env_settings.get_env_value(
            "ACTIVE_SYNC_DB_JSONS", "1"
        ),
    }


class StorageMode(str, Enum):
    """Modos de persistencia de datos."""

    MOCK_ONLY = "mock"
    MOCK_AND_DB = "mock_and_db"
    DB_ONLY = "db_only"


def _parse_storage_mode(raw_value: str | None) -> StorageMode:
    """Normaliza el modo de almacenamiento."""

    normalized = (raw_value or "").strip().lower()
    if normalized == StorageMode.MOCK_AND_DB.value:
        return StorageMode.MOCK_AND_DB
    if normalized == StorageMode.DB_ONLY.value:
        return StorageMode.DB_ONLY
    return StorageMode.MOCK_ONLY


@dataclass(frozen=True)
class _SyncDataset:
    """Define un dataset para sincronización."""

    name: str
    json_path: Path
    key_fields: tuple[str, ...]
    fetch: Any


@dataclass(frozen=True)
class _SyncDiff:
    """Resultado de comparación entre broker y JSON."""

    added: list[tuple[Any, ...]]
    updated: list[tuple[Any, ...]]
    removed: list[tuple[Any, ...]]
    invalid_json: list[dict[str, Any]]

    @property
    def has_changes(self) -> bool:
        """Indica si hay cambios a aplicar."""

        return bool(self.added or self.updated or self.removed or self.invalid_json)


def _build_record_map(
    records: list[dict[str, Any]], key_fields: tuple[str, ...]
) -> tuple[dict[tuple[Any, ...], dict[str, Any]], list[dict[str, Any]]]:
    """Construye un mapa de registros por clave."""

    mapping: dict[tuple[Any, ...], dict[str, Any]] = {}
    invalid: list[dict[str, Any]] = []
    for record in records:
        key = tuple(record.get(field) for field in key_fields)
        if any(value is None for value in key):
            invalid.append(record)
            continue
        mapping[key] = record
    return mapping, invalid


def _record_signature(record: dict[str, Any]) -> str:
    """Genera una firma estable para comparar registros."""

    return json.dumps(record, sort_keys=True, ensure_ascii=False, default=str)


@dataclass(frozen=True)
class SessionContext:
    """Contexto de sesión validado.

    Incluye los tokens originales para propagación a servicios downstream.
    Esto permite mantener el contexto de seguridad en todo el flujo
    (Security by Design).
    """

    user_id: int
    organization_id: int
    identity_type_id: int
    access_payload: dict[str, Any]
    session_payload: dict[str, Any]
    access_token: str = ""  # Token JWT original para propagación
    session_token: str = ""  # Token de sesión original para propagación

    @property
    def authorization_header(self) -> str:
        """Retorna el header Authorization formateado."""
        if self.access_token:
            return f"Bearer {self.access_token}"
        return ""


@dataclass(frozen=True)
class TokenPair:
    """Par de tokens generados para la sesión."""

    user_id: int
    organization_id: int
    identity_type_id: int
    access_token: str
    session_token: str
    access_expires_at: int
    session_expires_at: int
    session_id: str | None = None


@dataclass(frozen=True)
class UserCreationResult:
    """Resultado de creación de usuario."""

    user_id: int
    organization_id: int
    identity_type_id: int


def _base64url_decode(value: str) -> bytes:
    """Decodifica un valor base64url con padding automático."""

    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _base64url_encode(value: bytes) -> str:
    """Codifica bytes en base64url sin padding."""

    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("utf-8")


def _utc_now() -> datetime:
    """Obtiene la fecha actual en UTC."""

    return datetime.now(tz=timezone.utc)


def _to_iso_utc(value: datetime) -> str:
    """Convierte un datetime a ISO 8601 en UTC."""

    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(value: str) -> datetime:
    """Convierte un string ISO 8601 a datetime en UTC."""

    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _decode_jwt(token: str, secret: str, algorithm: str) -> dict[str, Any]:
    """Decodifica y valida un JWT con HMAC-SHA256."""

    try:
        header_b64, payload_b64, signature_b64 = token.split(".")
    except ValueError as exc:
        raise TokenValidationError("Formato de token inválido") from exc

    header = json.loads(_base64url_decode(header_b64))
    payload = json.loads(_base64url_decode(payload_b64))

    if header.get("alg") != algorithm:
        raise TokenValidationError(MSG_UNSUPPORTED_TOKEN_ALGORITHM)

    if algorithm != "HS256":
        raise TokenValidationError(MSG_UNSUPPORTED_TOKEN_ALGORITHM)

    signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
    expected_signature = hmac.new(
        secret.encode("utf-8"), signing_input, hashlib.sha256
    ).digest()
    expected_signature_b64 = base64.urlsafe_b64encode(expected_signature).rstrip(b"=")
    if not hmac.compare_digest(expected_signature_b64, signature_b64.encode("utf-8")):
        raise TokenValidationError("Firma de token inválida")

    exp = payload.get("exp")
    if exp is None:
        raise TokenValidationError("El token no incluye expiración")
    if time.time() >= float(exp):
        raise TokenExpiredError("El token ha expirado")

    return payload


def _encode_jwt(payload: dict[str, Any], secret: str, algorithm: str) -> str:
    """Codifica un JWT con HMAC-SHA256."""

    if algorithm != "HS256":
        raise TokenValidationError(MSG_UNSUPPORTED_TOKEN_ALGORITHM)

    header = {"alg": algorithm, "typ": "JWT"}
    header_b64 = _base64url_encode(
        json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    payload_b64 = _base64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
    signature = hmac.new(
        secret.encode("utf-8"), signing_input, hashlib.sha256
    ).digest()
    signature_b64 = _base64url_encode(signature)
    return f"{header_b64}.{payload_b64}.{signature_b64}"


def _load_cipher_module(module_path: Path) -> Any:
    """Carga dinámicamente el módulo de cifrado."""

    spec = importlib.util.spec_from_file_location("custom_cipher_lib", module_path)
    if spec is None or spec.loader is None:
        raise BusinessRuleError("No se pudo cargar el módulo de cifrado")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_common_security_module(module_path: Path) -> Any:
    """Carga dinámicamente el módulo de seguridad compartida."""

    spec = importlib.util.spec_from_file_location("common_security", module_path)
    if spec is None or spec.loader is None:
        raise BusinessRuleError("No se pudo cargar el módulo de seguridad compartida")
    module = importlib.util.module_from_spec(spec)
    sys.modules["common_security"] = module
    spec.loader.exec_module(module)
    return module


# QA 3.2.8 (usuario, 2026-11-10): ningún script copiado desde laimweb llegó a
# instalar LAIM. Este script delega siempre en el instalador que publica
# laim_maintenance — en Mac el `install-laim.sh` del DMG (comprueba macOS 12,
# deja el PATH y pregunta idioma), en Linux el .deb/.rpm con el gestor del
# sistema (que instala sus dependencias) — y no imprime un éxito propio: el
# instalador ya dice cómo seguir (`laim init`). Con `curl | bash` la entrada
# estándar es el propio script, así que las preguntas del instalador se leen de
# /dev/tty cuando hay terminal, y si no, de /dev/null (valores por defecto).
_LAIM_INSTALL_SCRIPT_HEADER = """#!/usr/bin/env bash
set -euo pipefail

LAIM_INSTALL_URL={url}
LAIM_INSTALL_FILE={filename}

tmp_dir="$(mktemp -d)"
laim_mount=""
laim_cleanup() {{
  if [ -n "$laim_mount" ]; then
    hdiutil detach "$laim_mount" -quiet 2>/dev/null || hdiutil detach "$laim_mount" -force -quiet 2>/dev/null || true
  fi
  rm -rf "$tmp_dir"
}}
trap laim_cleanup EXIT

laim_has_tty() {{
  [ -r /dev/tty ] && (: </dev/tty) 2>/dev/null
}}

laim_interactive() {{
  if laim_has_tty; then
    "$@" </dev/tty
  else
    "$@" </dev/null
  fi
}}

echo "Descargando $LAIM_INSTALL_FILE..."
curl -fsSL "$LAIM_INSTALL_URL" -o "$tmp_dir/$LAIM_INSTALL_FILE"
"""

_LAIM_INSTALL_SCRIPT_LINUX_ROOT = """
laim_as_root() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    echo "Para instalar LAIM hace falta ser root o tener sudo. Ejecute este script como root." >&2
    exit 1
  fi
}

# apt descarga como el usuario _apt: el paquete tiene que poder leerse.
chmod 755 "$tmp_dir"
chmod 644 "$tmp_dir/$LAIM_INSTALL_FILE"
"""

_LAIM_INSTALL_SCRIPT_BODY_BY_PLATFORM: dict[str, str] = {
    "linux_deb": _LAIM_INSTALL_SCRIPT_LINUX_ROOT + """
if ! command -v apt-get >/dev/null 2>&1; then
  echo "Este instalador requiere un sistema basado en Debian/Ubuntu (apt)." >&2
  exit 1
fi
echo "Instalando con apt..."
laim_interactive laim_as_root apt-get install -y "$tmp_dir/$LAIM_INSTALL_FILE"
""",
    "linux_rpm": _LAIM_INSTALL_SCRIPT_LINUX_ROOT + """
if command -v dnf >/dev/null 2>&1; then
  echo "Instalando con dnf..."
  laim_interactive laim_as_root dnf install -y "$tmp_dir/$LAIM_INSTALL_FILE"
elif command -v yum >/dev/null 2>&1; then
  echo "Instalando con yum..."
  laim_interactive laim_as_root yum install -y "$tmp_dir/$LAIM_INSTALL_FILE"
elif command -v rpm >/dev/null 2>&1; then
  echo "Instalando con rpm..."
  laim_interactive laim_as_root rpm -i "$tmp_dir/$LAIM_INSTALL_FILE"
else
  echo "Este instalador requiere un sistema basado en RHEL/Fedora (dnf, yum o rpm)." >&2
  exit 1
fi
""",
    "mac_intel": """
echo "Montando la imagen de disco..."
laim_mount="$tmp_dir/mnt"
mkdir -p "$laim_mount"
if ! hdiutil attach "$tmp_dir/$LAIM_INSTALL_FILE" -nobrowse -readonly -quiet -mountpoint "$laim_mount"; then
  laim_mount=""
  echo "No se pudo montar la imagen .dmg." >&2
  exit 1
fi
if [ ! -f "$laim_mount/install-laim.sh" ]; then
  echo "La imagen .dmg no contiene install-laim.sh." >&2
  exit 1
fi
laim_interactive bash "$laim_mount/install-laim.sh"
""",
}
_LAIM_INSTALL_SCRIPT_BODY_BY_PLATFORM["mac_silicon"] = _LAIM_INSTALL_SCRIPT_BODY_BY_PLATFORM["mac_intel"]


def _laim_install_script_body(platform: str, download_url: str, filename: str) -> str:
    """Arma el script de instalación completo para una plataforma soportada.

    platform ya viene validado por el caller (apife.py) contra el mismo
    conjunto que laimweb ofrece en pantalla: mac_intel, mac_silicon,
    linux_deb, linux_rpm.
    """
    header = _LAIM_INSTALL_SCRIPT_HEADER.format(
        url=shlex.quote(download_url), filename=shlex.quote(filename)
    )
    body = _LAIM_INSTALL_SCRIPT_BODY_BY_PLATFORM[platform]
    return header + body


class RouterMiddleware:
    """Orquestador de reglas de negocio y validaciones."""

    def __init__(
        self,
        interface: InterfaceToBackend,
        jwt_settings: JwtSettings,
        broker_client: BrokerBackendClient | None = None,
    ) -> None:
        self._interface = interface
        self._jwt_settings = jwt_settings
        self._logger = logging.getLogger("middlewarefe.router")
        self._sync_logger = self._build_sync_logger()
        self._storage_mode = self._get_storage_mode()
        self._broker_client = broker_client or BrokerBackendClient(
            base_url=self._get_broker_base_url()
        )

        # Inicializar servicios DDD para gestión de sesiones y JWT
        self._logger.info("[DDD] Inicializando servicios de sesión y JWT")

        # 1. Configurar JwtService
        ddd_jwt_settings = DddJwtSettings(
            access_secret=jwt_settings.access_secret,
            session_secret=jwt_settings.session_secret,
            access_ttl_seconds=jwt_settings.access_ttl_seconds,
            session_ttl_seconds=jwt_settings.session_ttl_seconds,
            algorithm=JwtAlgorithm(jwt_settings.algorithm),
        )
        self._jwt_service = JwtService(ddd_jwt_settings)

        # 2. Configurar SessionRepository (adaptador JSON)
        sessions_file_path = self._get_sessions_file_path()
        self._session_repository = JsonSessionRepository(sessions_file_path)

        # 2b. Las sesiones LAIM (login vía backend_core) viven en
        # laim_core_db.laim_sessions (MariaDB), no en sessions.json. Se añade
        # como respaldo de solo lectura para que _validate_tokens encuentre
        # también esas sesiones. Si no hay LAIM_READER_DSN o la conexión
        # falla, se degrada a solo JSON (comportamiento previo) sin romper
        # el arranque del servicio.
        self._session_repository = self._wrap_with_laim_session_repository(
            self._session_repository
        )

        # 3. Configurar SessionService (orquestador)
        self._session_service = SessionService(
            jwt_service=self._jwt_service,
            session_repository=self._session_repository,
        )

        self._logger.info("[DDD] Servicios DDD inicializados correctamente")

    def _get_storage_mode(self) -> StorageMode:
        """Obtiene el modo de almacenamiento configurado.
        
        CRÍTICO: En producción (entorno 'pro') solo se permite db_only.
        Si se detecta otro modo, se fuerza a db_only con un warning.
        """
        protected = _load_protected_storage_settings()
        raw_mode = os.environ.get("STORAGE_MODE", protected.get("storage_mode", "mock"))
        mode = _parse_storage_mode(raw_mode)
        
        # Validación de seguridad para producción
        environment = os.environ.get("ENVIRONMENT", "").lower()
        if environment == "pro" and mode != StorageMode.DB_ONLY:
            self._logger.warning(
                "SEGURIDAD: En producción solo se permite storage_mode=db_only. "
                "Forzando cambio de '%s' a 'db_only'",
                mode.value
            )
            return StorageMode.DB_ONLY
        
        return mode

    def _get_broker_base_url(self) -> str:
        """Obtiene la URL base del broker backend."""

        protected = _load_protected_storage_settings()
        return os.environ.get(
            "BROKER_BACKEND_BASE_URL",
            protected.get("broker_backend_base_url", "http://localhost:8008"),
        )

    def _get_sync_log_path(self) -> Path:
        """Resuelve la ruta del log de sincronización."""

        root_path = Path(__file__).resolve().parents[3]
        return root_path / "src/apps/7_service_frontend/logs/sync_database_and_jsons.log"

    def _build_sync_logger(self) -> logging.Logger:
        """Configura el logger específico de sincronización."""

        logger = logging.getLogger("middlewarefe.sync")
        if any(
            isinstance(handler, logging.FileHandler)
            and Path(handler.baseFilename) == self._get_sync_log_path()
            for handler in logger.handlers
        ):
            return logger
        logger.setLevel(logging.INFO)
        log_path = self._get_sync_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_path, encoding="utf-8")
        formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        return logger

    def _get_sync_interval_seconds(self) -> int:
        """Obtiene el intervalo de sincronización en segundos."""

        return int(os.environ.get("SYNC_DATABASE_INTERVAL_SECONDS", "300"))

    def _is_sync_enabled(self) -> bool:
        """Indica si la sincronización periódica está habilitada."""

        protected = _load_protected_storage_settings()
        raw_value = os.environ.get(
            "ACTIVE_SYNC_DB_JSONS", protected.get("active_sync_db_jsons", "1")
        )
        normalized = str(raw_value).strip().lower()
        return normalized in {"1", "true", "yes", "on"}

    def _should_use_broker_reads(self) -> bool:
        """Determina si se deben leer datos desde el broker."""

        return self._storage_mode == StorageMode.DB_ONLY

    def _should_replicate(self) -> bool:
        """Determina si se deben replicar datos en el broker."""

        return self._storage_mode == StorageMode.MOCK_AND_DB

    async def run_periodic_sync(self) -> None:
        """Ejecuta la sincronización periódica en segundo plano.
        
        CRÍTICO: En producción (entorno 'pro') la sincronización está deshabilitada
        por seguridad para evitar exponer datos en archivos JSON.
        """
        # Verificación de seguridad para producción
        environment = os.environ.get("ENVIRONMENT", "").lower()
        if environment == "pro":
            self._sync_logger.info(
                "SEGURIDAD: Sincronización deshabilitada en producción. "
                "Los datos solo se gestionan en MariaDB."
            )
            return

        if self._storage_mode == StorageMode.MOCK_ONLY:
            self._sync_logger.info(
                "Sincronización deshabilitada (STORAGE_MODE=mock)."
            )
            return
        if not self._is_sync_enabled():
            self._sync_logger.info(
                "Sincronización deshabilitada (ACTIVE_SYNC_DB_JSONS=false)."
            )
            return
        interval = max(self._get_sync_interval_seconds(), 30)
        self._sync_logger.info(
            "Sincronización periódica iniciada intervalo=%s segundos", interval
        )
        try:
            while True:
                await asyncio.to_thread(self.sync_database_and_jsons)
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            self._sync_logger.info("Sincronización periódica detenida.")
            raise

    def sync_database_and_jsons(self) -> None:
        """Sincroniza las tablas del broker con los JSON locales."""

        if self._storage_mode == StorageMode.MOCK_ONLY:
            return
        if not self._is_sync_enabled():
            return
        datasets = [
            _SyncDataset(
                name="users",
                json_path=self._get_users_file_path(),
                key_fields=("user_id",),
                fetch=self._broker_client.fetch_users,
            ),
            _SyncDataset(
                name="organizations",
                json_path=self._get_organizations_file_path(),
                key_fields=("organization_id",),
                fetch=self._broker_client.fetch_organizations,
            ),
            _SyncDataset(
                name="roles",
                json_path=self._get_roles_path(),
                key_fields=("identity_type_id",),
                fetch=self._broker_client.fetch_roles,
            ),
            _SyncDataset(
                name="basic_permissions",
                json_path=self._get_basic_permissions_path(),
                key_fields=("id",),
                fetch=self._broker_client.fetch_basic_permissions,
            ),
            _SyncDataset(
                name="low_level_permissions",
                json_path=self._get_low_level_permissions_path(),
                key_fields=("id_permissions",),
                fetch=self._broker_client.fetch_low_level_permissions,
            ),
            _SyncDataset(
                name="manage_roles_by_org",
                json_path=self._get_manage_roles_path(),
                key_fields=("id_user", "id_organization"),
                fetch=self._broker_client.fetch_manage_roles,
            ),
        ]
        for dataset in datasets:
            self._sync_single_dataset(dataset)

    def _sync_single_dataset(self, dataset: "_SyncDataset") -> None:
        """Sincroniza un dataset específico con el broker."""

        try:
            broker_records = dataset.fetch()
        except BrokerBackendCommunicationError as exc:
            self._sync_logger.error(
                "Sincronización fallida dataset=%s error=%s", dataset.name, exc
            )
            return

        json_records = self._load_json_list(dataset.json_path)
        
        # PROTECCIÓN: No sobrescribir JSON con datos si el broker devuelve vacío
        # Esto evita perder datos locales cuando el backend no tiene la tabla
        if not broker_records and json_records:
            self._sync_logger.warning(
                "Protección activada dataset=%s: broker devuelve vacío pero JSON tiene %s registros. "
                "No se sobrescribe para evitar pérdida de datos.",
                dataset.name,
                len(json_records),
            )
            return
        
        diff = self._diff_records(
            dataset.name, broker_records, json_records, dataset.key_fields
        )
        if diff.has_changes:
            self._sync_logger.info(
                "Sincronización dataset=%s añadidos=%s actualizados=%s eliminados=%s",
                dataset.name,
                diff.added,
                diff.updated,
                diff.removed,
            )
            if diff.invalid_json:
                self._sync_logger.warning(
                    "Registros JSON inválidos dataset=%s total=%s",
                    dataset.name,
                    len(diff.invalid_json),
                )
            self._sync_json_list(dataset.json_path, broker_records)
        else:
            self._sync_logger.info(
                "Sin cambios dataset=%s total=%s",
                dataset.name,
                len(broker_records),
            )

    def _load_json_list(self, data_path: Path) -> list[dict[str, Any]]:
        """Lee un JSON tipo lista desde disco."""

        if not data_path.exists():
            return []
        try:
            with data_path.open("r", encoding="utf-8") as file_handle:
                payload = json.load(file_handle)
        except json.JSONDecodeError as exc:
            self._sync_logger.error(
                "JSON inválido en %s: %s", data_path.name, exc
            )
            return []
        if not isinstance(payload, list):
            self._sync_logger.error(
                "JSON inesperado en %s, se esperaba lista", data_path.name
            )
            return []
        return [record for record in payload if isinstance(record, dict)]

    def _diff_records(
        self,
        dataset_name: str,
        broker_records: list[dict[str, Any]],
        json_records: list[dict[str, Any]],
        key_fields: tuple[str, ...],
    ) -> "_SyncDiff":
        """Calcula diferencias entre broker y JSON."""

        broker_map, invalid_broker = _build_record_map(broker_records, key_fields)
        json_map, invalid_json = _build_record_map(json_records, key_fields)
        if invalid_broker:
            self._sync_logger.warning(
                "Registros del broker sin clave dataset=%s total=%s",
                dataset_name,
                len(invalid_broker),
            )
        broker_keys = set(broker_map.keys())
        json_keys = set(json_map.keys())
        added = sorted(broker_keys - json_keys)
        removed = sorted(json_keys - broker_keys)
        updated = sorted(
            key
            for key in broker_keys & json_keys
            if _record_signature(broker_map[key])
            != _record_signature(json_map[key])
        )
        return _SyncDiff(
            added=added,
            updated=updated,
            removed=removed,
            invalid_json=invalid_json,
        )

    def _validate_token_ttl(
        self, payload: dict[str, Any], max_ttl_seconds: int, token_label: str
    ) -> None:
        """Valida la caducidad esperada del token."""

        exp = payload.get("exp")
        if exp is None:
            raise TokenValidationError(
                f"El token de {token_label} no incluye expiración"
            )
        issued_at = payload.get("iat")
        now = time.time()
        if issued_at is not None:
            if float(exp) - float(issued_at) > max_ttl_seconds:
                raise TokenValidationError(
                    f"El token de {token_label} excede la caducidad permitida"
                )
        elif float(exp) - now > max_ttl_seconds:
            raise TokenValidationError(
                f"El token de {token_label} excede la caducidad permitida"
            )

    def _validate_tokens(self, access_token: str, session_token: str) -> SessionContext:
        """Valida la presencia y vigencia de los tokens JWT.

        REFACTORIZADO: Ahora usa SessionService.get_session_context() (DDD).
        Mantiene validación adicional de session_token para compatibilidad.
        """

        self._logger.info("[DDD] Validando tokens (access + session)")

        try:
            # 1. Validar access_token y obtener contexto usando SessionService
            user_session_context = self._session_service.get_session_context(access_token)

            self._logger.info(
                "[DDD] Access token válido: user_id=%s session_id=%s",
                user_session_context.user_id,
                user_session_context.session_id,
            )

            # 2. Validar session_token con JwtService (para asegurar coherencia)
            try:
                session_payload = self._jwt_service.validate_session_token(session_token)

                # Verificar que session_token corresponda a la misma sesión
                if session_payload.session_id != user_session_context.session_id:
                    raise TokenValidationError(
                        "Los tokens no corresponden a la misma sesión"
                    )

                if session_payload.user_id != user_session_context.user_id:
                    raise TokenValidationError(
                        "Los tokens no corresponden al mismo usuario"
                    )

                self._logger.info(
                    "[DDD] Session token válido: session_id=%s",
                    session_payload.session_id,
                )

            except DddTokenExpiredError as exc:
                self._logger.warning("[DDD] Session token expirado: %s", exc)
                raise TokenExpiredError(f"Token de sesión expirado: {exc}") from exc

            except DddTokenValidationError as exc:
                self._logger.warning("[DDD] Session token inválido: %s", exc)
                raise TokenValidationError(f"Token de sesión inválido: {exc}") from exc

            # 3. Actualizar última actividad en la sesión
            self._session_repository.update_activity(
                session_id=user_session_context.session_id,
                last_activity=datetime.now(timezone.utc),
            )

            # 4. Obtener access_payload para SessionContext legacy
            # (necesario para compatibilidad con código existente)
            access_payload = self._jwt_service.decode_without_validation(access_token)
            session_payload_dict = self._jwt_service.decode_without_validation(session_token)

            # 5. Retornar SessionContext (formato legacy)
            return SessionContext(
                user_id=user_session_context.user_id,
                organization_id=user_session_context.organization_id,
                identity_type_id=user_session_context.identity_type_id,
                access_payload=access_payload,
                session_payload=session_payload_dict,
                access_token=access_token,
                session_token=session_token,
            )

        except DddSessionExpiredError as exc:
            self._logger.warning("[DDD] Sesión expirada: %s", exc)
            raise TokenExpiredError(str(exc)) from exc

        except DddInvalidTokenError as exc:
            self._logger.warning("[DDD] Token inválido: %s", exc)
            raise TokenValidationError(str(exc)) from exc

        except DddTokenExpiredError as exc:
            self._logger.warning("[DDD] Token expirado: %s", exc)
            raise TokenExpiredError(str(exc)) from exc

        except DddTokenValidationError as exc:
            self._logger.warning("[DDD] Error de validación de token: %s", exc)
            raise TokenValidationError(str(exc)) from exc

        except (TokenValidationError, TokenExpiredError):
            # Re-raise legacy exceptions (ya manejadas arriba)
            raise

        except Exception as exc:
            self._logger.error("[DDD] Error inesperado al validar tokens: %s", exc, exc_info=True)
            raise BusinessRuleError(f"No se pudo validar tokens: {exc}") from exc

    def validate_session(self, access_token: str, session_token: str) -> SessionContext:
        """Valida la sesión y retorna el contexto."""

        return self._validate_tokens(access_token, session_token)

    def issue_tokens(
        self,
        user_id: int,
        organization_id: int,
        identity_type_id: int,
        session_id: str | None = None,
        ip_address: str = "",
        user_agent: str = "",
    ) -> TokenPair:
        """Genera los tokens de acceso y sesión.

        REFACTORIZADO: Ahora usa SessionService (DDD) para toda la lógica.
        Mantiene la misma interfaz pública para compatibilidad.

        NOTA: Si se proporciona session_id, se ignora (solo para compatibilidad).
        Para renovar tokens de una sesión existente, use refresh_tokens() en su lugar.
        """

        if session_id:
            self._logger.warning(
                "[DDD] issue_tokens() llamado con session_id=%s. "
                "Este parámetro se ignora. Para renovar tokens use refresh_tokens()",
                session_id
            )

        self._logger.info(
            "[DDD] Creando nueva sesión: user_id=%s org_id=%s identity_type_id=%s",
            user_id, organization_id, identity_type_id
        )

        # Crear request DTO
        request = CreateSessionRequest(
            user_id=user_id,
            organization_id=organization_id,
            identity_type_id=identity_type_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        try:
            # Delegar a SessionService para crear nueva sesión
            response = self._session_service.create_session(request)

            self._logger.info(
                "[DDD] Tokens generados: session_id=%s access_jti=%s session_jti=%s",
                response.session.session_id,
                response.session.tokens.access_token_jti[:16],
                response.session.tokens.session_token_jti[:16],
            )

            # Retornar TokenPair (legacy format)
            return TokenPair(
                user_id=response.session.user_id,
                organization_id=response.session.organization_id,
                identity_type_id=response.session.identity_type_id,
                access_token=response.token_pair.access_token,
                session_token=response.token_pair.session_token,
                access_expires_at=response.token_pair.access_expires_at,
                session_expires_at=response.token_pair.session_expires_at,
                session_id=response.session.session_id,
            )

        except Exception as exc:
            self._logger.error("[DDD] Error al crear sesión: %s", exc, exc_info=True)
            raise BusinessRuleError(f"No se pudo generar tokens: {exc}") from exc

    def generate_file_operation_token(
        self,
        session: SessionContext,
        project_id: int,
        version_id: int,
        operation: str,
        relative_path: str = "",
        ttl_seconds: int = 300,
        override_organization_id: int = 0,
    ) -> dict[str, Any]:
        """Genera un token JWT temporal para operaciones de archivo (upload/download).

        Args:
            session: Contexto de sesión del usuario
            project_id: ID del proyecto
            version_id: ID de la versión
            operation: Tipo de operación ("upload" o "download")
            relative_path: Ruta relativa dentro de la versión
            ttl_seconds: Tiempo de vida del token en segundos (default: 5 minutos)
            override_organization_id: Si > 0, usar esta org en vez de la de sesión
                (para backoffice admin gestionando otras organizaciones)

        Returns:
            Dict con el token y metadata
        """
        now = int(time.time())
        exp = now + ttl_seconds
        jti = str(uuid.uuid4())

        org_id = override_organization_id if override_organization_id > 0 else session.organization_id

        payload = {
            "user_id": session.user_id,
            "organization_id": org_id,
            "identity_type_id": session.identity_type_id,
            "project_id": project_id,
            "version_id": version_id,
            "operation": operation,
            "relative_path": relative_path,
            "iat": now,
            "exp": exp,
            "jti": jti,
        }

        token = _encode_jwt(
            payload,
            self._jwt_settings.access_secret,
            self._jwt_settings.algorithm
        )

        return {
            "token": token,
            "expires_at": exp,
            "expires_in": ttl_seconds,
        }

    def _load_users(self, data_path: Path) -> list[UserDto]:
        """Carga los usuarios desde la fuente de datos configurada.

        En modo db_only: consulta EXCLUSIVAMENTE MariaDB vía broker.
        El JSON local se actualiza como cache pero NUNCA se lee para autenticación.

        En modo mock: consulta EXCLUSIVAMENTE el JSON local.

        En modo mock_and_db: consulta MariaDB vía broker y replica al JSON.
        """

        if self._should_use_broker_reads():
            try:
                records = self._broker_client.fetch_users()
            except BrokerBackendCommunicationError as exc:
                raise BusinessRuleError(
                    "No se pudo cargar usuarios desde el broker"
                ) from exc
            # Actualizar cache local (para debugging y cambios de modo)
            self._sync_users_cache(data_path, records)
            # RETORNAR datos de la base de datos, NO del JSON
            return [UserDto.model_validate(record) for record in records]
        try:
            with data_path.open("r", encoding="utf-8") as file_handle:
                records = json.load(file_handle)
        except FileNotFoundError as exc:
            raise BusinessRuleError("El archivo de usuarios no existe") from exc
        except json.JSONDecodeError as exc:
            raise BusinessRuleError("El archivo de usuarios no es válido") from exc
        return [UserDto.model_validate(record) for record in records]

    def _store_users(self, data_path: Path, users: list[UserDto]) -> None:
        """Guarda los usuarios con retry automático.

        IMPORTANTE: En modo db_only o mock_and_db, primero sincroniza con MariaDB
        vía broker, y luego SIEMPRE actualiza el cache JSON local. Esto garantiza:
        1. Consistencia: el JSON siempre refleja el último estado conocido
        2. Flexibilidad: permite cambiar de modo sin datos desactualizados
        3. Debugging: el JSON es útil para inspección manual

        En db_only, la lectura (_load_users) siempre consulta MariaDB, nunca el JSON.
        """

        payload = [user.model_dump() for user in users]

        # Log detallado para debugging de OTP
        admin_users = [u for u in payload if u.get("user_name") == "adminone"]
        if admin_users:
            self._logger.info(
                "_store_users() llamado - adminone OTP=%s, storage_mode=%s",
                admin_users[0].get("user_otp"),
                self._storage_mode.value,
            )

        use_broker = self._should_use_broker_reads()
        replicate = self._should_replicate()
        self._logger.info(
            "_store_users: use_broker=%s, replicate=%s",
            use_broker, replicate
        )

        if use_broker or replicate:
            max_retries = 3
            last_exception = None

            for attempt in range(max_retries):
                try:
                    self._logger.info(
                        "Llamando broker.store_users() intento %d/%d",
                        attempt + 1, max_retries
                    )
                    self._broker_client.store_users(payload)
                    self._logger.info(
                        "Usuarios sincronizados con broker (intento %d/%d)",
                        attempt + 1, max_retries
                    )
                    break  # Éxito, salir del loop
                except BrokerBackendCommunicationError as exc:
                    last_exception = exc
                    if attempt < max_retries - 1:
                        # Exponential backoff: 1s, 2s, 4s
                        sleep_time = 2 ** attempt
                        self._logger.warning(
                            "Fallo al sincronizar usuarios con broker "
                            "(intento %d/%d). Reintentando en %ds: %s",
                            attempt + 1, max_retries, sleep_time, exc
                        )
                        time.sleep(sleep_time)
                    else:
                        # Último intento falló
                        self._logger.error(
                            "Todos los intentos de sincronización con broker fallaron "
                            "tras %d intentos: %s",
                            max_retries, exc
                        )

            # Si todos los intentos fallaron, lanzar excepción
            if last_exception:
                raise BusinessRuleError(
                    f"No se pudo guardar usuarios en broker tras {max_retries} intentos. "
                    f"OTP NO sincronizado."
                ) from last_exception

        # Siempre actualizar el cache local para mantenerlo sincronizado
        self._logger.info(
            "Actualizando cache local en %s (mode=%s)",
            data_path, self._storage_mode.value
        )
        self._sync_users_cache(data_path, payload)

    def _sync_users_cache(
        self, data_path: Path, records: list[dict[str, Any]]
    ) -> None:
        """Sincroniza el cache local de usuarios con la fuente preferente."""

        self._sync_json_list(data_path, records)

    def _sync_json_list(
        self, data_path: Path, records: list[dict[str, Any]]
    ) -> None:
        """Sincroniza un JSON tipo lista con la fuente preferente."""

        try:
            data_path.parent.mkdir(parents=True, exist_ok=True)
            with data_path.open("w", encoding="utf-8") as file_handle:
                json.dump(records, file_handle, ensure_ascii=False, indent=2)
        except OSError as exc:
            self._logger.error(
                "No se pudo sincronizar %s: %s", data_path.name, exc
            )

    def _get_users_file_path(self) -> Path:
        """Resuelve la ruta del archivo de usuarios."""

        root_path = Path(__file__).resolve().parents[3]
        return Path(
            os.environ.get(
                "USERS_DATA_PATH",
                root_path / "src/2_shared_application/moks/users.json",
            )
        )

    def _get_sessions_file_path(self) -> Path:
        """Resuelve la ruta del archivo de sesiones."""

        root_path = Path(__file__).resolve().parents[3]
        return Path(
            os.environ.get(
                "SESSIONS_DATA_PATH",
                root_path / "src/2_shared_application/moks/sessions.json",
            )
        )

    def _load_protected_laim_mariadb_settings(self) -> dict[str, str]:
        """Carga la configuración LAIM (laim_core_db) desde protected_values.py."""

        env_settings = _load_env_settings_module("middleware_env_settings")
        return {
            "reader_dsn": env_settings.get_protected_value("laim_reader_dsn", ""),
        }

    def _wrap_with_laim_session_repository(self, primary: Any) -> Any:
        """Envuelve `primary` con un CompositeSessionRepository que también
        consulta laim_core_db.laim_sessions (MariaDB), donde viven las
        sesiones creadas por backend_core al hacer laim_login.

        Se degrada silenciosamente a `primary` (comportamiento previo) si
        faltan credenciales, dependencias o la conexión falla — nunca debe
        impedir que middleware arranque.
        """

        reader_dsn = os.environ.get("LAIM_READER_DSN", "").strip()
        if not reader_dsn:
            reader_dsn = str(
                self._load_protected_laim_mariadb_settings().get("reader_dsn", "")
            ).strip()
        if not reader_dsn:
            self._logger.info(
                "LAIM_READER_DSN no configurado: sesiones LAIM se validarán "
                "solo con el store JSON local (pueden fallar como "
                "SessionNotFoundError si el login fue vía backend_core)."
            )
            return primary

        try:
            laim_repo_module = _load_ddd_module(
                "ddd_laim_mariadb_session_repository",
                "src/2_shared_application/adapters/laim_mariadb_session_repository.py",
            )
            composite_module = _load_ddd_module(
                "ddd_composite_session_repository",
                "src/2_shared_application/adapters/composite_session_repository.py",
            )
            engine = laim_repo_module.create_laim_session_engine(
                {"reader_dsn": reader_dsn}, role="reader"
            )
            laim_session_repository = laim_repo_module.LaimMariaDbSessionRepository(
                engine
            )
            self._logger.info(
                "[DDD] Repositorio de sesiones LAIM (MariaDB) inicializado como "
                "respaldo de solo lectura"
            )
            return composite_module.CompositeSessionRepository(
                primary=primary,
                secondary=laim_session_repository,
                secondary_read_only=True,
            )
        except Exception as exc:
            self._logger.warning(
                "No se pudo inicializar el repositorio de sesiones LAIM "
                "(MariaDB), se usará solo el store JSON local: %s",
                exc,
            )
            return primary

    def _load_sessions_data(self, data_path: Path) -> dict[str, Any]:
        """Carga la estructura de sesiones y logs."""

        if not data_path.exists():
            return {"sessions": [], "auth_logs": []}
        try:
            with data_path.open("r", encoding="utf-8") as file_handle:
                payload = json.load(file_handle)
        except json.JSONDecodeError as exc:
            raise BusinessRuleError("El archivo de sesiones no es válido") from exc
        if not isinstance(payload, dict):
            raise BusinessRuleError("La estructura de sesiones no es válida")
        payload.setdefault("sessions", [])
        payload.setdefault("auth_logs", [])
        return payload

    def _store_sessions_data(self, data_path: Path, payload: dict[str, Any]) -> None:
        """Guarda la estructura de sesiones y logs."""

        data_path.parent.mkdir(parents=True, exist_ok=True)
        with data_path.open("w", encoding="utf-8") as file_handle:
            json.dump(payload, file_handle, ensure_ascii=False, indent=2)

    def _find_session_record(
        self,
        payload: dict[str, Any],
        access_jti: str,
        session_jti: str,
        user_id: int,
        session_id: str,
    ) -> dict[str, Any] | None:
        """Busca una sesión por los JTIs y el usuario."""

        sessions = payload.get("sessions", [])
        for session in sessions:
            tokens = session.get("tokens", {})
            if (
                tokens.get("access_token_jti") == access_jti
                and tokens.get("session_token_jti") == session_jti
                and session.get("user_id") == user_id
                and session.get("session_id") == session_id
            ):
                return session
        return None

    def _upsert_session_record(
        self,
        payload: dict[str, Any],
        session_id: str,
        user_id: int,
        organization_id: int,
        identity_type_id: int,
        access_jti: str,
        session_jti: str,
        expires_at: str,
        ip_address: str,
        user_agent: str,
    ) -> None:
        """Crea o actualiza la sesión en memoria."""

        sessions = payload.get("sessions", [])
        now_iso = _to_iso_utc(_utc_now())
        for session in sessions:
            if session.get("session_id") == session_id:
                session["tokens"] = {
                    "access_token_jti": access_jti,
                    "session_token_jti": session_jti,
                }
                session["status"] = "active"
                session["last_activity"] = now_iso
                session["expires_at"] = expires_at
                session["ip_address"] = ip_address
                session["user_agent"] = user_agent
                return

        sessions.append(
            {
                "session_id": session_id,
                "user_id": user_id,
                "organization_id": organization_id,
                "identity_type_id": identity_type_id,
                "tokens": {
                    "access_token_jti": access_jti,
                    "session_token_jti": session_jti,
                },
                "status": "active",
                "created_at": now_iso,
                "last_activity": now_iso,
                "expires_at": expires_at,
                "ip_address": ip_address,
                "user_agent": user_agent,
            }
        )

    def _append_auth_log(
        self,
        payload: dict[str, Any],
        user_name: str,
        event: str,
        status: str,
        error_code: str | None = None,
        details: str | None = None,
        session_id: str | None = None,
        ip_address: str = "",
        user_agent: str = "",
    ) -> None:
        """Registra un evento de autenticación."""

        auth_logs = payload.get("auth_logs", [])
        record: dict[str, Any] = {
            "timestamp": _to_iso_utc(_utc_now()),
            "user_name": user_name,
            "event": event,
            "status": status,
            "ip_address": ip_address,
        }
        if error_code:
            record["error_code"] = error_code
        if details:
            record["details"] = details
        if session_id:
            record["session_id"] = session_id
        if user_agent:
            record["user_agent"] = user_agent
        auth_logs.append(record)
        max_records = 500
        if len(auth_logs) > max_records:
            auth_logs = auth_logs[-max_records:]
        payload["auth_logs"] = auth_logs

    def _record_auth_failure(
        self,
        sessions_data: dict[str, Any],
        sessions_path: Path,
        *,
        user_name: str,
        event: str,
        error_code: str,
        details: str,
        ip_address: str,
        user_agent: str,
    ) -> None:
        """Registra un fallo de autenticación y persiste la sesión."""

        self._append_auth_log(
            sessions_data,
            user_name=user_name,
            event=event,
            status="failed",
            error_code=error_code,
            details=details,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self._store_sessions_data(sessions_path, sessions_data)

    def _raise_auth_failure(
        self,
        sessions_data: dict[str, Any],
        sessions_path: Path,
        *,
        user_name: str,
        event: str,
        error_code: str,
        details: str,
        message: str,
        ip_address: str,
        user_agent: str,
    ) -> None:
        """Registra un fallo de autenticación y lanza BusinessRuleError."""

        self._record_auth_failure(
            sessions_data,
            sessions_path,
            user_name=user_name,
            event=event,
            error_code=error_code,
            details=details,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        raise BusinessRuleError(message)

    def _maybe_block_user_after_failed_attempts(
        self,
        sessions_data: dict[str, Any],
        users_path: Path,
        users: list[UserDto],
        user_record: UserDto,
        user_name: str,
        *,
        events: tuple[str, ...],
        ip_address: str,
        user_agent: str,
    ) -> None:
        """Bloquea al usuario si supera el umbral de intentos fallidos."""

        if self._count_recent_failed_attempts(sessions_data, user_name, events=events) < 3:
            return

        user_record.blocked = True
        self._append_auth_log(
            sessions_data,
            user_name=user_name,
            event="login_blocked",
            status="blocked",
            error_code="TOO_MANY_ATTEMPTS",
            details=MSG_USER_BLOCKED_TOO_MANY_ATTEMPTS,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self._store_users(users_path, users)

    def _auth_log_is_within_window(
        self, record: dict[str, Any], cutoff: datetime
    ) -> bool:
        """Indica si el registro de auth_log sigue dentro de la ventana temporal."""

        timestamp = record.get("timestamp")
        if not timestamp:
            return True
        try:
            return _parse_iso_utc(timestamp) >= cutoff
        except ValueError:
            return False

    def _count_recent_failed_attempts(
        self,
        payload: dict[str, Any],
        user_name: str,
        max_attempts: int = 3,
        window_minutes: int = 10,
        events: tuple[str, ...] = ("login_attempt",),
    ) -> int:
        """Cuenta intentos fallidos consecutivos para el usuario."""

        cutoff = _utc_now() - timedelta(minutes=window_minutes)
        failures = 0
        for record in reversed(payload.get("auth_logs", [])):
            if record.get("user_name") != user_name:
                continue
            if not self._auth_log_is_within_window(record, cutoff):
                break
            if record.get("event") == "login_success":
                break
            if record.get("event") in events and record.get("status") == "failed":
                failures += 1
                if failures >= max_attempts:
                    break
        return failures

    def _get_security_key_path(self) -> Path:
        """Resuelve la ruta de la clave Fernet."""

        root_path = Path(__file__).resolve().parents[3]
        return Path(
            os.environ.get(
                "FERNET_KEY_PATH",
                root_path / "src/2_shared_application/security/basesecuritypass.json",
            )
        )

    def _decrypt_password(self, encrypted_password: str) -> str:
        """Descifra la contraseña almacenada."""

        cipher_module = _load_cipher_module(
            self._get_security_key_path().parent / "custom_cipher_lib.py"
        )
        fernet_instance = cipher_module.load_fernet_key_from_file(
            self._get_security_key_path()
        )
        decrypted_bytes, _ = cipher_module.decrypt_value(
            fernet_instance, encrypted_password.encode("utf-8")
        )
        if not decrypted_bytes:
            raise BusinessRuleError("No se pudo descifrar la contraseña")
        return decrypted_bytes.decode("utf-8")

    # Cuentas de servicio sin teléfono: no se les envía SMS.
    # `soporte` es el clon de adminone para pruebas automáticas (identity_type_id=1).
    OTP_EXEMPT_USERS: frozenset[str] = frozenset({"brais", "soporte"})
    SOPORTE_SERVICE_USERNAME = "soporte"
    SOPORTE_SERVICE_EMAIL = "soporte@laim.app"
    SOPORTE_PASSWORD_ENV = "GETMYLLM_SOPORTE_PASSWORD"

    def _is_otp_exempt(self, user_name: str) -> bool:
        """Comprueba si el usuario está exento de OTP (sin SMS)."""
        return str(user_name or "").strip().lower() in self.OTP_EXEMPT_USERS

    def _encrypt_password(self, plain_password: str) -> str:
        """Cifra una contraseña con la misma clave Fernet que _decrypt_password."""
        cipher_module = _load_cipher_module(
            self._get_security_key_path().parent / "custom_cipher_lib.py"
        )
        fernet_instance = cipher_module.load_fernet_key_from_file(
            self._get_security_key_path()
        )
        encrypted = cipher_module.encrypt_value(fernet_instance, plain_password)
        if isinstance(encrypted, bytes):
            return encrypted.decode("utf-8")
        return str(encrypted)

    def ensure_soporte_service_account(self) -> bool:
        """Crea o alinea la cuenta `soporte` como clon de adminone, sin móvil.

        La contraseña sale de GETMYLLM_SOPORTE_PASSWORD (vault/entorno), nunca
        del código. Devuelve True si acaba de crear la fila.
        """
        password = os.environ.get(self.SOPORTE_PASSWORD_ENV, "").strip()
        users_path = self._get_users_file_path()
        users = self._load_users(users_path)
        existing = next(
            (
                u
                for u in users
                if str(u.user_name).strip().lower() == self.SOPORTE_SERVICE_USERNAME
            ),
            None,
        )
        admin = next(
            (u for u in users if str(u.user_name).strip().lower() == "adminone"),
            None,
        )
        encrypted = self._encrypt_password(password) if password else ""
        if existing is not None:
            existing.user_email = self.SOPORTE_SERVICE_EMAIL
            existing.user_mobile = ""
            existing.identity_type_id = 1
            existing.active = True
            existing.blocked = False
            if encrypted:
                existing.user_password = encrypted
            if admin is not None:
                existing.organization_id = admin.organization_id
            self._store_users(users_path, users)
            return False
        if not encrypted or admin is None:
            return False
        next_id = max((u.user_id for u in users), default=0) + 1
        contact = dict(admin.contact_info or {})
        contact["first_name"] = "Soporte"
        contact["sur_name"] = "LAIM"
        users.append(
            UserDto(
                user_id=next_id,
                organization_id=admin.organization_id,
                identity_type_id=1,
                user_name=self.SOPORTE_SERVICE_USERNAME,
                user_password=encrypted,
                user_email=self.SOPORTE_SERVICE_EMAIL,
                user_mobile="",
                user_otp="",
                active=True,
                blocked=False,
                contact_info=contact,
                billing_info=dict(admin.billing_info or {}),
            )
        )
        self._store_users(users_path, users)
        if admin.organization_id > 0:
            self._create_manage_role_entry(next_id, admin.organization_id, 1)
        self._logger.info(
            "Cuenta de servicio soporte creada user_id=%s org_id=%s",
            next_id,
            admin.organization_id,
        )
        return True

    def _rotate_otp(self, user: UserDto) -> str:
        """Genera y actualiza el OTP del usuario."""

        new_otp = f"{secrets.randbelow(10000):04d}"
        user.user_otp = new_otp
        return new_otp

    def _load_common_security(self) -> Any:
        """Carga el módulo common_security desde el paquete compartido."""

        common_security_path = (
            self._get_security_key_path().parent / "common_security.py"
        )
        return _load_common_security_module(common_security_path)

    def _find_user_for_login(
        self, user_name: str, users: list[UserDto] | None = None
    ) -> UserDto | None:
        """Resuelve usuario por `nombre` o `nombre@acronimo`."""
        if users is None:
            users = self._load_users(self._get_users_file_path())
        try:
            login_identifier = parse_login_identifier(user_name)
        except AccountIdentityError:
            return None
        org_acronyms = {
            org.organization_id: (org.organization_acronym or "").lower()
            for org in self._load_organizations(self._get_organizations_file_path())
        }
        matched = match_user_record_for_login(
            [entry.model_dump() for entry in users],
            login_identifier,
            org_acronyms,
        )
        if matched is None:
            return None
        matched_id = int(matched.get("user_id") or 0)
        return next(
            (entry for entry in users if entry.user_id == matched_id), None
        )

    def request_login_otp(
        self,
        user_name: str,
        password: str,
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        """Valida credenciales y envía el OTP por SMS."""

        try:
            self.ensure_soporte_service_account()
        except Exception as exc:  # noqa: BLE001 — el alta no debe tumbar el login
            self._logger.warning("ensure_soporte_service_account: %s", exc)

        users_path = self._get_users_file_path()
        users = self._load_users(users_path)
        sessions_path = self._get_sessions_file_path()
        sessions_data = self._load_sessions_data(sessions_path)
        user_record = self._find_user_for_login(user_name, users=users)
        if user_record is None:
            self._raise_auth_failure(
                sessions_data,
                sessions_path,
                user_name=user_name,
                event="otp_request",
                error_code="USER_NOT_FOUND",
                details="Usuario no existe",
                message=MSG_INVALID_CREDENTIALS,
                ip_address=ip_address,
                user_agent=user_agent,
            )
        if not user_record.active or user_record.blocked:
            self._raise_auth_failure(
                sessions_data,
                sessions_path,
                user_name=user_name,
                event="otp_request",
                error_code="USER_BLOCKED",
                details=MSG_USER_BLOCKED_OR_INACTIVE,
                message="El usuario no está habilitado",
                ip_address=ip_address,
                user_agent=user_agent,
            )

        decrypted_password = self._decrypt_password(
            str(user_record.user_password)
        )
        if decrypted_password != password:
            self._record_auth_failure(
                sessions_data,
                sessions_path,
                user_name=user_name,
                event="otp_request",
                error_code="INVALID_PASSWORD",
                details="Contraseña inválida",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self._maybe_block_user_after_failed_attempts(
                sessions_data,
                users_path,
                users,
                user_record,
                user_name,
                events=("login_attempt", "otp_request"),
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self._store_sessions_data(sessions_path, sessions_data)
            raise BusinessRuleError(MSG_INVALID_CREDENTIALS)

        # Usuario exento de OTP: devolver sin datos de teléfono/OTP
        if self._is_otp_exempt(user_record.user_name):
            self._append_auth_log(
                sessions_data,
                user_name=user_name,
                event="otp_request",
                status="success",
                error_code=None,
                details="Usuario exento de OTP",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self._store_sessions_data(sessions_path, sessions_data)
            return {"success": True, "otp_exempt": True}

        user_otp = self._rotate_otp(user_record)
        self._store_users(users_path, users)
        if len(user_otp) != 4 or not user_otp.isdigit():
            self._raise_auth_failure(
                sessions_data,
                sessions_path,
                user_name=user_name,
                event="otp_request",
                error_code="INVALID_OTP",
                details=MSG_INVALID_OTP,
                message=MSG_INVALID_OTP,
                ip_address=ip_address,
                user_agent=user_agent,
            )

        if not user_record.user_mobile:
            self._raise_auth_failure(
                sessions_data,
                sessions_path,
                user_name=user_name,
                event="otp_request",
                error_code="MOBILE_NOT_FOUND",
                details="Número móvil no disponible",
                message="No hay teléfono asociado al usuario",
                ip_address=ip_address,
                user_agent=user_agent,
            )

        # Devolver datos al frontend para que envíe el SMS directamente
        # El frontend es responsable de enviar el SMS a la API externa (Infobip)
        phone_number = str(user_record.user_mobile).strip()

        self._append_auth_log(
            sessions_data,
            user_name=user_name,
            event="otp_request",
            status="success",
            error_code=None,
            details="Datos OTP entregados al frontend para envío de SMS",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self._store_sessions_data(sessions_path, sessions_data)

        return {
            "success": True,
            "otp": user_otp,
            "phone_number": phone_number,
        }

    def authenticate_user(
        self,
        user_name: str,
        password: str,
        otp: str,
        ip_address: str = "",
        user_agent: str = "",
    ) -> TokenPair:
        """Valida credenciales, OTP y genera nuevos tokens."""

        users_path = self._get_users_file_path()
        users = self._load_users(users_path)
        sessions_path = self._get_sessions_file_path()
        sessions_data = self._load_sessions_data(sessions_path)
        user_record = self._find_user_for_login(user_name, users=users)
        if user_record is None:
            self._append_auth_log(
                sessions_data,
                user_name=user_name,
                event="login_attempt",
                status="failed",
                error_code="USER_NOT_FOUND",
                details="Usuario no existe",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self._store_sessions_data(sessions_path, sessions_data)
            raise BusinessRuleError(MSG_INVALID_CREDENTIALS)
        if not user_record.active or user_record.blocked:
            self._append_auth_log(
                sessions_data,
                user_name=user_name,
                event="login_attempt",
                status="failed",
                error_code="USER_BLOCKED",
                details=MSG_USER_BLOCKED_OR_INACTIVE,
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self._store_sessions_data(sessions_path, sessions_data)
            raise BusinessRuleError("El usuario no está habilitado")

        decrypted_password = self._decrypt_password(
            str(user_record.user_password)
        )
        if decrypted_password != password:
            self._append_auth_log(
                sessions_data,
                user_name=user_name,
                event="login_attempt",
                status="failed",
                error_code="INVALID_PASSWORD",
                details="Contraseña inválida",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            if self._count_recent_failed_attempts(sessions_data, user_name) >= 3:
                user_record.blocked = True
                self._append_auth_log(
                    sessions_data,
                    user_name=user_name,
                    event="login_blocked",
                    status="blocked",
                    error_code="TOO_MANY_ATTEMPTS",
                    details=MSG_USER_BLOCKED_TOO_MANY_ATTEMPTS,
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                self._store_users(users_path, users)
            self._store_sessions_data(sessions_path, sessions_data)
            raise BusinessRuleError(MSG_INVALID_CREDENTIALS)

        if not self._is_otp_exempt(user_record.user_name):
            if not _otp_codes_match(user_record.user_otp, otp):
                self._append_auth_log(
                    sessions_data,
                    user_name=user_name,
                    event="login_attempt",
                    status="failed",
                    error_code="INVALID_OTP",
                    details=MSG_INVALID_OTP,
                    ip_address=ip_address,
                    user_agent=user_agent,
                )
                if self._count_recent_failed_attempts(sessions_data, user_name) >= 3:
                    user_record.blocked = True
                    self._append_auth_log(
                        sessions_data,
                        user_name=user_name,
                        event="login_blocked",
                        status="blocked",
                        error_code="TOO_MANY_ATTEMPTS",
                        details=MSG_USER_BLOCKED_TOO_MANY_ATTEMPTS,
                        ip_address=ip_address,
                        user_agent=user_agent,
                    )
                    self._store_users(users_path, users)
                self._store_sessions_data(sessions_path, sessions_data)
                raise BusinessRuleError(MSG_INVALID_OTP)

        self._logger.info(
            "Login exitoso user_id=%s org_id=%s",
            user_record.user_id,
            user_record.organization_id,
        )

        self._rotate_otp(user_record)
        self._store_users(users_path, users)

        tokens = self.issue_tokens(
            int(user_record.user_id),
            int(user_record.organization_id),
            int(user_record.identity_type_id),
            ip_address=ip_address,
            user_agent=user_agent,
        )
        sessions_data = self._load_sessions_data(sessions_path)
        self._append_auth_log(
            sessions_data,
            user_name=user_name,
            event="login_success",
            status="success",
            session_id=tokens.session_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self._store_sessions_data(sessions_path, sessions_data)
        return tokens

    def refresh_tokens(
        self, session_token: str, ip_address: str = "", user_agent: str = ""
    ) -> TokenPair:
        """Renueva los tokens de la sesión vigente.

        REFACTORIZADO: Ahora usa SessionService.refresh_access_token() (DDD).
        Mantiene la misma interfaz pública para compatibilidad.
        """

        self._logger.info(
            "[DDD] Renovando tokens con session_token (ip=%s user_agent=%s)",
            ip_address or "unknown",
            user_agent or "unknown",
        )

        try:
            # Delegar a SessionService
            ddd_token_pair = self._session_service.refresh_access_token(session_token)

            self._logger.info(
                "[DDD] Tokens renovados: session_id=%s",
                ddd_token_pair.session_id,
            )

            # Convertir DDD TokenPair a TokenPair legacy
            return TokenPair(
                user_id=ddd_token_pair.user_id,
                organization_id=ddd_token_pair.organization_id,
                identity_type_id=ddd_token_pair.identity_type_id,
                access_token=ddd_token_pair.access_token,
                session_token=ddd_token_pair.session_token,
                access_expires_at=ddd_token_pair.access_expires_at,
                session_expires_at=ddd_token_pair.session_expires_at,
                session_id=ddd_token_pair.session_id,
            )

        except DddSessionExpiredError as exc:
            self._logger.warning("[DDD] Sesión expirada: %s", exc)
            raise TokenExpiredError(str(exc)) from exc

        except DddInvalidTokenError as exc:
            self._logger.warning("[DDD] Token inválido: %s", exc)
            raise TokenValidationError(str(exc)) from exc

        except DddTokenExpiredError as exc:
            self._logger.warning("[DDD] Token expirado: %s", exc)
            raise TokenExpiredError(str(exc)) from exc

        except DddTokenValidationError as exc:
            self._logger.warning("[DDD] Error de validación de token: %s", exc)
            raise TokenValidationError(str(exc)) from exc

        except Exception as exc:
            self._logger.error("[DDD] Error inesperado al renovar tokens: %s", exc, exc_info=True)
            raise BusinessRuleError(f"No se pudo renovar tokens: {exc}") from exc

    def logout_session(
        self,
        session: SessionContext,
        ip_address: str = "",
        user_agent: str = "",
    ) -> bool:
        """Cierra la sesión activa del usuario."""

        session_id = session.access_payload.get("session_id")
        if not session_id:
            raise BusinessRuleError("No se pudo resolver la sesión")
        sessions_path = self._get_sessions_file_path()
        sessions_data = self._load_sessions_data(sessions_path)
        users = self._load_users(self._get_users_file_path())
        user_name = next(
            (user.user_name for user in users if user.user_id == session.user_id),
            str(session.user_id),
        )
        session_record = None
        for record in sessions_data.get("sessions", []):
            if record.get("session_id") == session_id:
                session_record = record
                break
        if session_record is None:
            raise BusinessRuleError("La sesión no está registrada")
        session_record["status"] = "inactive"
        session_record["last_activity"] = _to_iso_utc(_utc_now())
        self._append_auth_log(
            sessions_data,
            user_name=user_name,
            event="logout",
            status="success",
            session_id=session_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self._store_sessions_data(sessions_path, sessions_data)
        return True

    def get_permissions(self, session: SessionContext) -> dict[str, Any]:
        """Obtiene los permisos asociados a la sesión."""

        users_path = self._get_users_file_path()
        users = self._load_users(users_path)
        user_record = next(
            (
                entry
                for entry in users
                if entry.user_id == session.user_id
                and entry.organization_id == session.organization_id
            ),
            None,
        )
        if user_record is None:
            raise BusinessRuleError("El usuario no existe en el sistema")

        self._logger.info(
            "Consulta de permisos user_id=%s org_id=%s",
            session.user_id,
            session.organization_id,
        )

        permissions = self._get_permissions_for_role(session.identity_type_id)
        low_level_permissions = self._get_low_level_permissions_for_role(
            session.identity_type_id
        )
        return {
            "user_id": session.user_id,
            "organization_id": session.organization_id,
            "identity_type_id": session.identity_type_id,
            "permissions": permissions,
            "low_level_permissions": low_level_permissions,
        }

    def has_low_level_permission(
        self, session: SessionContext, permission_key: str
    ) -> bool:
        """Valida un permiso de bajo nivel usando el contexto de sesión."""

        if not permission_key:
            return False
        permissions = self._get_low_level_permissions_for_role(
            session.identity_type_id
        )
        value = permissions.get(permission_key)
        allowed = bool(value)
        self._logger.info(
            "Permiso bajo nivel user_id=%s org_id=%s role_id=%s key=%s allowed=%s",
            session.user_id,
            session.organization_id,
            session.identity_type_id,
            permission_key,
            allowed,
        )
        return allowed

    def can_rename_folder(self, session: SessionContext) -> bool:
        """Valida si puede renombrar carpetas según permisos de bajo nivel."""

        return self.has_low_level_permission(session, "folder_rename")

    def _get_security_log_path(self) -> Path:
        """Resuelve la ruta del log de seguridad del middleware."""

        root_path = Path(__file__).resolve().parents[3]
        return Path(
            os.environ.get(
                "SECURITY_LOG_PATH",
                root_path / "src/apps/7_service_frontend/logs/middleware_secure.log",
            )
        )

    def _get_activity_log_path(self) -> Path:
        """Resuelve la ruta del log de actividad del middleware."""

        root_path = Path(__file__).resolve().parents[3]
        return Path(
            os.environ.get(
                "ACTIVITY_LOG_PATH",
                root_path / "src/apps/7_service_frontend/logs/middleware_activiy.log",
            )
        )

    def log_security_action(
        self, action: str, entity_id: int | None, ip: str, user_agent: str
    ) -> bool:
        """Registra una acción de seguridad en el log del middleware."""

        log_path = self._get_security_log_path()
        now = datetime.now().strftime("%Y-%m-%d-%H:%M")
        entity_id_str = str(entity_id) if entity_id is not None else ""
        log_line = f"{now},{ip},{user_agent},{action},{entity_id_str}\n"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as file_handle:
                file_handle.write(log_line)
            return True
        except OSError as exc:
            self._logger.error(
                "Error al escribir log de seguridad en %s: %s", log_path, exc
            )
            return False

    def log_activity_action(
        self, action: str, entity_id: int | None, ip: str, user_agent: str
    ) -> bool:
        """Registra una acción operativa en el log de actividad."""

        log_path = self._get_activity_log_path()
        now = datetime.now().strftime("%Y-%m-%d-%H:%M")
        entity_id_str = str(entity_id) if entity_id is not None else ""
        log_line = f"{now},{ip},{user_agent},{action},{entity_id_str}\n"
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as file_handle:
                file_handle.write(log_line)
            return True
        except OSError as exc:
            self._logger.error(
                "Error al escribir log de actividad en %s: %s", log_path, exc
            )
            return False

    def _normalize_text(self, text: str) -> str:
        """Normaliza texto eliminando acentos y convirtiendo a minúsculas."""

        normalized = unicodedata.normalize("NFD", text.strip().lower())
        return "".join(
            char for char in normalized if unicodedata.category(char) != "Mn"
        )

    def _get_organizations_file_path(self) -> Path:
        """Resuelve la ruta del archivo de organizaciones."""

        root_path = Path(__file__).resolve().parents[3]
        return Path(
            os.environ.get(
                "ORGANIZATIONS_DATA_PATH",
                root_path / "src/2_shared_application/moks/organizations.json",
            )
        )

    def _load_organizations(self, data_path: Path) -> list[OrganizationDto]:
        """Carga las organizaciones desde archivo JSON."""

        if self._should_use_broker_reads():
            try:
                records = self._broker_client.fetch_organizations()
            except BrokerBackendCommunicationError as exc:
                raise BusinessRuleError(
                    "No se pudo cargar organizaciones desde el broker"
                ) from exc
            self._sync_json_list(data_path, records)
            return [OrganizationDto.model_validate(record) for record in records]
        try:
            with data_path.open("r", encoding="utf-8") as file_handle:
                records = json.load(file_handle)
        except FileNotFoundError:
            return []
        except json.JSONDecodeError as exc:
            raise BusinessRuleError("El archivo de organizaciones no es válido") from exc
        return [OrganizationDto.model_validate(record) for record in records]

    def _store_organizations(
        self, data_path: Path, organizations: list[OrganizationDto]
    ) -> None:
        """Guarda las organizaciones en el archivo JSON."""

        payload = [org.model_dump() for org in organizations]
        if self._should_use_broker_reads() or self._should_replicate():
            try:
                self._broker_client.store_organizations(payload)
            except BrokerBackendCommunicationError as exc:
                raise BusinessRuleError(
                    "No se pudo guardar organizaciones en el broker"
                ) from exc
        self._sync_json_list(data_path, payload)

    def check_organization_name_exists(self, organization_name: str) -> bool:
        """Verifica si existe una organización con el nombre dado."""

        organizations = self._load_organizations(self._get_organizations_file_path())
        if not organizations:
            return False
        normalized_input = self._normalize_text(organization_name)
        for org in organizations:
            org_name = str(org.organization_name)
            if self._normalize_text(org_name) == normalized_input:
                return True
        return False

    def create_organization(self, organization_data: dict[str, Any]) -> int:
        """Crea una organización y retorna el identificador asignado."""

        organization_name = organization_data.get("organization_name", "").strip()
        if self.check_organization_name_exists(organization_name):
            raise BusinessRuleError(
                "Esa organización ya existe en nuestro sistema, por favor contacte con su administrador."
            )

        organizations_path = self._get_organizations_file_path()
        organizations = self._load_organizations(organizations_path)
        existing_ids = [org.organization_id for org in organizations]
        next_id = max(existing_ids, default=0) + 1
        existing_acronyms = {
            (org.organization_acronym or "").lower()
            for org in organizations
            if org.organization_acronym
        }
        generated_acronym = generate_organization_acronym(
            organization_data.get("organization_name", ""),
            existing_acronyms,
        )
        org_record = OrganizationDto(
            organization_id=next_id,
            organization_name=organization_data.get("organization_name", "").strip(),
            organization_email=organization_data.get("organization_email", "").strip(),
            organization_tlf=organization_data.get("organization_tlf", "").strip(),
            organization_address=organization_data.get("organization_address", "").strip(),
            organization_country=organization_data.get("organization_country", "").strip(),
            organization_state=organization_data.get("organization_state", "").strip(),
            organization_acronym=generated_acronym,
        )
        organizations.append(org_record)
        self._store_organizations(organizations_path, organizations)

        # En modo db_only, replicar al broker para persistir en MariaDB
        if self._should_use_broker_reads():
            try:
                all_orgs = [org.model_dump() for org in organizations]
                self._broker_client.store_organizations(all_orgs)
                self._logger.info(
                    "Organización sincronizada con broker/MariaDB org_id=%s",
                    next_id,
                )
            except Exception as exc:
                self._logger.error(
                    "Error sincronizando organización con broker: %s", str(exc)
                )

        self._logger.info(
            "Organización creada org_id=%s nombre=%s acronimo=%s",
            next_id,
            org_record.organization_name,
            org_record.organization_acronym,
        )
        return next_id

    def get_organization_acronym(self, organization_id: int) -> str:
        """Devuelve el acrónimo de login de una organización."""
        organizations = self._load_organizations(self._get_organizations_file_path())
        for org in organizations:
            if org.organization_id == organization_id:
                return org.organization_acronym or ""
        return ""

    def _find_user_by_id(self, user_id: int) -> UserDto | None:
        """Busca un usuario por identificador."""
        users = self._load_users(self._get_users_file_path())
        return next((user for user in users if user.user_id == user_id), None)

    def _find_organization_by_id(self, organization_id: int) -> OrganizationDto | None:
        """Busca una organización por identificador."""
        if organization_id <= 0:
            return None
        organizations = self._load_organizations(self._get_organizations_file_path())
        return next(
            (org for org in organizations if org.organization_id == organization_id),
            None,
        )

    def get_my_profile(self, session: SessionContext) -> dict[str, Any]:
        """Devuelve la ficha del usuario autenticado y su organización."""
        user = self._find_user_by_id(session.user_id)
        if user is None:
            raise BusinessRuleError("Usuario no encontrado")
        organization = self._find_organization_by_id(int(user.organization_id or 0))
        can_edit_organization = session.identity_type_id == 2 and int(
            user.organization_id or 0
        ) > 0
        return {
            "user_id": user.user_id,
            "user_name": user.user_name,
            "user_email": user.user_email,
            "user_mobile": user.user_mobile,
            "organization_id": int(user.organization_id or 0),
            "identity_type_id": user.identity_type_id,
            "contact_info": user.contact_info or {},
            "billing_info": user.billing_info or {},
            "can_edit_organization": can_edit_organization,
            "organization": None
            if organization is None
            else {
                "organization_id": organization.organization_id,
                "organization_name": organization.organization_name,
                "organization_email": organization.organization_email,
                "organization_tlf": organization.organization_tlf,
                "organization_address": organization.organization_address,
                "organization_country": organization.organization_country,
                "organization_state": organization.organization_state,
                "organization_acronym": organization.organization_acronym or "",
            },
        }

    def update_my_profile(
        self, session: SessionContext, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Actualiza email, móvil y contacto del usuario autenticado."""
        users_path = self._get_users_file_path()
        users = self._load_users(users_path)
        user = next((entry for entry in users if entry.user_id == session.user_id), None)
        if user is None:
            raise BusinessRuleError("Usuario no encontrado")
        email = str(payload.get("user_email", user.user_email)).strip().lower()
        if email and any(
            entry.user_email.lower() == email and entry.user_id != user.user_id
            for entry in users
        ):
            raise BusinessRuleError(MSG_EMAIL_ALREADY_REGISTERED)
        user.user_email = email
        user.user_mobile = str(payload.get("user_mobile", user.user_mobile)).strip()
        if isinstance(payload.get("contact_info"), dict):
            user.contact_info = payload["contact_info"]
        if isinstance(payload.get("billing_info"), dict):
            user.billing_info = payload["billing_info"]
        self._store_users(users_path, users)
        return self.get_my_profile(session)

    def update_my_organization(
        self, session: SessionContext, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Actualiza datos de organización. Solo identity_type_id=2. Sin acrónimo."""
        if session.identity_type_id != 2:
            raise BusinessRuleError(
                "Solo el administrador de la organización puede modificar estos datos"
            )
        org_id = int(session.organization_id or 0)
        if org_id <= 0:
            raise BusinessRuleError("Esta cuenta no pertenece a una organización")
        organizations_path = self._get_organizations_file_path()
        organizations = self._load_organizations(organizations_path)
        organization = next(
            (org for org in organizations if org.organization_id == org_id),
            None,
        )
        if organization is None:
            raise BusinessRuleError("Organización no encontrada")
        new_name = str(
            payload.get("organization_name", organization.organization_name)
        ).strip()
        if new_name and self._normalize_text(new_name) != self._normalize_text(
            organization.organization_name
        ):
            if self.check_organization_name_exists(new_name):
                raise BusinessRuleError(
                    "Esa organización ya existe en nuestro sistema, por favor contacte con su administrador."
                )
            organization.organization_name = new_name
        organization.organization_email = str(
            payload.get("organization_email", organization.organization_email)
        ).strip()
        organization.organization_tlf = str(
            payload.get("organization_tlf", organization.organization_tlf)
        ).strip()
        organization.organization_address = str(
            payload.get("organization_address", organization.organization_address)
        ).strip()
        organization.organization_country = str(
            payload.get("organization_country", organization.organization_country)
        ).strip()
        organization.organization_state = str(
            payload.get("organization_state", organization.organization_state)
        ).strip()
        self._store_organizations(organizations_path, organizations)
        return self.get_my_profile(session)

    def _get_manage_roles_path(self) -> Path:
        """Resuelve la ruta del archivo de roles por organización."""

        root_path = Path(__file__).resolve().parents[3]
        return Path(
            os.environ.get(
                "MANAGE_ROLES_BY_ORG_PATH",
                root_path / "src/2_shared_application/moks/manage_roles_by_org.json",
            )
        )

    def _get_roles_path(self) -> Path:
        """Resuelve la ruta del archivo de roles."""

        root_path = Path(__file__).resolve().parents[3]
        return Path(
            os.environ.get(
                "ROLES_DATA_PATH",
                root_path / "src/2_shared_application/moks/roles.json",
            )
        )

    def _get_basic_permissions_path(self) -> Path:
        """Resuelve la ruta del archivo de permisos básicos."""

        root_path = Path(__file__).resolve().parents[3]
        return Path(
            os.environ.get(
                "BASIC_PERMISSIONS_PATH",
                root_path / "src/2_shared_application/moks/basic_permissions.json",
            )
        )

    def _get_low_level_permissions_path(self) -> Path:
        """Resuelve la ruta del archivo de permisos de bajo nivel."""

        root_path = Path(__file__).resolve().parents[3]
        return Path(
            os.environ.get(
                "LOW_LEVEL_PERMISSIONS_PATH",
                root_path
                / "src/2_shared_application/moks/low_level_permisions.json",
            )
        )

    def _load_roles(self, data_path: Path) -> list[RoleDto]:
        """Carga los roles desde archivo JSON."""

        if self._should_use_broker_reads():
            try:
                records = self._broker_client.fetch_roles()
            except BrokerBackendCommunicationError as exc:
                raise BusinessRuleError("No se pudo cargar roles desde el broker") from exc
            self._sync_json_list(data_path, records)
            return [RoleDto.model_validate(record) for record in records]
        try:
            with data_path.open("r", encoding="utf-8") as file_handle:
                records = json.load(file_handle)
        except FileNotFoundError:
            return []
        except json.JSONDecodeError as exc:
            raise BusinessRuleError("El archivo de roles no es válido") from exc
        return [RoleDto.model_validate(record) for record in records]

    def _load_basic_permissions(self, data_path: Path) -> list[BasicPermissionDto]:
        """Carga los permisos básicos desde archivo JSON."""

        if self._should_use_broker_reads():
            try:
                records = self._broker_client.fetch_basic_permissions()
            except BrokerBackendCommunicationError as exc:
                raise BusinessRuleError(
                    "No se pudo cargar permisos desde el broker"
                ) from exc
            self._sync_json_list(data_path, records)
            return [BasicPermissionDto.model_validate(record) for record in records]
        try:
            with data_path.open("r", encoding="utf-8") as file_handle:
                records = json.load(file_handle)
        except FileNotFoundError:
            return []
        except json.JSONDecodeError as exc:
            raise BusinessRuleError(
                "El archivo de permisos básicos no es válido"
            ) from exc
        return [BasicPermissionDto.model_validate(record) for record in records]

    def _load_low_level_permissions(
        self, data_path: Path
    ) -> list[LowLevelPermissionDto]:
        """Carga permisos de bajo nivel desde archivo JSON."""

        if self._should_use_broker_reads():
            try:
                records = self._broker_client.fetch_low_level_permissions()
            except BrokerBackendCommunicationError as exc:
                raise BusinessRuleError(
                    "No se pudo cargar permisos de bajo nivel desde el broker"
                ) from exc
            self._sync_json_list(data_path, records)
            return [LowLevelPermissionDto.model_validate(record) for record in records]
        try:
            with data_path.open("r", encoding="utf-8") as file_handle:
                records = json.load(file_handle)
        except FileNotFoundError:
            return []
        except json.JSONDecodeError as exc:
            raise BusinessRuleError(
                "El archivo de permisos de bajo nivel no es válido"
            ) from exc
        return [LowLevelPermissionDto.model_validate(record) for record in records]

    def _get_permissions_for_role(self, identity_type_id: int) -> list[dict[str, Any]]:
        """
        Obtiene permisos básicos para un rol.
        
        Fuente de datos según storage_mode:
        - db_only: Consulta directamente MariaDB vía broker backend
        - mock: Lee desde JSON local
        - mock_and_db: Lee desde JSON local (sincronizado con MariaDB)
        """
        # En modo db_only, ir directo a MariaDB vía broker
        if self._should_use_broker_reads():
            self._logger.debug(
                "Modo db_only: Consultando permisos básicos desde MariaDB (identity_type_id=%s)",
                identity_type_id
            )
            return self._get_basic_permissions_from_broker_fallback(identity_type_id)

        # Modos mock o mock_and_db: cargar desde JSON local
        roles = self._load_roles(self._get_roles_path())
        
        # Si roles.json está vacío, intentar fallback a MariaDB vía broker
        if not roles:
            self._logger.warning(
                "roles.json está vacío (identity_type_id=%s). "
                "Intentando fallback a MariaDB para permisos básicos...",
                identity_type_id
            )
            return self._get_basic_permissions_from_broker_fallback(identity_type_id)
        
        # Buscar el rol específico
        role_entry = next(
            (
                role
                for role in roles
                if role.identity_type_id == identity_type_id
            ),
            None,
        )
        
        if role_entry is None:
            self._logger.warning(
                "Rol no encontrado en roles.json (identity_type_id=%s). "
                "Intentando fallback a MariaDB para permisos básicos...",
                identity_type_id
            )
            return self._get_basic_permissions_from_broker_fallback(identity_type_id)

        permission_ids = role_entry.identity_type_group_permissions
        permissions = self._load_basic_permissions(self._get_basic_permissions_path())
        
        # Si basic_permissions.json está vacío, intentar fallback
        if not permissions:
            self._logger.warning(
                "basic_permissions.json está vacío (identity_type_id=%s). "
                "Intentando fallback a MariaDB para permisos básicos...",
                identity_type_id
            )
            return self._get_basic_permissions_from_broker_fallback(identity_type_id)
        
        result = [
            permission.model_dump(by_alias=True)
            for permission in permissions
            if permission.id in permission_ids
        ]
        
        if result:
            self._logger.debug(
                "Permisos básicos cargados desde JSON local "
                "(identity_type_id=%s, count=%s, source=JSON)",
                identity_type_id,
                len(result)
            )
        else:
            self._logger.warning(
                "Permisos básicos no encontrados en JSON "
                "(identity_type_id=%s, permission_ids=%s). "
                "Intentando fallback a MariaDB...",
                identity_type_id,
                permission_ids
            )
            return self._get_basic_permissions_from_broker_fallback(identity_type_id)
        
        return result
    
    def _get_basic_permissions_from_broker_fallback(
        self, identity_type_id: int
    ) -> list[dict[str, Any]]:
        """
        Fallback: Consulta permisos básicos desde MariaDB vía broker backend.
        
        Args:
            identity_type_id: ID del tipo de identidad (rol)
        
        Returns:
            Lista de permisos básicos o [] si no se encuentran
        """
        
        try:
            # 1. Obtener roles desde broker → MariaDB
            self._logger.info(
                "Fallback: Consultando roles desde MariaDB para permisos básicos "
                "(identity_type_id=%s)...",
                identity_type_id
            )
            broker_roles = self._broker_client.fetch_roles()
            
            if not broker_roles:
                self._logger.error(
                    "Fallback: Tabla 'roles' en MariaDB está vacía "
                    "(identity_type_id=%s)",
                    identity_type_id
                )
                return []
            
            # 2. Buscar el rol específico
            role_record = next(
                (
                    role for role in broker_roles
                    if role.get("identity_type_id") == identity_type_id
                ),
                None
            )
            
            if role_record is None:
                self._logger.error(
                    "Fallback: Rol no encontrado en MariaDB "
                    "(identity_type_id=%s)",
                    identity_type_id
                )
                return []
            
            permission_ids = role_record.get("identity_type_group_permissions", [])
            
            # 3. Obtener permisos básicos desde broker → MariaDB
            self._logger.info(
                "Fallback: Consultando basic_permissions desde MariaDB "
                "(permission_ids=%s)...",
                permission_ids
            )
            broker_permissions = self._broker_client.fetch_basic_permissions()
            
            if not broker_permissions:
                self._logger.error(
                    "Fallback: Tabla 'basic_permissions' en MariaDB está vacía "
                    "(identity_type_id=%s)",
                    identity_type_id
                )
                return []
            
            # 4. Filtrar permisos
            result = [
                perm for perm in broker_permissions
                if perm.get("id") in permission_ids
            ]
            
            self._logger.info(
                "✅ Fallback exitoso: Permisos básicos cargados desde MariaDB "
                "(identity_type_id=%s, count=%s, source=MariaDB)",
                identity_type_id,
                len(result)
            )
            return result
            
        except BrokerBackendCommunicationError as exc:
            self._logger.error(
                "Fallback: Error al comunicarse con broker backend "
                "(identity_type_id=%s): %s",
                identity_type_id,
                exc,
                exc_info=True
            )
            return []
        except Exception as exc:
            self._logger.error(
                "Fallback: Error inesperado al consultar MariaDB "
                "(identity_type_id=%s): %s",
                identity_type_id,
                exc,
                exc_info=True
            )
            return []

    def _get_low_level_permissions_for_role(
        self, identity_type_id: int
    ) -> dict[str, Any]:
        """
        Obtiene permisos de bajo nivel para un rol.
        
        Fuente de datos según storage_mode:
        - db_only: Consulta directamente MariaDB vía broker backend
        - mock: Lee desde JSON local
        - mock_and_db: Lee desde JSON local (sincronizado con MariaDB)
        """
        # En modo db_only, ir directo a MariaDB vía broker
        if self._should_use_broker_reads():
            self._logger.debug(
                "Modo db_only: Consultando permisos desde MariaDB (identity_type_id=%s)",
                identity_type_id
            )
            return self._get_low_level_permissions_from_broker_fallback(identity_type_id)

        # Modos mock o mock_and_db: cargar desde JSON local
        roles = self._load_roles(self._get_roles_path())
        
        # Si roles.json está vacío, intentar fallback a MariaDB vía broker
        if not roles:
            self._logger.warning(
                "roles.json está vacío (identity_type_id=%s). "
                "Intentando fallback a MariaDB vía broker backend...",
                identity_type_id
            )
            return self._get_low_level_permissions_from_broker_fallback(identity_type_id)
        
        # Buscar el rol específico
        role_entry = next(
            (
                role
                for role in roles
                if role.identity_type_id == identity_type_id
            ),
            None,
        )
        
        if role_entry is None:
            self._logger.warning(
                "Rol no encontrado en roles.json (identity_type_id=%s). "
                "Intentando fallback a MariaDB vía broker backend...",
                identity_type_id
            )
            return self._get_low_level_permissions_from_broker_fallback(identity_type_id)

        permission_ids = role_entry.identity_type_group_permissions
        if not permission_ids:
            self._logger.warning(
                "Rol sin permisos asignados en roles.json (identity_type_id=%s, "
                "role=%s). Intentando fallback a MariaDB vía broker backend...",
                identity_type_id,
                role_entry.identity_type_name
            )
            return self._get_low_level_permissions_from_broker_fallback(identity_type_id)

        # Cargar permisos de bajo nivel desde JSON
        permissions = self._load_low_level_permissions(
            self._get_low_level_permissions_path()
        )
        
        # Si low_level_permisions.json está vacío, intentar fallback
        if not permissions:
            self._logger.warning(
                "low_level_permisions.json está vacío (identity_type_id=%s). "
                "Intentando fallback a MariaDB vía broker backend...",
                identity_type_id
            )
            return self._get_low_level_permissions_from_broker_fallback(identity_type_id)
        
        # Buscar los permisos específicos
        for permission in permissions:
            if permission.id_permissions == permission_ids[0]:
                self._logger.debug(
                    "Permisos cargados desde JSON local (identity_type_id=%s, "
                    "id_permissions=%s, source=JSON)",
                    identity_type_id,
                    permission.id_permissions
                )
                return permission.model_dump()
        
        # No se encontraron los permisos en JSON, intentar fallback
        self._logger.warning(
            "Permisos no encontrados en low_level_permisions.json "
            "(identity_type_id=%s, permission_ids=%s). "
            "Intentando fallback a MariaDB vía broker backend...",
            identity_type_id,
            permission_ids
        )
        return self._get_low_level_permissions_from_broker_fallback(identity_type_id)
    
    def _get_low_level_permissions_from_broker_fallback(
        self, identity_type_id: int
    ) -> dict[str, Any]:
        """
        Fallback: Consulta permisos directamente desde MariaDB vía broker backend.
        
        Este método se llama cuando los archivos JSON están vacíos o incompletos.
        Consulta la tabla 'low_level_permission' en MariaDB a través del broker.
        
        Args:
            identity_type_id: ID del tipo de identidad (rol)
        
        Returns:
            Diccionario con permisos de bajo nivel o {} si no se encuentran
        """
        
        try:
            # 1. Obtener todos los roles desde broker → MariaDB
            self._logger.info(
                "Fallback: Consultando roles desde MariaDB (identity_type_id=%s)...",
                identity_type_id
            )
            broker_roles = self._broker_client.fetch_roles()
            
            if not broker_roles:
                self._logger.error(
                    "Fallback: Tabla 'roles' en MariaDB está vacía. "
                    "No se pueden obtener permisos (identity_type_id=%s)",
                    identity_type_id
                )
                return {}
            
            # 2. Buscar el rol específico
            role_record = next(
                (
                    role for role in broker_roles
                    if role.get("identity_type_id") == identity_type_id
                ),
                None
            )
            
            if role_record is None:
                self._logger.error(
                    "Fallback: Rol no encontrado en MariaDB (identity_type_id=%s). "
                    "Roles disponibles: %s",
                    identity_type_id,
                    [r.get("identity_type_id") for r in broker_roles]
                )
                return {}
            
            permission_ids = role_record.get("identity_type_group_permissions", [])
            if not permission_ids:
                self._logger.error(
                    "Fallback: Rol sin permisos asignados en MariaDB "
                    "(identity_type_id=%s, role=%s)",
                    identity_type_id,
                    role_record.get("identity_type_name")
                )
                return {}
            
            # 3. Obtener permisos de bajo nivel desde broker → MariaDB
            self._logger.info(
                "Fallback: Consultando low_level_permission desde MariaDB "
                "(id_permissions=%s)...",
                permission_ids[0]
            )
            broker_permissions = self._broker_client.fetch_low_level_permissions()
            
            if not broker_permissions:
                self._logger.error(
                    "Fallback: Tabla 'low_level_permission' en MariaDB está vacía. "
                    "No se pueden obtener permisos (identity_type_id=%s)",
                    identity_type_id
                )
                return {}
            
            # 4. Buscar los permisos específicos
            for permission in broker_permissions:
                if permission.get("id_permissions") == permission_ids[0]:
                    self._logger.info(
                        "✅ Fallback exitoso: Permisos cargados desde MariaDB "
                        "(identity_type_id=%s, id_permissions=%s, source=MariaDB, "
                        "training_create=%s, can_access_backoffice=posible)",
                        identity_type_id,
                        permission.get("id_permissions"),
                        permission.get("training_create", False)
                    )
                    return permission
            
            # No se encontraron los permisos
            self._logger.error(
                "Fallback: Permisos no encontrados en MariaDB "
                "(identity_type_id=%s, permission_ids=%s). "
                "Permisos disponibles: %s",
                identity_type_id,
                permission_ids,
                [p.get("id_permissions") for p in broker_permissions]
            )
            return {}
            
        except BrokerBackendCommunicationError as exc:
            self._logger.error(
                "Fallback: Error al comunicarse con broker backend "
                "(identity_type_id=%s): %s. "
                "No se pueden obtener permisos desde MariaDB.",
                identity_type_id,
                exc,
                exc_info=True
            )
            return {}
        except Exception as exc:
            self._logger.error(
                "Fallback: Error inesperado al consultar MariaDB "
                "(identity_type_id=%s): %s",
                identity_type_id,
                exc,
                exc_info=True
            )
            return {}

    def _load_manage_roles(self, data_path: Path) -> list[ManageRoleByOrgDto]:
        """Carga la asignación de roles por organización."""

        if self._should_use_broker_reads():
            try:
                records = self._broker_client.fetch_manage_roles()
            except BrokerBackendCommunicationError as exc:
                raise BusinessRuleError(
                    "No se pudo cargar roles por organización desde el broker"
                ) from exc
            return [ManageRoleByOrgDto.model_validate(record) for record in records]
        try:
            with data_path.open("r", encoding="utf-8") as file_handle:
                records = json.load(file_handle)
        except FileNotFoundError:
            return []
        except json.JSONDecodeError as exc:
            raise BusinessRuleError(
                "El archivo de roles por organización no es válido"
            ) from exc
        return [ManageRoleByOrgDto.model_validate(record) for record in records]

    def _store_manage_roles(
        self, data_path: Path, entries: list[ManageRoleByOrgDto]
    ) -> None:
        """Guarda la asignación de roles por organización."""

        payload = [entry.model_dump() for entry in entries]
        if self._should_use_broker_reads() or self._should_replicate():
            try:
                self._broker_client.store_manage_roles(payload)
            except BrokerBackendCommunicationError as exc:
                raise BusinessRuleError(
                    "No se pudo guardar roles por organización en el broker"
                ) from exc
        if self._should_use_broker_reads():
            return
        with data_path.open("w", encoding="utf-8") as file_handle:
            json.dump(payload, file_handle, ensure_ascii=False, indent=2)

    def _get_manage_roles_identity_type_id(
        self, organization_id: int, requested_identity_type_id: int | None
    ) -> int:
        """Determina el rol a asignar para un usuario.
        
        Reglas de asignación de roles:
        1. Si se solicita identity_type_id = 5 (auditor/usuario base), SIEMPRE se respeta.
           Este es el rol por defecto para usuarios creados desde el panel de organización.
        2. Si es el primer usuario de la organización y no se especifica rol, se asigna 2 (admin).
        3. Para otros casos, se usa el rol solicitado o 5 (auditor) por defecto.
        
        IMPORTANTE: Solo puede haber UN administrador (identity_type_id=2) por organización.
        Los usuarios adicionales creados desde el panel son auditores (identity_type_id=5)
        y pueden tener otros roles asignados en tablas relacionadas con proyectos.
        """
        # Si se solicita explícitamente identity_type_id = 5 (auditor/usuario base),
        # SIEMPRE se respeta. Este es el rol para usuarios creados desde el panel.
        if requested_identity_type_id == 5:
            return 5
        
        manage_roles_path = self._get_manage_roles_path()
        entries = self._load_manage_roles(manage_roles_path)
        is_first_user = not any(
            entry.id_organization == organization_id for entry in entries
        )
        
        # Solo el primer usuario de la organización puede ser administrador
        if is_first_user and requested_identity_type_id is None:
            return 2
        
        # Si se solicita otro rol específico, usarlo
        if requested_identity_type_id is not None:
            return requested_identity_type_id
        
        # Por defecto, usuarios adicionales son auditores (permisos restringidos)
        return 5

    def _create_manage_role_entry(
        self, user_id: int, organization_id: int, identity_type_id: int
    ) -> None:
        """Crea el registro de rol por organización."""

        manage_roles_path = self._get_manage_roles_path()
        entries = self._load_manage_roles(manage_roles_path)
        now_str = datetime.now().strftime("%d/%m/%y-%H:%M")
        entries.append(
            ManageRoleByOrgDto(
                id_user=user_id,
                id_organization=organization_id,
                identity_type_id=identity_type_id,
                create_date=now_str,
                modification_date="",
                id_modifier_user=1,
                active=True,
            )
        )
        self._store_manage_roles(manage_roles_path, entries)

    def update_user_active_status(
        self, user_id: int, active: bool, requester_org_id: int, requester_identity_type_id: int = 0
    ) -> dict[str, Any]:
        """
        Actualiza el estado activo/inactivo de un usuario.

        FLUJO CORRECTO (según arquitectura):
        Frontend/Backoffice → Middleware (aquí) → Broker → Backend Core → MariaDB

        Args:
            user_id: ID del usuario a modificar
            active: True para habilitar, False para deshabilitar
            requester_org_id: ID de la organización del usuario que solicita el cambio
            requester_identity_type_id: Tipo de identidad del usuario (1=SuperAdmin permite todo)

        Returns:
            Diccionario con user_id, active y message

        Raises:
            BusinessRuleError: Si hay error en el flujo o el usuario no existe
        """
        storage_mode = self._get_storage_mode()

        if storage_mode == "mock":
            # Solo JSON, sin pasar por broker/backend core
            return self._update_user_status_mock_only(user_id, active, requester_org_id, requester_identity_type_id)
        
        # Modo db_only o mock_and_db: enviar al broker → backend core → MariaDB
        try:
            self._logger.info(
                "Enviando actualización de estado al broker: user_id=%s active=%s org_id=%s",
                user_id,
                active,
                requester_org_id,
            )
            
            # Usar el método del broker client que sigue el flujo correcto
            result = self._broker_client.update_user_status(
                user_id=user_id,
                active=active,
                requester_org_id=requester_org_id,
            )
            
            # Actualizar también el JSON local para mantener consistencia
            if storage_mode == "mock_and_db":
                self._update_user_status_in_json(user_id, active)
            
            return result
            
        except BrokerBackendCommunicationError as e:
            self._logger.error("Error en flujo broker para actualizar usuario: %s", e)
            raise BusinessRuleError(f"Error actualizando usuario: {e}") from e

    def _update_user_status_mock_only(
        self, user_id: int, active: bool, requester_org_id: int, requester_identity_type_id: int = 0
    ) -> dict[str, Any]:
        """Actualiza estado solo en JSON (modo mock)."""
        users_path = self._get_users_file_path()
        all_users = self._load_users(users_path)

        target_user = None
        for user in all_users:
            if user.user_id == user_id:
                target_user = user
                break

        if target_user is None:
            raise BusinessRuleError(f"Usuario con ID {user_id} no encontrado")

        # Validar permisos: SuperAdmin (identity_type_id=1) puede modificar cualquier usuario
        # Otros usuarios solo pueden modificar usuarios de su misma organización
        if requester_identity_type_id != 1 and target_user.organization_id != requester_org_id:
            raise BusinessRuleError(
                "No tiene permisos para modificar usuarios de otra organización"
            )
        
        for user in all_users:
            if user.user_id == user_id:
                user.active = active
                break
        
        self._store_users(users_path, all_users)
        
        action = "habilitado" if active else "deshabilitado"
        self._logger.info(
            "Usuario %s (id=%s) %s por org_id=%s (modo mock)",
            target_user.user_name,
            user_id,
            action,
            requester_org_id,
        )
        
        return {
            "user_id": user_id,
            "active": active,
            "message": f"Usuario {action} correctamente",
        }

    def _update_user_status_in_json(self, user_id: int, active: bool) -> None:
        """Actualiza el estado del usuario en el JSON local."""
        try:
            users_path = self._get_users_file_path()
            all_users = self._load_users(users_path)
            
            for user in all_users:
                if user.user_id == user_id:
                    user.active = active
                    break
            
            self._store_users(users_path, all_users)
            self._logger.info("Usuario id=%s actualizado en JSON: active=%s", user_id, active)
        except Exception as e:
            self._logger.warning("Error actualizando JSON local: %s", e)

    def check_user_exists(self, user_name: str) -> dict[str, Any]:
        """Verifica si existe un usuario por nombre de usuario.
        
        Flujo: Frontend → Middleware (aquí) → Broker → Backend Core → JSON/MariaDB
        
        Args:
            user_name: Nombre de usuario a verificar
        
        Returns:
            Diccionario con exists y user_name
        """
        storage_mode = self._get_storage_mode()
        
        if storage_mode == "mock":
            # Solo JSON local
            users = self._load_users(self._get_users_file_path())
            exists = any(u.user_name.lower() == user_name.lower() for u in users)
            return {"exists": exists, "user_name": user_name}
        
        # Usar broker → backend core
        try:
            return self._broker_client.check_user_exists(user_name)
        except BrokerBackendCommunicationError as e:
            self._logger.error("Error verificando usuario: %s", e)
            raise BusinessRuleError(f"Error verificando usuario: {e}") from e

    def get_user_by_email(self, email: str) -> dict[str, Any]:
        """Obtiene datos de un usuario por email.
        
        Flujo: Frontend → Middleware (aquí) → Broker → Backend Core → JSON/MariaDB
        
        Args:
            email: Email del usuario
        
        Returns:
            Diccionario con datos del usuario o found=False
        """
        storage_mode = self._get_storage_mode()
        
        if storage_mode == "mock":
            # Solo JSON local
            users = self._load_users(self._get_users_file_path())
            email_lower = email.lower().strip()
            for user in users:
                if user.user_email.lower() == email_lower:
                    return {
                        "found": True,
                        "user_id": user.user_id,
                        "user_name": user.user_name,
                        "user_email": user.user_email,
                        "user_mobile": user.user_mobile,
                        "organization_id": user.organization_id,
                    }
            return {"found": False}
        
        # Usar broker → backend core
        try:
            return self._broker_client.get_user_by_email(email)
        except BrokerBackendCommunicationError as e:
            self._logger.error("Error obteniendo usuario por email: %s", e)
            raise BusinessRuleError(f"Error obteniendo usuario: {e}") from e

    def update_user_password(
        self, email: str, new_password: str, new_otp: str
    ) -> dict[str, Any]:
        """Actualiza contraseña y OTP de un usuario.
        
        Flujo: Frontend → Middleware (aquí) → Broker → Backend Core → JSON/MariaDB
        
        Args:
            email: Email del usuario
            new_password: Nueva contraseña (ya cifrada)
            new_otp: Nuevo código OTP
        
        Returns:
            Diccionario con success y message
        """
        storage_mode = self._get_storage_mode()
        
        if storage_mode == "mock":
            # Solo JSON local
            users_path = self._get_users_file_path()
            users = self._load_users(users_path)
            email_lower = email.lower().strip()
            
            user_found = False
            for user in users:
                if user.user_email.lower() == email_lower:
                    user.user_password = new_password
                    user.user_otp = new_otp
                    user_found = True
                    break
            
            if not user_found:
                return {"success": False, "message": MSG_USER_NOT_FOUND}
            
            self._store_users(users_path, users)
            return {"success": True, "message": "Contraseña actualizada correctamente"}
        
        # Usar broker → backend core
        try:
            return self._broker_client.update_user_password(email, new_password, new_otp)
        except BrokerBackendCommunicationError as e:
            self._logger.error("Error actualizando contraseña: %s", e)
            raise BusinessRuleError(f"Error actualizando contraseña: {e}") from e

    def get_organization_users(
        self, organization_id: int, identity_type_id: int | None = 5, active_only: bool = True
    ) -> list[dict[str, Any]]:
        """
        Obtiene los usuarios de una organización filtrados por identity_type_id.
        
        Args:
            organization_id: ID de la organización
            identity_type_id: Filtrar por tipo de identidad (default: 5 = auditores)
            active_only: Si True, solo retorna usuarios activos (default: True)
                         El backoffice usa False para ver también usuarios inactivos
        
        Returns:
            Lista de diccionarios con user_id, user_name y active
        """
        users_path = self._get_users_file_path()
        all_users = self._load_users(users_path)
        
        # Filtrar por organización, identity_type_id y opcionalmente por active
        filtered_users = [
            {
                "user_id": user.user_id,
                "user_name": user.user_name,
                "active": user.active,
            }
            for user in all_users
            if user.organization_id == organization_id
            and (identity_type_id is None or user.identity_type_id == identity_type_id)
            and (not active_only or user.active)  # Filtrar inactivos si active_only=True
        ]
        
        self._logger.info(
            "Listado usuarios org_id=%s identity_type_id=%s active_only=%s total=%s",
            organization_id,
            identity_type_id,
            active_only,
            len(filtered_users),
        )
        
        return filtered_users

    def _prepare_user_creation_payload(
        self, user_data: dict[str, Any]
    ) -> dict[str, Any]:
        """Resuelve tipo de cuenta, rechaza roles internos y valida unicidad."""
        account_kind = str(user_data.get("account_kind") or "").strip().lower()
        requested_raw = user_data.get("identity_type_id")
        requested_id: int | None
        if requested_raw is None or requested_raw == "":
            requested_id = None
        else:
            requested_id = int(requested_raw)
            try:
                reject_internal_identity_from_public_ui(requested_id)
            except AccountIdentityError as exc:
                raise BusinessRuleError(MSG_INTERNAL_ROLE_FORBIDDEN) from exc

        organization_id = int(user_data.get("organization_id") or 0)

        if account_kind:
            try:
                identity_type_id = resolve_public_registration_identity(account_kind)
            except AccountIdentityError as exc:
                raise BusinessRuleError(str(exc)) from exc
            if identity_type_id == IDENTITY_INDIVIDUAL:
                organization_id = 0
            elif organization_id <= 0:
                raise BusinessRuleError(
                    "La cuenta de organización requiere una organización"
                )
        else:
            if organization_id <= 0:
                raise BusinessRuleError(
                    "La organización es obligatoria para este alta"
                )
            identity_type_id = self._get_manage_roles_identity_type_id(
                organization_id, requested_id
            )
            try:
                reject_internal_identity_from_public_ui(identity_type_id)
            except AccountIdentityError as exc:
                raise BusinessRuleError(MSG_INTERNAL_ROLE_FORBIDDEN) from exc

        users = self._load_users(self._get_users_file_path())
        email = str(user_data.get("user_email", "")).strip().lower()
        if email and any(user.user_email.lower() == email for user in users):
            raise BusinessRuleError(MSG_EMAIL_ALREADY_REGISTERED)
        user_name = str(user_data.get("user_name", "")).strip()
        if organization_id == 0:
            name_clash = any(
                user.user_name == user_name and int(user.organization_id or 0) == 0
                for user in users
            )
        else:
            name_clash = any(
                user.user_name == user_name
                and int(user.organization_id or 0) == organization_id
                for user in users
            )
        if name_clash:
            raise BusinessRuleError(MSG_USERNAME_ALREADY_EXISTS)

        return {
            **user_data,
            "organization_id": organization_id,
            "identity_type_id": identity_type_id,
            "user_email": email,
            "user_name": user_name,
        }

    def create_user(self, user_data: dict[str, Any]) -> UserCreationResult:
        """Crea un usuario y registra su rol por organización.
        
        Según STORAGE_MODE:
        - mock: Solo guarda en JSON local
        - mock_and_db: Guarda en JSON y envía al broker->core->DB
        - db_only: Solo envía al broker->core->DB
        """
        user_data_resolved = self._prepare_user_creation_payload(user_data)
        
        # Determinar flujo según STORAGE_MODE
        if self._storage_mode == StorageMode.DB_ONLY:
            # Solo usar broker -> core -> DB
            return self._create_user_via_broker(user_data_resolved)
        elif self._storage_mode == StorageMode.MOCK_AND_DB:
            # Guardar en JSON local Y enviar al broker
            result = self._create_user_local(user_data_resolved)
            try:
                self._broker_client.create_user(user_data_resolved)
                self._logger.info(
                    "Usuario replicado en DB vía broker user_id=%s",
                    result.user_id,
                )
            except Exception as exc:
                self._logger.warning(
                    "Error al replicar usuario en DB: %s", exc
                )
            return result
        else:
            # MOCK_ONLY: Solo JSON local
            return self._create_user_local(user_data_resolved)
    
    def _create_user_local(self, user_data: dict[str, Any]) -> UserCreationResult:
        """Crea un usuario en el almacenamiento JSON local."""
        users_path = self._get_users_file_path()
        users = self._load_users(users_path)
        existing_ids = [user.user_id for user in users]
        next_id = max(existing_ids, default=0) + 1
        organization_id = int(user_data.get("organization_id") or 0)
        identity_type_id = int(user_data.get("identity_type_id") or 5)

        user_record = UserDto(
            user_id=next_id,
            organization_id=organization_id,
            identity_type_id=identity_type_id,
            user_name=str(user_data.get("user_name", "")).strip(),
            user_password=user_data.get("user_password", ""),
            user_email=str(user_data.get("user_email", "")).strip().lower(),
            user_mobile=str(user_data.get("user_mobile", "")).strip(),
            user_otp=user_data.get("user_otp", ""),
            active=bool(user_data.get("active", True)),
            blocked=bool(user_data.get("blocked", False)),
            contact_info=user_data.get("contact_info", {}),
            billing_info=user_data.get("billing_info", {}),
        )
        users.append(user_record)
        self._store_users(users_path, users)
        if organization_id > 0:
            self._create_manage_role_entry(next_id, organization_id, identity_type_id)
        self._logger.info(
            "Usuario creado (local) user_id=%s org_id=%s role_id=%s",
            next_id,
            organization_id,
            identity_type_id,
        )
        return UserCreationResult(
            user_id=next_id,
            organization_id=organization_id,
            identity_type_id=identity_type_id,
        )
    
    def _create_user_via_broker(self, user_data: dict[str, Any]) -> UserCreationResult:
        """Crea un usuario enviando al broker -> backend core -> DB."""
        try:
            response = self._broker_client.create_user(user_data)
            user_id = response.get("user_id", 0)
            organization_id = response.get("organization_id", user_data.get("organization_id", 1))
            identity_type_id = response.get("identity_type_id", user_data.get("identity_type_id", 5))
            
            self._logger.info(
                "Usuario creado (vía broker) user_id=%s org_id=%s role_id=%s",
                user_id,
                organization_id,
                identity_type_id,
            )
            return UserCreationResult(
                user_id=user_id,
                organization_id=organization_id,
                identity_type_id=identity_type_id,
            )
        except Exception as exc:
            self._logger.error("Error al crear usuario vía broker: %s", exc)
            raise BusinessRuleError(f"Error al crear usuario: {exc}") from exc

    async def process_data(
        self, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Aplica reglas de negocio y llama al backend."""

        self._logger.info(
            "Inicio de procesamiento de datos user_id=%s org_id=%s",
            session.user_id,
            session.organization_id,
        )

        if not payload:
            raise BusinessRuleError("El payload no puede estar vacío")

        response = await self._interface.process_data(payload)
        self._logger.info(
            "Procesamiento completado user_id=%s org_id=%s",
            session.user_id,
            session.organization_id,
        )
        return response

    # === Métodos de Training (Backend IA) ===

    def _configure_broker_security(self, session: SessionContext) -> None:
        """Configura el contexto de seguridad en el broker client.

        Este método propaga los tokens JWT al broker para mantener
        el contexto de sesión en todo el flujo (Security by Design).

        Args:
            session: Contexto de sesión validado con tokens
        """
        if self._broker_client is None:
            return

        self._broker_client.set_security_context(
            authorization=session.authorization_header,
            session_token=session.session_token,
        )
        self._logger.debug(
            "Contexto de seguridad configurado para broker: user_id=%s",
            session.user_id,
        )

    def trainer_health_check(self, session: SessionContext) -> dict[str, Any]:
        """Verifica el estado del servicio trainer.

        Args:
            session: Contexto de sesión del usuario

        Returns:
            Estado del servicio trainer

        Raises:
            BusinessRuleError: Si no se puede contactar al trainer
        """
        self._configure_broker_security(session)
        try:
            return self._broker_client.trainer_health_check()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo verificar el estado del trainer"
            ) from exc

    def ollama_health(self, session: SessionContext) -> dict[str, Any]:
        """Verifica el estado de Ollama en el trainer."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.ollama_health()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo verificar el estado de Ollama") from exc

    def ollama_list_models(self, session: SessionContext) -> dict[str, Any]:
        """Obtiene la lista de modelos de Ollama."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.ollama_list_models()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo obtener la lista de modelos") from exc

    def ollama_generate(self, request: dict, session: SessionContext) -> dict[str, Any]:
        """Genera texto con Ollama."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.ollama_generate(request)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("Error generando texto con Ollama") from exc

    def ollama_chat(self, request: dict, session: SessionContext) -> dict[str, Any]:
        """Chat con Ollama."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.ollama_chat(request)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("Error en chat con Ollama") from exc

    def clone_version_for_training(
        self,
        payload: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Clona una versión para entrenamiento.

        Args:
            payload: Datos de la versión a clonar
            session: Contexto de sesión del usuario

        Returns:
            Resultado del clonado con path de destino

        Raises:
            BusinessRuleError: Si no tiene permisos o falla el clonado
        """
        # Validar permisos de entrenamiento
        if not self.has_low_level_permission(session, "training_create"):
            raise BusinessRuleError(
                "Sin permisos para clonar versiones para entrenamiento"
            )

        self._configure_broker_security(session)

        # Añadir identity_type_id para validación en backend
        payload_with_auth = {
            **payload,
            "identity_type_id": session.identity_type_id,
        }

        self._logger.info(
            "Clonando versión para entrenamiento: user_id=%s org_id=%s project_id=%s",
            session.user_id,
            payload.get("id_organization"),
            payload.get("id_project"),
        )

        try:
            return self._broker_client.clone_version_for_training(payload_with_auth)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo clonar la versión para entrenamiento"
            ) from exc

    def start_training(
        self,
        payload: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Inicia un proceso de entrenamiento.

        Args:
            payload: Configuración del entrenamiento
            session: Contexto de sesión del usuario

        Returns:
            ID del entrenamiento iniciado

        Raises:
            BusinessRuleError: Si no tiene permisos o falla el inicio
        """
        # Validar permisos de entrenamiento
        if not self.has_low_level_permission(session, "training_start"):
            raise BusinessRuleError("Sin permisos para iniciar entrenamiento")

        self._configure_broker_security(session)

        payload_with_auth = {
            **payload,
            "identity_type_id": session.identity_type_id,
        }

        self._logger.info(
            "Iniciando entrenamiento: user_id=%s org_id=%s project_id=%s",
            session.user_id,
            payload.get("id_organization"),
            payload.get("id_project"),
        )

        try:
            return self._broker_client.start_training(payload_with_auth)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo iniciar el entrenamiento") from exc

    def stop_training(
        self,
        payload: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Detiene un proceso de entrenamiento.

        Args:
            payload: Datos del entrenamiento a detener
            session: Contexto de sesión del usuario

        Returns:
            Confirmación de detención

        Raises:
            BusinessRuleError: Si no tiene permisos o falla la detención
        """
        # Validar permisos de entrenamiento
        if not self.has_low_level_permission(session, "training_stop"):
            raise BusinessRuleError("Sin permisos para detener entrenamiento")

        self._configure_broker_security(session)

        payload_with_auth = {
            **payload,
            "identity_type_id": session.identity_type_id,
        }

        self._logger.info(
            "Deteniendo entrenamiento: user_id=%s training_id=%s",
            session.user_id,
            payload.get("training_id"),
        )

        try:
            return self._broker_client.stop_training(payload_with_auth)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo detener el entrenamiento") from exc

    def get_training_status(
        self,
        training_id: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Obtiene el estado de un entrenamiento.

        Args:
            training_id: ID del entrenamiento
            session: Contexto de sesión del usuario

        Returns:
            Estado del entrenamiento con métricas

        Raises:
            BusinessRuleError: Si no tiene permisos o falla la consulta
        """
        # Validar permisos de lectura de entrenamiento
        if not self.has_low_level_permission(session, "training_read"):
            raise BusinessRuleError("Sin permisos para ver estado de entrenamiento")

        self._configure_broker_security(session)

        try:
            return self._broker_client.get_training_status(
                training_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo obtener el estado del entrenamiento"
            ) from exc

    def list_models(
        self,
        session: SessionContext,
        id_organization: int | None = None,
        id_project: int | None = None,
    ) -> dict[str, Any]:
        """Lista modelos entrenados.

        Args:
            session: Contexto de sesión del usuario
            id_organization: Filtro por organización
            id_project: Filtro por proyecto

        Returns:
            Lista de modelos

        Raises:
            BusinessRuleError: Si no tiene permisos o falla la consulta
        """
        # Validar permisos de lectura de entrenamiento
        if not self.has_low_level_permission(session, "training_read"):
            raise BusinessRuleError("Sin permisos para listar modelos")

        self._configure_broker_security(session)

        try:
            return self._broker_client.list_models(
                id_organization, id_project, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo listar los modelos") from exc

    def get_model_metrics(
        self,
        model_id: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Obtiene métricas de un modelo.

        Args:
            model_id: ID del modelo
            session: Contexto de sesión del usuario

        Returns:
            Métricas del modelo

        Raises:
            BusinessRuleError: Si no tiene permisos o falla la consulta
        """
        # Validar permisos de lectura de entrenamiento
        if not self.has_low_level_permission(session, "training_read"):
            raise BusinessRuleError("Sin permisos para ver métricas del modelo")

        self._configure_broker_security(session)

        try:
            return self._broker_client.get_model_metrics(
                model_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo obtener las métricas del modelo"
            ) from exc

    def get_training_permissions(
        self,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Obtiene permisos de entrenamiento para el usuario actual.

        Args:
            session: Contexto de sesión del usuario

        Returns:
            Diccionario con permisos de entrenamiento
        """
        self._configure_broker_security(session)

        try:
            return self._broker_client.get_training_permissions(
                session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo obtener los permisos de entrenamiento"
            ) from exc

    @staticmethod
    def _ensure_job_owner_user_id(
        payload: dict[str, Any], session: SessionContext
    ) -> None:
        """Inyecta el dueño de sesión si el payload no lo trae."""
        if int(payload.get("id_user") or 0) <= 0:
            payload["id_user"] = session.user_id

    def send_documentacion(
        self,
        payload: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Envía solicitud de análisis de documentación al trainer vía broker.

        Args:
            payload: Datos del job con prompt_final, ids de org/prj/ver, etc.
            session: Contexto de sesión del usuario

        Returns:
            Respuesta ACK del trainer
        """
        # Validar permiso de entrenamiento
        if not self.has_low_level_permission(session, "training_create"):
            raise BusinessRuleError(
                "Sin permisos para enviar análisis de documentación"
            )

        self._configure_broker_security(session)

        # Añadir identity_type_id y dueño al payload
        payload["identity_type_id"] = session.identity_type_id
        self._ensure_job_owner_user_id(payload, session)

        try:
            return self._broker_client.send_documentacion(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo enviar la solicitud de análisis de documentación"
            ) from exc

    def get_training_params(
        self,
        org_id: int,
        project_id: int,
        version_id: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Obtiene parámetros de entrenamiento (defaults o último job).

        Valida permiso training_read antes de consultar.
        Delega en Broker → Backend Core → MariaDB.

        Args:
            org_id: ID de la organización.
            project_id: ID del proyecto.
            version_id: ID de la versión.
            session: Contexto de sesión del usuario.

        Returns:
            Diccionario con parámetros, flags y modelos disponibles.
        """
        # Validar permiso de lectura de entrenamiento
        if not self.has_low_level_permission(session, "training_read"):
            raise BusinessRuleError(
                "Sin permisos para consultar parámetros de entrenamiento"
            )

        self._configure_broker_security(session)

        try:
            return self._broker_client.get_training_params(
                org_id, project_id, version_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo obtener parámetros de entrenamiento"
            ) from exc

    def list_active_models(self, session: SessionContext) -> dict[str, Any]:
        """Lista modelos activos via Broker → Backend Core.

        Args:
            session: Contexto de sesión del usuario.

        Returns:
            Diccionario con success y lista de modelos activos.
        """
        if not self.has_low_level_permission(session, "training_read"):
            raise BusinessRuleError(
                "Sin permisos para consultar modelos activos"
            )

        self._configure_broker_security(session)

        try:
            return self._broker_client.list_active_models()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo obtener modelos activos"
            ) from exc

    def send_entrenamiento(
        self,
        payload: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Envía solicitud de entrenamiento inicial al trainer vía broker.

        Args:
            payload: Datos con ids de org/prj/ver y pat_version.
            session: Contexto de sesión del usuario

        Returns:
            Respuesta ACK del trainer
        """
        # Validar permiso de entrenamiento
        if not self.has_low_level_permission(session, "training_create"):
            raise BusinessRuleError(
                "Sin permisos para enviar solicitud de entrenamiento"
            )

        self._configure_broker_security(session)
        self._ensure_job_owner_user_id(payload, session)

        try:
            return self._broker_client.send_entrenamiento(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo enviar la solicitud de entrenamiento"
            ) from exc

    def send_metadatos(
        self,
        payload: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Envía solicitud de análisis de metadatos al trainer vía broker.

        Args:
            payload: Datos del job con prompt_final, ids de org/prj/ver, etc.
            session: Contexto de sesión del usuario

        Returns:
            Respuesta ACK del trainer
        """
        # Validar permiso de entrenamiento
        if not self.has_low_level_permission(session, "training_create"):
            raise BusinessRuleError(
                "Sin permisos para enviar análisis de metadatos"
            )

        self._configure_broker_security(session)

        # Añadir identity_type_id y dueño al payload
        payload["identity_type_id"] = session.identity_type_id
        self._ensure_job_owner_user_id(payload, session)

        try:
            return self._broker_client.send_metadatos(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo enviar la solicitud de análisis de metadatos"
            ) from exc

    def send_autonomous_training(
        self,
        payload: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Envía solicitud de entrenamiento autónomo al trainer vía broker.

        Ejecuta las fases 6-9 (Dataset + LoRA + GGUF export).

        Args:
            payload: Datos con ids y collection_name del RAG previo.
            session: Contexto de sesión del usuario

        Returns:
            Respuesta ACK del trainer con training_mode
        """
        # Validar permiso de entrenamiento
        if not self.has_low_level_permission(session, "training_create"):
            raise BusinessRuleError(
                "Sin permisos para enviar entrenamiento autónomo"
            )

        self._configure_broker_security(session)
        self._ensure_job_owner_user_id(payload, session)

        try:
            return self._broker_client.send_autonomous_training(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo enviar la solicitud de entrenamiento autónomo"
            ) from exc

    def get_autonomous_training_progress(
        self,
        id_entrenamiento: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Consulta el progreso del entrenamiento autónomo (fases 6-9) vía broker.

        Args:
            id_entrenamiento: ID del entrenamiento autónomo a consultar
            session: Contexto de sesión del usuario

        Returns:
            Diccionario con success y data (subphases del entrenamiento autónomo)
        """
        # Validar permiso de consulta de entrenamiento
        if not self.has_low_level_permission(session, "training_read"):
            raise BusinessRuleError(
                "Sin permisos para consultar progreso de entrenamiento autónomo"
            )

        self._configure_broker_security(session)

        try:
            return self._broker_client.get_autonomous_training_progress(id_entrenamiento)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo consultar el progreso del entrenamiento autónomo"
            ) from exc

    def download_autonomous_package(
        self,
        id_entrenamiento: int,
        session: SessionContext,
    ):
        """Descarga el paquete ZIP del modelo autónomo generado vía broker.

        Args:
            id_entrenamiento: ID del entrenamiento autónomo
            session: Contexto de sesión del usuario

        Returns:
            httpx.Response con el contenido del archivo ZIP
        """
        # Validar permiso de descarga
        if not self.has_low_level_permission(session, "training_read"):
            raise BusinessRuleError(
                "Sin permisos para descargar paquete de entrenamiento autónomo"
            )

        self._configure_broker_security(session)

        try:
            return self._broker_client.download_autonomous_package(id_entrenamiento)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo descargar el paquete del entrenamiento autónomo"
            ) from exc

    def list_autonomous_packages(
        self,
        session: SessionContext,
        id_organizacion: int | None = None,
        id_proyecto: int | None = None,
        id_version: int | None = None,
    ) -> dict[str, Any]:
        """Lista los paquetes autónomos disponibles para descargar vía broker.

        Args:
            session: Contexto de sesión del usuario
            id_organizacion: Filtrar por organización (opcional)
            id_proyecto: Filtrar por proyecto (opcional)
            id_version: Filtrar por versión (opcional)

        Returns:
            Diccionario con success y lista de paquetes
        """
        # Validar permiso de lectura
        if not self.has_low_level_permission(session, "training_read"):
            raise BusinessRuleError(
                "Sin permisos para listar paquetes de entrenamiento"
            )

        self._configure_broker_security(session)

        try:
            return self._broker_client.list_autonomous_packages(id_organizacion, id_proyecto, id_version)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo listar los paquetes autónomos"
            ) from exc

    def cancel_entrenamiento(
        self,
        payload: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Cancela un entrenamiento en progreso vía broker.

        Args:
            payload: Datos con id_entrenamiento y motivo.
            session: Contexto de sesión del usuario

        Returns:
            Respuesta del broker indicando éxito o error
        """
        # Validar permiso de cancelación de entrenamiento
        if not self.has_low_level_permission(session, "training_create"):
            raise BusinessRuleError(
                "Sin permisos para cancelar entrenamiento"
            )

        self._configure_broker_security(session)

        try:
            return self._broker_client.cancel_entrenamiento(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo cancelar el entrenamiento"
            ) from exc

    def get_training_progress(
        self,
        id_entrenamiento: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Consulta el progreso actual de un entrenamiento vía broker.

        Args:
            id_entrenamiento: ID del entrenamiento a consultar
            session: Contexto de sesión del usuario

        Returns:
            Diccionario con success y data (phases, last_update)
        """
        # Validar permiso de consulta de entrenamiento
        if not self.has_low_level_permission(session, "training_read"):
            raise BusinessRuleError(
                "Sin permisos para consultar progreso de entrenamiento"
            )

        self._configure_broker_security(session)

        try:
            return self._broker_client.get_training_progress(id_entrenamiento)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo consultar el progreso del entrenamiento"
            ) from exc

    # ========================================================================
    # Gestión de Proyectos
    # ========================================================================

    def get_organization_projects(
        self,
        organization_id: int,
        session: SessionContext,
        include_deleted: bool = False,
    ) -> dict[str, Any]:
        """Obtiene los proyectos de una organización.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB

        Args:
            organization_id: ID de la organización
            session: Contexto de sesión del usuario
            include_deleted: Si True, incluye proyectos con existe=false

        Returns:
            {"projects": [...], "total": int}
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Consultando proyectos org_id=%s user_id=%s include_deleted=%s",
            organization_id,
            session.user_id,
            include_deleted,
        )

        try:
            return self._broker_client.get_organization_projects(
                organization_id, include_deleted=include_deleted
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudieron obtener los proyectos: {exc}"
            ) from exc

    def create_project(
        self,
        payload: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Crea un nuevo proyecto.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB

        El trigger en MariaDB crea automáticamente:
        - Registro en tabla estado (versión 1)
        - Registro en tabla cambios (tipo "Alta proyecto")

        Args:
            payload: {"nombre": str, "descripcion": str, "id_organizacion": int, ...}
            session: Contexto de sesión del usuario

        Returns:
            {"project_id": int, "nombre": str, ...}
        """
        self._configure_broker_security(session)

        nombre = payload.get("nombre", "").strip()
        if not nombre:
            raise BusinessRuleError("El nombre del proyecto es obligatorio")

        self._logger.info(
            "[middleware] Creando proyecto: nombre=%s org_id=%s user_id=%s",
            nombre,
            payload.get("id_organizacion"),
            session.user_id,
        )

        try:
            return self._broker_client.create_project(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo crear el proyecto: {exc}"
            ) from exc

    def update_project(
        self,
        project_id: int,
        update_data: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Actualiza un proyecto existente.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB

        El trigger en MariaDB registra cambios automáticamente.

        Args:
            project_id: ID del proyecto
            update_data: Campos a actualizar
            session: Contexto de sesión del usuario

        Returns:
            {"success": True, "updated": True, "project_id": int}
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Actualizando proyecto: project_id=%s data=%s user_id=%s",
            project_id,
            update_data,
            session.user_id,
        )

        try:
            return self._broker_client.update_project(project_id, update_data)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar el proyecto: {exc}"
            ) from exc

    def delete_project(
        self,
        project_id: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Elimina un proyecto.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB

        El trigger en MariaDB registra el borrado.

        Args:
            project_id: ID del proyecto
            session: Contexto de sesión del usuario

        Returns:
            {"success": True, "deleted": True, "project_id": int}
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Eliminando proyecto: project_id=%s user_id=%s",
            project_id,
            session.user_id,
        )

        try:
            return self._broker_client.delete_project(project_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo eliminar el proyecto: {exc}"
            ) from exc

    def request_project_support(
        self,
        project_id: int,
        tipo_cambio: str,
        descripcion: str,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Registra una solicitud de soporte para un proyecto.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB

        Args:
            project_id: ID del proyecto
            tipo_cambio: Tipo de cambio a registrar
            descripcion: Descripción de la solicitud
            session: Contexto de sesión del usuario

        Returns:
            {"success": True, "cambio_id": int | None}
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Solicitud de soporte: project_id=%s tipo=%s user_id=%s",
            project_id,
            tipo_cambio,
            session.user_id,
        )

        try:
            return self._broker_client.request_project_support(
                project_id, tipo_cambio, descripcion
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo registrar la solicitud de soporte: {exc}"
            ) from exc

    # ========================================================================
    # GESTIÓN DE ROLES DE USUARIO EN PROYECTOS
    # ========================================================================

    def get_project_roles_base(self, session: SessionContext) -> dict[str, Any]:
        """Obtiene el catálogo maestro de roles base para proyectos.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB

        Esta información es reutilizable por todas las aplicaciones
        para selectores de roles y validaciones de seguridad.

        Args:
            session: Contexto de sesión del usuario

        Returns:
            {"roles": [{"id": int, "nombre_rol": str, "descripcion": str}, ...], "total": int}
        """
        self._configure_broker_security(session)

        self._logger.info("[middleware] Consultando catálogo de roles base")

        try:
            return self._broker_client.get_project_roles_base()
        except Exception as e:
            self._logger.error("[middleware] Error obteniendo roles base: %s", e)
            raise BusinessRuleError(f"Error obteniendo roles base: {e}") from e

    def get_user_project_roles(
        self, user_id: int, organization_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Obtiene los roles de un usuario en proyectos.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB

        Args:
            user_id: ID del usuario
            organization_id: ID de la organización
            session: Contexto de sesión del usuario

        Returns:
            {"user_id": int, "organization_id": int, "roles": [...], "total": int}
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Consultando roles de usuario %s en org %s",
            user_id,
            organization_id,
        )

        try:
            return self._broker_client.get_user_project_roles(user_id, organization_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudieron obtener roles del usuario: {exc}"
            ) from exc

    def assign_user_to_project(
        self, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Asigna un usuario a un proyecto.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB

        Args:
            payload: {"id_usuario": int, "id_proyecto": int, "id_organizacion": int, "id_rol": int}
            session: Contexto de sesión del usuario

        Returns:
            {"success": True, "message": str, ...}
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Asignando usuario %s a proyecto %s con rol %s",
            payload.get("id_usuario"),
            payload.get("id_proyecto"),
            payload.get("id_rol"),
        )

        try:
            return self._broker_client.assign_user_to_project(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo asignar usuario al proyecto: {exc}"
            ) from exc

    def remove_user_from_project(
        self, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Quita un usuario de un proyecto.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB

        Args:
            payload: {"id_usuario": int, "id_proyecto": int, "id_organizacion": int}
            session: Contexto de sesión del usuario

        Returns:
            {"success": True, "message": str, ...}
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Quitando usuario %s de proyecto %s",
            payload.get("id_usuario"),
            payload.get("id_proyecto"),
        )

        try:
            return self._broker_client.remove_user_from_project(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo quitar usuario del proyecto: {exc}"
            ) from exc

    # ========================================================================
    # GESTIÓN DE TICKETS DE SOPORTE
    # ========================================================================

    def create_ticket(
        self, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Crea un nuevo ticket de soporte.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB

        Args:
            payload: {titulo, consulta, id_proyecto?}
            session: Contexto de sesión del usuario

        Returns:
            {"success": True, "ticket_id": int, "mensaje": str}
        """
        self._configure_broker_security(session)

        # Validar que la sesión tenga user_id válido
        if session.user_id <= 0:
            raise BusinessRuleError(f"Sesión sin user_id válido: {session.user_id}")

        # Añadir datos de la sesión al payload
        # Si el payload ya trae id_organizacion (desde backoffice selector), respetar ese valor
        if not payload.get("id_organizacion"):
            payload["id_organizacion"] = session.organization_id
        payload["cliente_id"] = session.user_id

        self._logger.info(
            "[middleware] Creando ticket: titulo=%s cliente_id=%s org_id=%s payload=%s",
            payload.get("titulo"),
            session.user_id,
            session.organization_id,
            payload,
        )

        try:
            return self._broker_client.create_ticket(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo crear el ticket: {exc}") from exc

    def get_organization_tickets(
        self, organization_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Obtiene los tickets de una organización.

        Args:
            organization_id: ID de la organización
            session: Contexto de sesión del usuario

        Returns:
            {"tickets": [...], "total": int}
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Consultando tickets org_id=%s user_id=%s",
            organization_id,
            session.user_id,
        )

        try:
            return self._broker_client.get_organization_tickets(organization_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudieron obtener los tickets: {exc}"
            ) from exc

    def get_ticket_detail(
        self, ticket_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Obtiene el detalle de un ticket específico."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Consultando ticket_id=%s user_id=%s",
            ticket_id,
            session.user_id,
        )

        try:
            return self._broker_client.get_ticket_detail(ticket_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo obtener el ticket: {exc}") from exc

    def update_ticket(
        self, ticket_id: int, update_data: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Actualiza estado/prioridad de un ticket."""
        self._configure_broker_security(session)

        # Añadir user_id para registro de cambios
        update_data["user_id"] = session.user_id

        self._logger.info(
            "[middleware] Actualizando ticket_id=%s data=%s user_id=%s",
            ticket_id,
            update_data,
            session.user_id,
        )

        try:
            return self._broker_client.update_ticket(ticket_id, update_data)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar el ticket: {exc}"
            ) from exc

    def add_ticket_response(
        self, ticket_id: int, respuesta: str, session: SessionContext
    ) -> dict[str, Any]:
        """Añade respuesta a un ticket."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Añadiendo respuesta a ticket_id=%s user_id=%s",
            ticket_id,
            session.user_id,
        )

        try:
            # Enviar user_id para registrar autor de la respuesta
            return self._broker_client.add_ticket_response(
                ticket_id, respuesta, user_id=session.user_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo añadir la respuesta: {exc}") from exc

    # ========================================================================
    # GESTIÓN DE CONVERSACIONES Y CAMBIOS
    # ========================================================================

    def get_user_conversation(
        self, user_id: int, org_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Busca conversación abierta de un usuario.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Buscando conversación user_id=%s org_id=%s",
            user_id, org_id,
        )

        try:
            return self._broker_client.get_user_conversation(user_id, org_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error buscando conversación: {exc}"
            ) from exc

    def create_conversation(
        self, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Crea una nueva conversación.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Creando conversación org=%s user=%s",
            payload.get("id_organizacion"),
            payload.get("id_usuario_cliente"),
        )

        try:
            return self._broker_client.create_conversation(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error creando conversación: {exc}"
            ) from exc

    def get_conversation_messages(
        self, conversation_id: int, session: SessionContext
    ) -> list[dict[str, Any]]:
        """Obtiene los mensajes de una conversación.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Obteniendo mensajes conversación=%s",
            conversation_id,
        )

        try:
            return self._broker_client.get_conversation_messages(conversation_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error obteniendo mensajes: {exc}"
            ) from exc

    def send_conversation_message(
        self, conversation_id: int, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Envía un mensaje en una conversación.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Enviando mensaje en conversación=%s user=%s",
            conversation_id, session.user_id,
        )

        try:
            return self._broker_client.send_conversation_message(
                conversation_id, payload
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error enviando mensaje: {exc}"
            ) from exc

    def mark_conversation_read(
        self, conversation_id: int, tipo_lector: str, session: SessionContext
    ) -> dict[str, Any]:
        """Marca mensajes como leídos.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Marcando leídos conversación=%s tipo=%s",
            conversation_id, tipo_lector,
        )

        try:
            return self._broker_client.mark_conversation_read(
                conversation_id, tipo_lector
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error marcando leídos: {exc}"
            ) from exc

    def get_cambios_calendar(
        self,
        org_id: int,
        session: SessionContext,
        mes: int | None = None,
        anio: int | None = None,
        proyecto_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Obtiene eventos del calendario.

        Flujo: Frontend → Middleware → Broker → Backend Core → MariaDB
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Consultando cambios org=%s mes=%s anio=%s proyecto=%s",
            org_id, mes, anio, proyecto_id,
        )

        try:
            return self._broker_client.get_cambios_calendar(
                org_id, mes=mes, anio=anio, proyecto_id=proyecto_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error consultando cambios: {exc}"
            ) from exc

    # ========================================================================
    # CONVERSACIONES - BACKOFFICE
    # ========================================================================

    def get_organization_conversations(
        self, org_id: int, session: SessionContext, solo_activas: bool = True
    ) -> list[dict[str, Any]]:
        """Obtiene conversaciones de una organización."""
        self._configure_broker_security(session)
        self._logger.info(
            "[middleware] Consultando conversaciones org=%s", org_id,
        )
        try:
            return self._broker_client.get_organization_conversations(
                org_id, solo_activas=solo_activas
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error consultando conversaciones org: {exc}"
            ) from exc

    def join_conversation(
        self, conversation_id: int, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Un usuario interno se une a una conversación."""
        self._configure_broker_security(session)
        self._logger.info(
            "[middleware] Unirse a conversación %s", conversation_id,
        )
        try:
            return self._broker_client.join_conversation(conversation_id, payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error uniéndose a conversación: {exc}"
            ) from exc

    def get_conversation_detail(
        self, conversation_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Obtiene detalle de una conversación."""
        self._configure_broker_security(session)
        self._logger.info(
            "[middleware] Consultando detalle conversación %s", conversation_id,
        )
        try:
            return self._broker_client.get_conversation_detail(conversation_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error consultando detalle conversación: {exc}"
            ) from exc

    def update_conversation_priority(
        self, conversation_id: int, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Actualiza la prioridad de una conversación."""
        self._configure_broker_security(session)
        self._logger.info(
            "[middleware] Actualizando prioridad conversación %s", conversation_id,
        )
        try:
            return self._broker_client.update_conversation_priority(
                conversation_id, payload
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error actualizando prioridad: {exc}"
            ) from exc

    def update_conversation_state(
        self, conversation_id: int, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Actualiza el estado de una conversación."""
        self._configure_broker_security(session)
        self._logger.info(
            "[middleware] Actualizando estado conversación %s", conversation_id,
        )
        try:
            return self._broker_client.update_conversation_state(
                conversation_id, payload
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error actualizando estado: {exc}"
            ) from exc

    def get_ticket_details(
        self, ticket_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Obtiene detalles de un ticket."""
        self._configure_broker_security(session)
        self._logger.info(
            "[middleware] Consultando detalle ticket %s", ticket_id,
        )
        try:
            return self._broker_client.get_ticket_details(ticket_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error consultando detalle ticket: {exc}"
            ) from exc

    def save_ticket_interaction(
        self, ticket_id: int, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Guarda interacción de ticket."""
        self._configure_broker_security(session)
        self._logger.info(
            "[middleware] Guardando interacción ticket %s", ticket_id,
        )
        try:
            return self._broker_client.save_ticket_interaction(ticket_id, payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error guardando interacción ticket: {exc}"
            ) from exc

    # ========================================================================
    # GESTIÓN DE TECNOLOGÍAS
    # ========================================================================

    def get_tecnologias(self, session: SessionContext) -> dict[str, Any]:
        """Obtiene todas las tecnologías disponibles."""
        self._configure_broker_security(session)

        self._logger.info("[middleware] Consultando tecnologías")

        try:
            return self._broker_client.get_tecnologias()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudieron obtener tecnologías: {exc}") from exc

    def get_proyecto_tecnologia(
        self, project_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Obtiene la tecnología asignada a un proyecto."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Consultando tecnología de proyecto %s", project_id
        )

        try:
            return self._broker_client.get_proyecto_tecnologia(project_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo obtener tecnología: {exc}"
            ) from exc

    def asignar_tecnologia(
        self, project_id: int, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Asigna una tecnología a un proyecto (primera asignación)."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Asignando tecnología a proyecto %s user_id=%s",
            project_id,
            session.user_id,
        )

        try:
            return self._broker_client.asignar_tecnologia(project_id, payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo asignar tecnología: {exc}") from exc

    def actualizar_tecnologia(
        self, project_id: int, payload: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Actualiza la tecnología de un proyecto (solo Backoffice)."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Actualizando tecnología de proyecto %s user_id=%s",
            project_id,
            session.user_id,
        )

        try:
            return self._broker_client.actualizar_tecnologia(project_id, payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar tecnología: {exc}"
            ) from exc

    def get_tecnologias_asignadas_org(
        self, org_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Obtiene todas las tecnologías asignadas a proyectos de una organización."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Consultando tecnologías asignadas para organización %s user_id=%s",
            org_id,
            session.user_id,
        )

        try:
            return self._broker_client.get_tecnologias_asignadas_org(org_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudieron obtener tecnologías asignadas: {exc}"
            ) from exc

    # ========================================================================
    # Gestión de Versiones de Proyectos
    # ========================================================================

    def get_project_versions(
        self, project_id: int, org_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Obtiene todas las versiones de un proyecto."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Consultando versiones proyecto=%s org=%s user_id=%s",
            project_id,
            org_id,
            session.user_id,
        )

        try:
            return self._broker_client.get_project_versions(project_id, org_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudieron obtener versiones del proyecto: {exc}"
            ) from exc

    def create_project_version(
        self, project_id: int, org_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Crea una nueva versión para un proyecto."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Creando versión proyecto=%s org=%s user_id=%s",
            project_id,
            org_id,
            session.user_id,
        )

        try:
            return self._broker_client.create_project_version(project_id, org_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo crear versión para el proyecto: {exc}"
            ) from exc

    # ===================================================================
    # GESTIÓN DE ESTADOS DE VERSIÓN
    # ===================================================================

    def get_version_state(
        self, project_id: int, version_id: int, org_id: int, session: SessionContext
    ) -> dict[str, Any]:
        """Obtiene el estado actual de una versión."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Consultando estado versión=%s proyecto=%s org=%s user_id=%s",
            version_id,
            project_id,
            org_id,
            session.user_id,
        )

        try:
            return self._broker_client.get_version_state(project_id, version_id, org_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo obtener estado de versión: {exc}"
            ) from exc

    def update_version_state(
        self,
        project_id: int,
        version_id: int,
        org_id: int,
        update_data: dict[str, Any],
        session: SessionContext,
    ) -> dict[str, Any]:
        """Actualiza el estado de una versión."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Actualizando estado versión=%s proyecto=%s user_id=%s",
            version_id,
            project_id,
            session.user_id,
        )

        # Agregar user_id al payload (requerido por el broker)
        payload = {**update_data, "user_id": session.user_id}

        try:
            return self._broker_client.update_version_state(
                project_id, version_id, org_id, payload
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar estado de versión: {exc}"
            ) from exc

    def get_version_events(
        self,
        project_id: int,
        version_id: int,
        org_id: int,
        session: SessionContext,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Obtiene el historial de eventos de una versión."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Consultando eventos versión=%s proyecto=%s user_id=%s",
            version_id,
            project_id,
            session.user_id,
        )

        try:
            return self._broker_client.get_version_events(
                project_id, version_id, org_id, limit
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudieron obtener eventos de versión: {exc}"
            ) from exc

    def create_version_full(
        self, project_id: int, request_data: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Crea una versión completa (DB + fmanagement)."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Creando versión completa proyecto=%s org=%s user_id=%s",
            project_id,
            request_data.get("id_organizacion"),
            session.user_id,
        )

        try:
            backend_response = self._broker_client.create_version_full(project_id, request_data)

            # Transformar respuesta del backend al formato esperado por el middleware
            return {
                "success": backend_response.get("success", False),
                "version": backend_response.get("version"),
                "state": backend_response.get("state"),
                "mensaje": backend_response.get("message"),  # Transformar 'message' a 'mensaje'
            }
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo crear versión completa: {exc}"
            ) from exc

    # ===================================================================
    # INTEGRACIÓN CON FMANAGEMENT
    # ===================================================================

    def fmanagement_list(
        self, request_data: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Lista estructura de archivos vía fmanagement."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Listando fmanagement org=%s prj=%s version=%s user_id=%s",
            request_data.get("org_folder"),
            request_data.get("prj_folder"),
            request_data.get("version_folder"),
            session.user_id,
        )

        # Agregar user_id e identity_type_id desde la sesión
        request_data["user_id"] = session.user_id
        request_data["identity_type_id"] = session.identity_type_id

        try:
            return self._broker_client.fmanagement_list(request_data)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo listar estructura fmanagement: {exc}"
            ) from exc

    def fmanagement_operation(
        self, request_data: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Ejecuta una operación genérica en fmanagement."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Operación fmanagement: %s user_id=%s",
            request_data.get("operation"),
            session.user_id,
        )

        try:
            return self._broker_client.fmanagement_operation(request_data)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo ejecutar operación fmanagement: {exc}"
            ) from exc

    def fmanagement_download(
        self, request_data: dict[str, Any], session: SessionContext
    ) -> bytes:
        """Descarga un archivo vía fmanagement."""
        self._configure_broker_security(session)
        self._logger.info("[middleware] Descargando archivo fmanagement user_id=%s", session.user_id)
        try:
            return self._broker_client.fmanagement_download(request_data)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"Error descargando archivo: {exc}") from exc

    def fmanagement_diff(
        self, request_data: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Compara versiones vía fmanagement."""
        self._configure_broker_security(session)
        self._logger.info("[middleware] Comparando versiones fmanagement user_id=%s", session.user_id)
        try:
            return self._broker_client.fmanagement_diff(request_data)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"Error comparando versiones: {exc}") from exc

    def fmanagement_transfer(
        self, request_data: dict[str, Any], session: SessionContext
    ) -> dict[str, Any]:
        """Transfiere versiones vía fmanagement."""
        self._configure_broker_security(session)
        self._logger.info("[middleware] Transfiriendo versión fmanagement user_id=%s", session.user_id)
        try:
            return self._broker_client.fmanagement_transfer(request_data)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"Error transfiriendo versión: {exc}") from exc

    # ========================================================================
    # ASSIGNMENTS MANAGER - Gestor de asignaciones
    # ========================================================================

    def list_organizations(self, session: SessionContext) -> list[dict[str, Any]]:
        """Lista todas las organizaciones."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.list_organizations()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo obtener organizaciones") from exc

    def get_accessible_organizations(
        self, user_id: int, identity_type_id: int, session: SessionContext
    ) -> list[dict[str, Any]]:
        """Returns organizations accessible to a user."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.get_accessible_organizations(
                user_id, identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudo obtener organizaciones accesibles"
            ) from exc

    def list_roles(self, session: SessionContext) -> list[dict[str, Any]]:
        """Lista todos los roles."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.list_roles()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo obtener roles") from exc

    def get_internal_users(self, session: SessionContext) -> list[dict[str, Any]]:
        """Gets internal users."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.get_internal_users()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo obtener usuarios internos") from exc

    def get_organization_assignments(
        self, organization_id: int, session: SessionContext
    ) -> list[dict[str, Any]]:
        """Gets organization assignments."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.get_organization_assignments(
                organization_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo obtener asignaciones") from exc

    def create_organization_assignment(
        self,
        user_id: int,
        organization_id: int,
        role_id: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Creates organization assignment."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.create_organization_assignment(
                user_id, organization_id, role_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo crear asignación") from exc

    def update_organization_assignment(
        self,
        assignment_id: int,
        active: bool,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Updates organization assignment."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.update_organization_assignment(
                assignment_id, active, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo actualizar asignación") from exc

    def delete_organization_assignment(
        self,
        assignment_id: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Deletes organization assignment."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.delete_organization_assignment(
                assignment_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo eliminar asignación") from exc

    def validate_org_prerequisite(
        self,
        user_id: int,
        organization_id: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Validates org prerequisite."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.validate_org_prerequisite(
                user_id, organization_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo validar prerequisito") from exc

    def get_project_assignments(
        self, project_id: int, session: SessionContext
    ) -> list[dict[str, Any]]:
        """Gets project assignments."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.get_project_assignments(
                project_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo obtener asignaciones de proyecto") from exc

    def create_project_assignment(
        self,
        user_id: int,
        organization_id: int,
        project_id: int,
        role_id: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Creates project assignment."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.create_project_assignment(
                user_id, organization_id, project_id, role_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo crear asignación de proyecto: {exc}") from exc

    def update_project_assignment(
        self,
        assignment_id: int,
        active: bool,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Updates project assignment."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.update_project_assignment(
                assignment_id, active, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo actualizar asignación de proyecto") from exc

    def delete_project_assignment(
        self,
        assignment_id: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Deletes project assignment."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.delete_project_assignment(
                assignment_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo eliminar asignación de proyecto") from exc

    # ========================================================================
    # Métodos de Prompts
    # ========================================================================

    def get_prompts(
        self,
        category: str,
        session: SessionContext,
    ) -> list[dict[str, Any]]:
        """Gets all prompts for a category."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.get_prompts(
                category, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo obtener prompts de categoría {category}"
            ) from exc

    def get_prompt(
        self,
        category: str,
        id_prompt: int,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Gets a specific prompt by ID."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.get_prompt(
                category, id_prompt, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo obtener prompt {id_prompt}"
            ) from exc

    def create_prompt(
        self,
        category: str,
        payload: dict,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Creates a new prompt."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.create_prompt(
                category, payload, session.user_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError("No se pudo crear prompt") from exc

    def update_prompt(
        self,
        category: str,
        id_prompt: int,
        payload: dict,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Updates an existing prompt."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.update_prompt(
                category, id_prompt, payload, session.user_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar prompt {id_prompt}"
            ) from exc

    def toggle_prompt(
        self,
        category: str,
        id_prompt: int,
        payload: dict,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Toggles prompt active status."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.toggle_prompt(
                category, id_prompt, payload, session.user_id, session.identity_type_id
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo cambiar estado del prompt {id_prompt}"
            ) from exc

    # ========================================================================
    # Project Version State - Phase Updates
    # ========================================================================

    def update_proposal_phase(
        self,
        state_id: int,
        payload: Any,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Updates proposal phase."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.update_proposal_phase(
                state_id,
                payload.aceptacion_cliente,
                payload.aceptacion_interna,
                session.user_id,
                session.identity_type_id,
                revision_interna=getattr(payload, 'revision_interna', None),
                propuesta_mejoras=getattr(payload, 'propuesta_mejoras', None),
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar fase de propuesta: {state_id}"
            ) from exc

    def update_training_phase(
        self,
        state_id: int,
        payload: Any,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Updates training phase."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.update_training_phase(
                state_id,
                payload.completado,
                session.user_id,
                session.identity_type_id,
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar fase de entrenamiento: {state_id}"
            ) from exc

    def update_evaluation_phase(
        self,
        state_id: int,
        payload: Any,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Updates evaluation phase."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.update_evaluation_phase(
                state_id,
                payload.evaluacion,
                payload.reentrenamiento,
                payload.optimizacion,
                payload.calidad_aprobada,
                session.user_id,
                session.identity_type_id,
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar fase de evaluación: {state_id}"
            ) from exc

    def update_generation_phase(
        self,
        state_id: int,
        payload: Any,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Updates generation phase."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.update_generation_phase(
                state_id,
                getattr(payload, 'generacion_completada', None),
                session.user_id,
                session.identity_type_id,
                generacion_solicitada=getattr(payload, 'generacion_solicitada', None),
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar fase de generación: {state_id}"
            ) from exc

    def update_notification_phase(
        self,
        state_id: int,
        payload: Any,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Updates notification phase."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.update_notification_phase(
                state_id,
                payload.notificacion_enviada,
                session.user_id,
                session.identity_type_id,
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar fase de notificación: {state_id}"
            ) from exc

    def get_pending_training_versions(
        self,
        session: SessionContext,
    ) -> dict[str, Any]:
        """Obtiene versiones con entrenamiento inicial solicitado.

        Flujo: Middleware → Broker → Backend Core → MariaDB
        """
        self._configure_broker_security(session)
        self._logger.info(
            "[middleware] Consultando versiones pendientes de entrenamiento user_id=%s",
            session.user_id,
        )
        try:
            return self._broker_client.get_pending_training_versions()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                "No se pudieron obtener versiones pendientes de entrenamiento"
            ) from exc

    def update_training_progress(
        self,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Envía notificación de progreso al broker."""
        try:
            return self._broker_client.update_training_progress(payload)
        except BrokerCommunicationError as exc:
            raise BusinessRuleError(
                f"Error actualizando progreso de entrenamiento: {str(exc)}"
            ) from exc

    # ========================================================================
    # MODEL DOWNLOADS - Descargas de modelos con OTP
    # ========================================================================

    def list_available_models(
        self,
        session: SessionContext,
        organization_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Lista modelos disponibles para descarga.

        Delega al Backend Core via Broker para escanear el filesystem.

        Args:
            session: Contexto de sesión del usuario
            organization_id: ID de organización (None = todas para admin global)

        Returns:
            Lista de modelos con información de org/proyecto/versión/archivo
        """
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Listando paquetes de modelos org=%s user_id=%s",
            organization_id, session.user_id,
        )

        try:
            result = self._broker_client.list_model_packages(organization_id)
            return result.get("models", [])
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudieron obtener paquetes de modelos: {exc}"
            ) from exc

    def download_model_package(
        self,
        session: SessionContext,
        organization_id: int,
        project_id: int,
        version_id: int,
        filename: str,
    ) -> bytes:
        """Descarga un paquete ZIP de modelo via broker → backend core."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Descargando modelo org=%s prj=%s ver=%s file=%s user=%s",
            organization_id, project_id, version_id, filename, session.user_id,
        )

        try:
            return self._broker_client.download_model_package(
                organization_id, project_id, version_id, filename
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error descargando modelo: {exc}"
            ) from exc

    def list_laim_product(
        self,
        session: SessionContext | None,
        edition: str,
        artifact_type: str,
        platform: str,
        plugin_name: str = "",
    ) -> dict[str, Any]:
        """Lista versiones publicadas de un artefacto laim_product via broker → backend core.

        community_edition es pública (session=None es válido — p.ej. el
        script de instalación resolviendo la última versión desde una
        terminal sin login); advance requiere sesión (ver
        _require_session_for_advance en apife.py, que ya rechazó el caso
        contrario antes de llegar aquí).
        """
        if session is not None:
            self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Listando laim_product edition=%s artifact_type=%s platform=%s user=%s",
            edition, artifact_type, platform, session.user_id if session else "anonymous",
        )

        try:
            return self._broker_client.list_laim_product(edition, artifact_type, platform, plugin_name)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo listar laim_product: {exc}"
            ) from exc

    def check_last_version(
        self,
        session: SessionContext | None,
        edition: str,
        platform: str,
        current_version: str,
        plugin_name: str = "",
        artifact: str = "",
    ) -> dict[str, Any]:
        """Compara current_version contra el último parche publicado.

        Pública para community_edition (session=None — un `laim` instalado
        que comprueba actualizaciones no tiene sesión de portal); ver
        list_laim_product.
        """
        if session is not None:
            self._configure_broker_security(session)

        self._logger.info(
            "[middleware] check_last_version edition=%s platform=%s current_version=%s user=%s",
            edition, platform, current_version, session.user_id if session else "anonymous",
        )

        try:
            return self._broker_client.check_last_version(edition, platform, current_version, plugin_name, artifact)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo comprobar la última versión: {exc}"
            ) from exc

    def download_laim_product(
        self,
        session: SessionContext | None,
        edition: str,
        artifact_type: str,
        platform: str,
        version: str,
        filename: str,
        plugin_name: str = "",
        source: str = "",
    ) -> tuple[bytes, str | None]:
        """Descarga un artefacto laim_product via broker → backend core.
        `source=qa`: el árbol de QA (laim_maintenance § 20); solo esa marca viaja.

        community_edition es pública (session=None); ver list_laim_product.
        Devuelve (contenido, sha256) — sha256 puede ser None (best-effort,
        ver apicore.py § LAIM PRODUCT).
        """
        if session is not None:
            self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Descargando laim_product edition=%s platform=%s version=%s file=%s user=%s",
            edition, platform, version, filename, session.user_id if session else "anonymous",
        )

        try:
            return self._broker_client.download_laim_product(
                edition, artifact_type, platform, version, filename, plugin_name, source
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error descargando laim_product: {exc}"
            ) from exc

    def download_laim_product_notes(
        self,
        session: SessionContext | None,
        edition: str,
        version: str,
        source: str = "",
    ) -> tuple[bytes, str | None]:
        """Descarga las "Notas del parche" via broker → backend core.

        community_edition es pública (session=None); ver list_laim_product.
        Devuelve (contenido, sha256) — sha256 puede ser None (best-effort,
        ver apicore.py § LAIM PRODUCT).
        """
        if session is not None:
            self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Descargando notas de parche edition=%s version=%s user=%s",
            edition, version, session.user_id if session else "anonymous",
        )

        try:
            return self._broker_client.download_laim_product_notes(edition, version, source)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"Error descargando notas de parche: {exc}"
            ) from exc

    def build_laim_install_script(self, edition: str, platform: str) -> str | None:
        """Genera el script `curl -fsSL <url> | bash` de instalación de laim.

        Resuelve la última versión publicada (público, sin sesión — ver
        list_laim_product) y arma un script de shell que descarga el
        artefacto vía /laim/product/download (también público para
        community_edition) y lo instala con el gestor de paquetes nativo
        de cada plataforma. None si no hay ninguna versión publicada
        todavía (el caller responde 404 y `curl -f` no ejecuta nada).
        """
        listing = self.list_laim_product(None, edition, "installer", platform)
        latest = listing.get("latest")
        if not latest:
            return None
        version, _, filename = str(latest).partition("/")
        if not version or not filename:
            return None

        download_url = self._laim_product_public_base_url() + (
            f"/laim/product/download?edition={edition}&artifact_type=installer"
            f"&platform={platform}&version={version}&filename={filename}"
            f"&source=install-script"
        )
        return _laim_install_script_body(platform, download_url, filename)

    def _laim_product_public_base_url(self) -> str:
        """URL pública del propio middleware, tal y como la alcanzaría un
        `curl` ejecutado en la máquina de un usuario — nunca el hostname
        interno de docker-compose (p.ej. service_frontend:8007), que no
        resuelve fuera de la red del entorno."""
        env_settings = _load_env_settings_module("middleware_env_settings")
        public_base = env_settings.get_env_value("laimweb_api_url", "").strip().rstrip("/")
        if public_base.startswith("https://") or public_base.startswith("http://"):
            return public_base
        return env_settings.get_env_value(
            "middleware_base_url", "http://localhost:8007"
        ).strip().rstrip("/")

    def request_model_download_otp(
        self,
        session: SessionContext,
        organization_id: int,
        project_id: int,
        version_id: int,
    ) -> dict[str, str]:
        """Solicita OTP para descarga de modelo.

        Args:
            session: Contexto de sesión del usuario
            organization_id: ID de organización
            project_id: ID de proyecto
            version_id: ID de versión

        Returns:
            Dict con 'otp' y 'phone_number'
        """
        # Cargar usuario desde el archivo
        users_path = self._get_users_file_path()
        users = self._load_users(users_path)

        user_record = next(
            (entry for entry in users if entry.user_id == session.user_id), None
        )

        if user_record is None:
            raise BusinessRuleError(MSG_USER_NOT_FOUND)

        if not user_record.active or user_record.blocked:
            raise BusinessRuleError(MSG_USER_BLOCKED_OR_INACTIVE)

        # Usuario exento de OTP: saltar envío de SMS
        if self._is_otp_exempt(user_record.user_name):
            return {"otp_exempt": True, "phone_masked": "N/A"}

        # Verificar que tiene teléfono
        if not user_record.user_mobile:
            raise BusinessRuleError("No hay teléfono asociado al usuario")

        # Obtener OTP actual del usuario
        user_otp = str(user_record.user_otp)
        if len(user_otp) != 4 or not user_otp.isdigit():
            raise BusinessRuleError("OTP del usuario inválido")

        phone_number = str(user_record.user_mobile).strip()

        # Enmascarar teléfono para UI (ej: "***456")
        phone_masked = "***" + phone_number[-3:] if len(phone_number) >= 3 else "***"

        self._logger.info(
            "OTP solicitado para descarga modelo: user_id=%s org_id=%s prj_id=%s ver_id=%s phone=%s",
            session.user_id, organization_id, project_id, version_id, phone_masked,
        )

        return {
            "otp": user_otp,
            "phone_number": phone_number,
            "phone_masked": phone_masked,
        }

    def validate_model_download_otp(
        self,
        session: SessionContext,
        organization_id: int,
        project_id: int,
        version_id: int,
        otp: str,
    ) -> dict[str, Any]:
        """Valida OTP y genera token de descarga.

        Args:
            session: Contexto de sesión del usuario
            organization_id: ID de organización
            project_id: ID de proyecto
            version_id: ID de versión
            otp: Código OTP a validar

        Returns:
            Dict con 'token', 'expires_in', 'expires_at'
        """
        # Cargar usuario desde el archivo
        users_path = self._get_users_file_path()
        users = self._load_users(users_path)

        user_record = next(
            (entry for entry in users if entry.user_id == session.user_id), None
        )

        if user_record is None:
            raise BusinessRuleError(MSG_USER_NOT_FOUND)

        if not user_record.active or user_record.blocked:
            raise BusinessRuleError(MSG_USER_BLOCKED_OR_INACTIVE)

        # Validar OTP (saltar para usuarios exentos)
        if not self._is_otp_exempt(user_record.user_name):
            if not _otp_codes_match(user_record.user_otp, otp):
                self._logger.warning(
                    "OTP inválido para descarga modelo: user_id=%s stored_len=%s got_len=%s",
                    session.user_id,
                    len(_normalize_otp_code(user_record.user_otp)),
                    len(_normalize_otp_code(otp)),
                )
                raise BusinessRuleError(MSG_INVALID_OTP)

        # Generar token de descarga
        # Usar "internal" como relative_path para indicar almacenamiento interno
        token_data = self.generate_file_operation_token(
            session=session,
            project_id=project_id,
            version_id=version_id,
            operation="download_model",  # Operación especial para modelos
            relative_path="internal",  # Indica almacenamiento interno
            ttl_seconds=600,  # 10 minutos para descarga
        )

        # Rotar OTP del usuario (como en login)
        new_otp = self._rotate_otp(user_record)
        self._store_users(users_path, users)

        self._logger.info(
            "OTP validado y rotado para descarga modelo: user_id=%s org_id=%s new_otp=%s",
            session.user_id, organization_id, new_otp
        )

        return token_data

    # ========================================================================
    # INFORMES
    # ========================================================================

    def list_informe_files(
        self, org_id: int, project_id: int, version_id: int, session: "SessionContext"
    ) -> dict[str, Any]:
        """Lista archivos markdown de informes para una versión."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Listando informes org=%s project=%s version=%s user_id=%s",
            org_id, project_id, version_id, session.user_id,
        )

        try:
            return self._broker_client.list_informe_files(org_id, project_id, version_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudieron obtener informes: {exc}"
            ) from exc

    def get_informe_content(
        self, org_id: int, project_id: int, version_id: int,
        display_name: str, session: "SessionContext"
    ) -> dict[str, Any]:
        """Obtiene el contenido de un archivo markdown de informe."""
        self._configure_broker_security(session)

        self._logger.info(
            "[middleware] Obteniendo informe org=%s project=%s version=%s file=%s user_id=%s",
            org_id, project_id, version_id, display_name, session.user_id,
        )

        try:
            return self._broker_client.get_informe_content(
                org_id, project_id, version_id, display_name
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo obtener informe: {exc}"
            ) from exc

    # ========================================================================
    # JOB TEMPLATES
    # ========================================================================

    def get_job_template_catalogs(self, session: "SessionContext") -> dict[str, Any]:
        """Obtiene catálogos de job templates."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.get_job_template_catalogs()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudieron obtener catálogos de job templates: {exc}"
            ) from exc

    def get_job_templates(self, session: "SessionContext") -> list[dict[str, Any]]:
        """Lista plantillas de jobs."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.get_job_templates()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudieron obtener plantillas de jobs: {exc}"
            ) from exc

    def save_job_template(
        self, data: dict[str, Any], session: "SessionContext"
    ) -> dict[str, Any]:
        """Crea o actualiza una plantilla de job."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.save_job_template(data)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo guardar plantilla de job: {exc}"
            ) from exc

    def toggle_job_template(
        self, template_id: int, session: "SessionContext"
    ) -> dict[str, Any]:
        """Activa o desactiva una plantilla de job."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.toggle_job_template(template_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo cambiar estado de plantilla: {exc}"
            ) from exc

    # ========================================================================
    # JOBS
    # ========================================================================

    def get_jobs(
        self,
        org_id: int,
        project_id: int,
        version_id: int,
        tipo_clave: str | None,
        session: "SessionContext",
    ) -> list[dict[str, Any]]:
        """Lista jobs filtrados por org/proyecto/versión."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.get_jobs(org_id, project_id, version_id, tipo_clave)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudieron obtener jobs: {exc}") from exc

    def create_job(
        self, data: dict[str, Any], session: "SessionContext"
    ) -> dict[str, Any]:
        """Crea un nuevo job."""
        self._configure_broker_security(session)
        try:
            return self._broker_client.create_job(data)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo crear job: {exc}") from exc

    # ========================================================================
    # LAIM AUTH
    # ========================================================================

    def laim_login(
        self,
        payload: dict[str, Any],
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        """Autentica usuario LAIM via broker → backend core."""
        extra_headers: dict[str, str] = {}
        if ip_address:
            extra_headers["X-Forwarded-For"] = ip_address
        if user_agent:
            extra_headers["User-Agent"] = user_agent
        try:
            return self._broker_client.laim_login(payload, extra_headers=extra_headers)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(_laim_login_user_message(str(exc))) from exc

    def laim_register(
        self,
        payload: dict[str, Any],
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        """Registro público LAIM."""
        extra_headers: dict[str, str] = {}
        if ip_address:
            extra_headers["X-Forwarded-For"] = ip_address
        if user_agent:
            extra_headers["User-Agent"] = user_agent
        try:
            return self._broker_client.laim_register(payload, extra_headers=extra_headers)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo registrar usuario LAIM: {exc}") from exc

    def laim_logout(self, session_token: str) -> dict[str, Any]:
        """Cierra sesión LAIM."""
        self._broker_client.set_security_context(session_token=session_token)
        try:
            return self._broker_client.laim_logout()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo cerrar sesión LAIM: {exc}") from exc

    def laim_account_deactivate(
        self,
        payload: dict[str, Any],
        authorization: str,
        session_token: str,
    ) -> dict[str, Any]:
        """Baja lógica de la cuenta de la sesión via broker → backend core."""
        self._broker_client.set_security_context(
            authorization=authorization, session_token=session_token
        )
        try:
            return self._broker_client.laim_account_deactivate(payload)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo dar de baja la cuenta LAIM: {exc}") from exc

    def laim_refresh_token(self, session_token: str) -> dict[str, Any]:
        """Renueva tokens LAIM."""
        self._broker_client.set_security_context(session_token=session_token)
        try:
            return self._broker_client.laim_refresh_token()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo renovar sesión LAIM: {exc}") from exc

    def laim_session_permissions(self, identity_type_id: int) -> dict[str, Any]:
        """Obtiene permisos LAIM para un rol."""
        try:
            return self._broker_client.laim_session_permissions(identity_type_id)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudieron obtener permisos LAIM: {exc}") from exc

    def laim_status(self) -> dict[str, Any]:
        """Estado del subsistema LAIM."""
        try:
            return self._broker_client.laim_status()
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo consultar estado LAIM: {exc}") from exc

    def laim_captcha_health(self) -> dict[str, str]:
        """Estado de Cap; ``unknown`` si el broker no contesta.

        El formulario de alta no se bloquea por un fallo de esta consulta.
        """
        try:
            payload = self._broker_client.laim_captcha_health()
        except BrokerBackendCommunicationError:
            return {"status": "unknown"}
        status_value = str((payload or {}).get("status") or "unknown")
        if status_value not in ("ok", "down", "unknown", "off"):
            status_value = "unknown"
        return {"status": status_value}

    def laim_mail_send(
        self,
        to: str,
        subject: str,
        body: str,
    ) -> dict[str, Any]:
        """Envía correo desde soporte@laim.app por Gmail API (sin broker)."""
        shared = Path(__file__).resolve().parents[3] / "src/2_shared_application"
        if str(shared) not in sys.path:
            sys.path.insert(0, str(shared))
        from mail_gateway import (  # noqa: WPS433 — paquete 2_ no importable
            MailGatewayError,
            MailGatewayNotReady,
            send_support_mail,
        )

        try:
            result = send_support_mail(to=to, subject=subject, body=body)
        except MailGatewayNotReady as exc:
            raise BusinessRuleError(f"Mail Gateway no listo: {exc}") from exc
        except MailGatewayError as exc:
            raise BusinessRuleError(f"No se pudo enviar el correo: {exc}") from exc
        return {"success": True, "id": result.id}

    def laim_password_reset_request(
        self,
        payload: dict[str, Any],
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        """Solicita token de recuperación via broker → core."""
        extra_headers: dict[str, str] = {}
        if ip_address:
            extra_headers["X-Forwarded-For"] = ip_address
        if user_agent:
            extra_headers["User-Agent"] = user_agent
        try:
            return self._broker_client.laim_password_reset_request(
                payload, extra_headers=extra_headers
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo solicitar la recuperación: {exc}"
            ) from exc

    def laim_password_reset_status(self, token: str) -> dict[str, Any]:
        """Consulta validez del token de recuperación."""
        try:
            return self._broker_client.laim_password_reset_status(token)
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo consultar el enlace de recuperación: {exc}"
            ) from exc

    def laim_password_reset_confirm(
        self,
        payload: dict[str, Any],
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        """Confirma el cambio de contraseña via broker → core."""
        extra_headers: dict[str, str] = {}
        if ip_address:
            extra_headers["X-Forwarded-For"] = ip_address
        if user_agent:
            extra_headers["User-Agent"] = user_agent
        try:
            return self._broker_client.laim_password_reset_confirm(
                payload, extra_headers=extra_headers
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo actualizar la contraseña: {exc}"
            ) from exc

    def laim_create_contact_message(
        self,
        payload: dict[str, Any],
        authorization: str = "",
        session_token: str = "",
        ip_address: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        """Registra mensaje de contacto LAIM via broker → backend core."""
        extra_headers: dict[str, str] = {}
        if ip_address:
            extra_headers["X-Forwarded-For"] = ip_address
        if user_agent:
            extra_headers["User-Agent"] = user_agent
        self._broker_client.set_security_context(
            authorization=authorization or None,
            session_token=session_token or None,
        )
        try:
            return self._broker_client.laim_create_contact_message(
                payload,
                extra_headers=extra_headers or None,
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo registrar el mensaje de contacto: {exc}"
            ) from exc

    def laim_support_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        authorization: str = "",
        caller: str = "",
        client_app: str = "",
    ) -> dict[str, Any]:
        """Proxy del canal interno de soporte via broker → backend core."""
        extra_headers: dict[str, str] = {}
        if caller:
            extra_headers["X-Laim-Caller"] = caller
        if client_app:
            extra_headers["X-Client-App"] = client_app
        self._broker_client.set_security_context(
            authorization=authorization or None,
            session_token=None,
        )
        if client_app:
            self._broker_client.set_client_app(client_app)
        try:
            return self._broker_client.laim_support_request(
                method, path, payload=payload, extra_headers=extra_headers or None
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo completar la operación de soporte: {exc}") from exc

    def laim_auditoria_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        authorization: str = "",
        session_token: str = "",
    ) -> dict[str, Any]:
        """Proxy de auditoría del portal via broker → backend core."""
        self._broker_client.set_security_context(
            authorization=authorization or None,
            session_token=session_token or None,
        )
        try:
            return self._broker_client.laim_auditoria_request(
                method, path, payload=payload
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo completar la operación de auditoría: {exc}"
            ) from exc

    def record_laim_auditoria_instalador(
        self,
        payload: dict[str, Any],
        authorization: str = "",
        session_token: str = "",
    ) -> None:
        """Best-effort: un fallo de auditoría no tumba la descarga ni el script."""
        try:
            self.laim_auditoria_request(
                "POST",
                "/laim/auditoria/instaladores",
                payload=payload,
                authorization=authorization,
                session_token=session_token,
            )
        except Exception as exc:
            self._logger.warning("auditoría instalador no persistida: %s", exc)

    def laim_tickets_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        authorization: str = "",
        session_token: str = "",
    ) -> dict[str, Any]:
        """Proxy de tickets de usuario via broker → backend core."""
        self._broker_client.set_security_context(
            authorization=authorization or None,
            session_token=session_token or None,
        )
        try:
            return self._broker_client.laim_tickets_request(
                method, path, payload=payload
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo completar la operación de tickets: {exc}"
            ) from exc

    def laim_installations_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        query_string: str = "",
        authorization: str = "",
        session_token: str = "",
    ) -> dict[str, Any]:
        """Proxy de registro de instalaciones via broker → backend core."""
        self._broker_client.set_security_context(
            authorization=authorization or None,
            session_token=session_token or None,
        )
        try:
            return self._broker_client.laim_installations_request(
                method, path, payload=payload, query_string=query_string
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(
                f"No se pudo completar el registro de instalaciones: {exc}"
            ) from exc

    def laim_forum_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        query_string: str = "",
        authorization: str = "",
        session_token: str = "",
        ip_address: str = "",
        user_agent: str = "",
        timeout: float = 90.0,
    ) -> dict[str, Any]:
        """Proxy transparente del foro LAIM via broker → backend core."""
        extra_headers: dict[str, str] = {}
        if ip_address:
            extra_headers["X-Forwarded-For"] = ip_address
        if user_agent:
            extra_headers["User-Agent"] = user_agent
        self._broker_client.set_security_context(
            authorization=authorization or None,
            session_token=session_token or None,
        )
        try:
            return self._broker_client.laim_forum_request(
                method=method,
                path=path,
                payload=payload,
                query_string=query_string,
                extra_headers=extra_headers or None,
                timeout=timeout,
            )
        except BrokerBackendCommunicationError as exc:
            raise BusinessRuleError(f"No se pudo procesar petición del foro: {exc}") from exc
