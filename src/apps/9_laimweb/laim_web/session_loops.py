"""Control de los bucles de fondo de LAIM Web.

* **¿Sigue el cliente?** Reflex 0.8.25 guarda en Redis, por cada pestaña
  conectada, ``token_manager_socket_record_<client_token>``
  (``RedisTokenManager``). Si no hay registro durante
  ``CLIENT_GONE_GRACE_SECONDS`` el bucle termina (``client_gone``). Un
  registro que no se puede leer cuenta como presente: Redis caído no
  debe parar la renovación.
* **Latidos en vez de booleanos.** Un ``_token_renewal_running = True``
  guardado en el estado sobrevivía a un reinicio del worker y el bucle no
  volvía a arrancar. Ahora cada bucle escribe la hora de su última vuelta
  y ``on_page_load`` lo relanza si ese latido tiene más de dos
  intervalos.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

from laim_web.shared_state import laim_shared_module

logger = logging.getLogger("laimweb.session")

# Reflex 0.8.25 (requirements.txt). Si cambia la versión, revisar
# RedisTokenManager._get_redis_key y test_session_loops.py.
PINNED_REFLEX_VERSION = "0.8.25"
CLIENT_GONE_GRACE_SECONDS = 120.0
LOOP_STALE_INTERVALS = 2

STOP_CLIENT_GONE = "client_gone"
STOP_SESSION_EXPIRED = "session_expired"
STOP_AUTH_REJECTED = "auth_rejected"
STOP_LOGGED_OUT = "logged_out"
STOP_SUPERSEDED = "superseded"
STOP_SESSION_CHANGED = "session_changed"


def loop_heartbeat_is_stale(heartbeat: float, interval: float, now: float) -> bool:
    """True si el bucle no ha dado señales en más de dos intervalos."""
    if heartbeat <= 0:
        return True
    return now - heartbeat > LOOP_STALE_INTERVALS * interval


class ClientPresenceTracker:
    """Decide cuándo un bucle debe parar porque el cliente se fue."""

    def __init__(self, grace_seconds: float = CLIENT_GONE_GRACE_SECONDS) -> None:
        self.grace_seconds = grace_seconds
        self.absent_since: float | None = None

    def should_stop(self, present: bool | None, now: float) -> bool:
        """``present`` None (no se pudo saber) cuenta como presente."""
        if present is None or present:
            self.absent_since = None
            return False
        if self.absent_since is None:
            self.absent_since = now
            return False
        return now - self.absent_since >= self.grace_seconds


def _event_namespace() -> Any:
    """EventNamespace de la app Reflex en marcha (o None)."""
    try:
        from reflex.config import get_config

        module = sys.modules.get(get_config().module)
    except Exception:  # noqa: BLE001
        module = None
    app = getattr(module, "app", None) if module is not None else None
    return getattr(app, "event_namespace", None) if app is not None else None


def _token_manager() -> Any:
    namespace = _event_namespace()
    return getattr(namespace, "_token_manager", None) if namespace is not None else None


async def socket_record_present(token_manager: Any, client_token: str) -> bool | None:
    """¿Hay registro de socket para ``client_token``? None si no se sabe."""
    if not client_token or token_manager is None:
        return None
    try:
        from reflex.utils.token_manager import RedisTokenManager
    except Exception:  # noqa: BLE001
        return None
    try:
        if isinstance(token_manager, RedisTokenManager):
            key = token_manager._get_redis_key(client_token)
            return bool(await token_manager.redis.exists(key))
        return client_token in token_manager.token_to_socket
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[LAIM WS] no se pudo comprobar el socket token=%s: %s",
            laim_shared_module.mask_token(client_token),
            type(exc).__name__,
        )
        return None


async def client_socket_present(client_token: str) -> bool | None:
    """Presencia del cliente según el token manager de la app en marcha."""
    return await socket_record_present(_token_manager(), client_token)


def worker_pid() -> int:
    """PID del worker (para los logs)."""
    return os.getpid()
