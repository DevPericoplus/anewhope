"""Estado de sesión compartido para LAIM Web con prefijo Redis ``laim:``.

Usa la misma infraestructura Redis que frontend/backoffice pero aísla las claves
de tokens para evitar colisiones entre aplicaciones.

Robustez (2026-12-07): un único ``ConnectionPool`` por proceso, reintentos
50/200/500 ms ante ``ConnectionError``/``TimeoutError`` y una lectura que
falla **nunca** se interpreta como «no hay sesión» (``LaimRedisUnavailable``).
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any


def _load_shared_session_state_class():
    """Carga SharedSessionState sin importar paquetes numéricos."""
    shared_state_path = (
        Path(__file__).resolve().parent / "shared_session_state.py"
    )
    spec = importlib.util.spec_from_file_location(
        "shared_session_state_laim", shared_state_path
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["shared_session_state_laim"] = module
    spec.loader.exec_module(module)
    return module.SharedSessionState


SharedSessionState = _load_shared_session_state_class()

LAIM_REDIS_KEY_PREFIX = "laim:session_tokens:"
LAIM_SESSION_TOKENS_TTL = 2700

# Reintentos ante caídas puntuales de Redis: 50, 200 y 500 ms.
REDIS_RETRY_DELAYS: tuple[float, ...] = (0.05, 0.2, 0.5)

_POOL: Any = None
_POOL_LOCK = threading.Lock()
# Solo tests: cliente en memoria que sustituye al pool.
_TEST_CLIENT: Any = None
_retry_sleep = time.sleep


class LaimRedisUnavailable(RuntimeError):
    """Redis no respondió tras los reintentos (no es «sesión inexistente»)."""


def _redis_settings() -> dict[str, Any]:
    """Configuración Redis (la misma que rxconfig.py)."""
    try:
        env_settings_path = (
            Path(__file__).resolve().parent.parent / "config" / "env_settings.py"
        )
        spec = importlib.util.spec_from_file_location(
            "env_settings_laim_redis", env_settings_path
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return {
            "host": module.get_env_value("redis_host", "localhost"),
            "port": int(module.get_env_value("redis_port", "6379")),
            "password": module.get_protected_value("redis_password", None),
            "db": int(module.get_env_value("redis_db", "0")),
        }
    except Exception as exc:  # noqa: BLE001
        print(f"[LAIM REDIS] Configuración no disponible ({exc}); uso localhost")
        return {"host": "localhost", "port": 6379, "password": None, "db": 0}


def get_laim_redis() -> Any:
    """Cliente Redis sobre un ``ConnectionPool`` único por proceso."""
    global _POOL
    if _TEST_CLIENT is not None:
        return _TEST_CLIENT
    import redis

    if _POOL is None:
        with _POOL_LOCK:
            if _POOL is None:
                cfg = _redis_settings()
                params: dict[str, Any] = {
                    "host": cfg["host"],
                    "port": cfg["port"],
                    "db": cfg["db"],
                    "decode_responses": True,
                    "socket_timeout": 5,
                    "socket_connect_timeout": 5,
                    "health_check_interval": 30,
                }
                if cfg["password"]:
                    params["username"] = "default"
                    params["password"] = cfg["password"]
                _POOL = redis.ConnectionPool(**params)
    return redis.Redis(connection_pool=_POOL)


def _is_retryable(exc: BaseException) -> bool:
    try:
        import redis
    except ImportError:  # pragma: no cover
        return False
    return isinstance(exc, (redis.ConnectionError, redis.TimeoutError))


def redis_call(operation: Callable[[Any], Any], what: str = "") -> Any:
    """Ejecuta ``operation(client)`` con reintentos 50/200/500 ms.

    Raises:
        LaimRedisUnavailable: si Redis no responde tras los reintentos.
    """
    attempts = len(REDIS_RETRY_DELAYS) + 1
    last: BaseException | None = None
    for attempt in range(attempts):
        try:
            return operation(get_laim_redis())
        except Exception as exc:  # noqa: BLE001
            if not _is_retryable(exc):
                raise
            last = exc
            if attempt < len(REDIS_RETRY_DELAYS):
                _retry_sleep(REDIS_RETRY_DELAYS[attempt])
    print(
        f"[LAIM REDIS] {what or 'operación'} sin respuesta tras {attempts} intentos: "
        f"{type(last).__name__}"
    )
    raise LaimRedisUnavailable(str(last))


def session_tokens_key(session_id: str) -> str:
    """Clave Redis con los tokens de una sesión LAIM."""
    return f"{LAIM_REDIS_KEY_PREFIX}{session_id}"


def read_session_tokens(session_id: str) -> dict[str, Any] | None:
    """Tokens guardados de la sesión, ``None`` si no existen.

    Raises:
        LaimRedisUnavailable: Redis caído (no significa «sin sesión»).
    """
    if not session_id:
        return None
    raw = redis_call(lambda c: c.get(session_tokens_key(session_id)), "get tokens")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_session_tokens(
    session_id: str, data: dict[str, Any], ttl: int = LAIM_SESSION_TOKENS_TTL
) -> None:
    """Guarda los tokens de la sesión (setex con reintentos)."""
    payload = json.dumps(data)
    redis_call(
        lambda c: c.setex(session_tokens_key(session_id), max(1, int(ttl)), payload),
        "setex tokens",
    )


def delete_session_tokens(session_id: str) -> None:
    """Borra los tokens de la sesión (logout)."""
    redis_call(lambda c: c.delete(session_tokens_key(session_id)), "delete tokens")


def unwrap_handler(attr: Any) -> Callable[..., Any]:
    """Función real de un método de estado (Reflex lo envuelve en EventHandler)."""
    return getattr(attr, "fn", attr)


def mask_token(value: str) -> str:
    """Primeros 8 caracteres de un token para los logs; nunca el token entero."""
    return str(value or "")[:8]


class LaimSharedSessionState(SharedSessionState):
    """Sesión LAIM Web sincronizada vía Redis con prefijo dedicado."""

    current_app: str = "laimweb"

    def _redis_tokens_key(self) -> str:
        """Clave Redis para tokens de la sesión LAIM."""
        return session_tokens_key(self.session_id)

    def load_user_data(
        self,
        user_id: int,
        organization_id: int,
        identity_type_id: int,
        user_name: str,
        user_email: str,
        user_mobile: str,
        access_token: str,
        session_token: str,
        permissions: dict[str, Any],
        access_expires_at: int = 0,
        session_expires_at: int = 0,
        session_id: str = "",
        persist: bool = True,
    ) -> None:
        """Carga datos de usuario tras login LAIM.

        ``persist=False`` no escribe en Redis (quien llama ya guardó los
        tokens fuera del lock del estado, p. ej. la reanudación).
        """
        self.user_id = user_id
        self.organization_id = organization_id
        self.identity_type_id = identity_type_id
        self.user_name = user_name
        self.user_email = user_email
        self.user_mobile = user_mobile
        self.is_logged_in = True
        self.is_active = True
        self.is_blocked = False

        self.access_token = access_token
        self.session_token = session_token
        self.access_token_expires_at = access_expires_at
        self.session_token_expires_at = session_expires_at

        self._load_permissions(permissions)

        self.session_id = session_id or session_token
        self.login_time = datetime.now().isoformat()
        self.last_activity = datetime.now().isoformat()
        self.current_app = "laimweb"

        if persist:
            self._save_tokens_to_redis()

    def clear_session(self) -> None:
        """Limpia sesión LAIM y elimina tokens en Redis."""
        session_id = self.session_id
        # ``clear_session`` es público y Reflex lo convierte en EventHandler:
        # ``super().clear_session()`` solo creaba un EventSpec y no limpiaba
        # nada. Se llama a la función real.
        unwrap_handler(SharedSessionState.clear_session)(self)
        self.current_app = "laimweb"
        if session_id:
            self._delete_tokens_from_redis(session_id)

    def _tokens_payload(self) -> dict[str, Any]:
        """Registro de tokens tal y como se guarda en Redis."""
        return {
            "access_token": self.access_token,
            "session_token": self.session_token,
            "access_expires_at": self.access_token_expires_at,
            "session_expires_at": self.session_token_expires_at,
            "updated_at": datetime.now().isoformat(),
            "user_id": self.user_id,
            "organization_id": self.organization_id,
        }

    def _save_tokens_to_redis(self) -> None:
        """Guarda tokens en Redis con prefijo ``laim:``."""
        if not self.session_id:
            return
        try:
            write_session_tokens(self.session_id, self._tokens_payload())
            print(f"[LAIM REDIS SYNC] Tokens guardados: {mask_token(self.session_id)}")
        except Exception as exc:  # noqa: BLE001
            print(f"[LAIM REDIS SYNC] Error al guardar tokens: {type(exc).__name__}")

    def _apply_tokens_record(self, tokens_data: dict[str, Any]) -> bool:
        """Adopta los tokens de Redis si son más recientes que los del estado."""
        redis_updated_at = str(tokens_data.get("updated_at", "") or "")
        current_updated_at = self.last_activity
        should_update = not current_updated_at or (redis_updated_at > current_updated_at)
        if not should_update:
            return False
        try:
            access_token = str(tokens_data["access_token"])
            session_token = str(tokens_data["session_token"])
            access_expires_at = int(tokens_data["access_expires_at"])
            session_expires_at = int(tokens_data["session_expires_at"])
        except (KeyError, TypeError, ValueError):
            return False
        self.access_token = access_token
        self.session_token = session_token
        self.access_token_expires_at = access_expires_at
        self.session_token_expires_at = session_expires_at
        self.last_activity = redis_updated_at
        print(f"[LAIM REDIS SYNC] Tokens actualizados: {mask_token(self.session_id)}")
        return True

    def _load_tokens_from_redis(self) -> bool:
        """Carga tokens desde Redis si hay una versión más reciente.

        Si Redis no responde el estado no cambia: una lectura fallida no
        es «sin sesión».
        """
        if not self.session_id:
            return False
        try:
            tokens_data = read_session_tokens(self.session_id)
        except Exception as exc:  # noqa: BLE001
            print(
                "[LAIM REDIS SYNC] Error al cargar tokens; se conserva la sesión: "
                f"{type(exc).__name__}"
            )
            return False
        if not tokens_data:
            return False
        return self._apply_tokens_record(tokens_data)

    def _delete_tokens_from_redis(self, session_id: str) -> None:
        """Elimina tokens LAIM de Redis al cerrar sesión."""
        try:
            delete_session_tokens(session_id)
            print(f"[LAIM REDIS SYNC] Tokens eliminados: {mask_token(session_id)}")
        except Exception as exc:  # noqa: BLE001
            print(f"[LAIM REDIS SYNC] Error al eliminar tokens: {type(exc).__name__}")
