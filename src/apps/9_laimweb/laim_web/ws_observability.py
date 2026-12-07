"""Observabilidad del websocket de Reflex en LAIM Web.

* ``[LAIM WS] connect|disconnect|new_token token=<8> sid=<8> pid=…``:
  envuelve ``EventNamespace.on_connect/on_disconnect`` y el enlace
  token↔socket de los token managers de Reflex 0.8.25. ``new_token`` es el
  momento en que un cliente que se reconecta recibe un estado vacío.
* Los avisos de Reflex «Redis token owner not found» y «lost and found»
  se repiten por cada delta a una pestaña ya cerrada. Pasan por
  :class:`ReflexWarningRateLimitFilter`: uno por minuto y token, con el
  número de repeticiones omitidas.

Nunca se escribe un token entero: solo sus 8 primeros caracteres.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("laimweb.ws")

RATE_LIMIT_SECONDS = 60.0
_PATTERNS = (
    re.compile(r"Redis token owner not found for token (?P<token>[^\s'\"]+)"),
    re.compile(r"lost and found for client '?(?P<token>[^\s'\"]+)'?"),
)


def _mask(value: Any) -> str:
    return str(value or "")[:8]


@dataclass
class _Seen:
    last: float
    suppressed: int = 0


class ReflexWarningRateLimitFilter(logging.Filter):
    """Deja pasar cada aviso repetitivo de Reflex una vez por minuto y token."""

    def __init__(
        self,
        interval: float = RATE_LIMIT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__("laimweb.reflex.ratelimit")
        self.interval = interval
        self.clock = clock
        self._seen: dict[tuple[int, str], _Seen] = {}

    def _prune(self, now: float) -> None:
        if len(self._seen) < 2048:
            return
        horizon = now - 10 * self.interval
        for key in [k for k, v in self._seen.items() if v.last < horizon]:
            self._seen.pop(key, None)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        for index, pattern in enumerate(_PATTERNS):
            match = pattern.search(message)
            if not match:
                continue
            token = match.group("token")
            key = (index, token)
            now = self.clock()
            seen = self._seen.get(key)
            if seen is not None and now - seen.last < self.interval:
                seen.suppressed += 1
                return False
            suppressed = seen.suppressed if seen is not None else 0
            self._seen[key] = _Seen(last=now)
            self._prune(now)
            text = message.replace(token, _mask(token))
            if suppressed:
                text += f" (+{suppressed} repetidos en el último minuto)"
            record.msg = text
            record.args = ()
            return True
        return True


_FILTER = ReflexWarningRateLimitFilter()
_reflex_logger = logging.getLogger("laimweb.reflex")
_reflex_logger.addFilter(_FILTER)
_INSTALLED: dict[str, bool] = {}


def _wrap_console_warn() -> None:
    from reflex.utils import console

    if getattr(console.warn, "_laim_rate_limited", False):
        return
    original = console.warn

    def warn(msg: str, *args: Any, **kwargs: Any) -> None:
        text = str(msg)
        if not any(p.search(text) for p in _PATTERNS):
            original(msg, *args, **kwargs)
            return
        record = _reflex_logger.makeRecord(
            _reflex_logger.name, logging.WARNING, __file__, 0, text, (), None
        )
        if _FILTER.filter(record):
            original(record.getMessage(), *args, **kwargs)

    warn._laim_rate_limited = True  # type: ignore[attr-defined]
    console.warn = warn


def _wrap_event_namespace(namespace_cls: Any) -> None:
    if getattr(namespace_cls, "_laim_ws_logged", False):
        return
    original_connect = namespace_cls.on_connect
    original_disconnect = namespace_cls.on_disconnect

    async def on_connect(self: Any, sid: str, environ: dict, *args: Any) -> Any:
        from urllib.parse import parse_qs

        token = (parse_qs(environ.get("QUERY_STRING", "")).get("token") or [""])[0]
        logger.info(
            "[LAIM WS] connect token=%s sid=%s pid=%s", _mask(token), _mask(sid), os.getpid()
        )
        return await original_connect(self, sid, environ, *args)

    def on_disconnect(self: Any, sid: str, *_reason: Any) -> Any:
        token = ""
        try:
            token = self.sid_to_token.get(sid, "")
        except Exception:  # noqa: BLE001
            pass
        logger.info(
            "[LAIM WS] disconnect token=%s sid=%s pid=%s", _mask(token), _mask(sid), os.getpid()
        )
        return original_disconnect(self, sid)

    namespace_cls.on_connect = on_connect
    namespace_cls.on_disconnect = on_disconnect
    namespace_cls._laim_ws_logged = True


def _wrap_token_manager(manager_cls: Any) -> None:
    if manager_cls.__dict__.get("_laim_ws_logged", False):
        return
    original_link = manager_cls.link_token_to_sid

    async def link_token_to_sid(self: Any, token: str, sid: str) -> Any:
        new_token = await original_link(self, token, sid)
        if new_token:
            logger.warning(
                "[LAIM WS] new_token token=%s new=%s sid=%s pid=%s",
                _mask(token),
                _mask(new_token),
                _mask(sid),
                os.getpid(),
            )
        return new_token

    manager_cls.link_token_to_sid = link_token_to_sid
    manager_cls._laim_ws_logged = True


def install() -> None:
    """Instala los envoltorios (idempotente). Llamar al cargar la app."""
    if _INSTALLED.get("done"):
        return
    from reflex.app import EventNamespace
    from reflex.utils.token_manager import LocalTokenManager, RedisTokenManager

    _wrap_event_namespace(EventNamespace)
    # RedisTokenManager hereda de LocalTokenManager pero redefine el método.
    _wrap_token_manager(RedisTokenManager)
    _wrap_token_manager(LocalTokenManager)
    _wrap_console_warn()
    _INSTALLED["done"] = True
