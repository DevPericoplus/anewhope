"""Redis en memoria para los tests de sesión de LAIM Web.

``fakeredis`` no está en requirements.txt de laimweb (AGENTS.md § 5: no se
añaden dependencias sin preguntar). Este doble cubre solo lo que usan
``laim_shared_session_state`` y ``session_resume``: cadenas con TTL y un
reloj inyectable para simular la caducidad.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class FakeRedis:
    """Subconjunto síncrono de ``redis.Redis`` con caducidad por reloj."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._data: dict[str, Any] = {}
        self._expires: dict[str, float] = {}
        self._clock = clock or (lambda: 0.0)
        self.calls: list[tuple[str, str]] = []
        self.fail_next: list[BaseException] = []

    def _maybe_fail(self, op: str, key: str) -> None:
        self.calls.append((op, key))
        if self.fail_next:
            raise self.fail_next.pop(0)

    def _alive(self, key: str) -> bool:
        exp = self._expires.get(key)
        if exp is not None and self._clock() >= exp:
            self._data.pop(key, None)
            self._expires.pop(key, None)
        return key in self._data

    def get(self, key: str) -> Any:
        self._maybe_fail("get", key)
        return self._data.get(key) if self._alive(key) else None

    def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> bool | None:
        self._maybe_fail("set", key)
        if nx and self._alive(key):
            return None
        self._data[key] = value
        if ex is not None:
            self._expires[key] = self._clock() + int(ex)
        else:
            self._expires.pop(key, None)
        return True

    def setex(self, key: str, ttl: int, value: Any) -> bool:
        self._maybe_fail("setex", key)
        self._data[key] = value
        self._expires[key] = self._clock() + int(ttl)
        return True

    def getdel(self, key: str) -> Any:
        self._maybe_fail("getdel", key)
        if not self._alive(key):
            return None
        self._expires.pop(key, None)
        return self._data.pop(key)

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            self._maybe_fail("delete", key)
            if self._alive(key):
                removed += 1
            self._data.pop(key, None)
            self._expires.pop(key, None)
        return removed

    def exists(self, key: str) -> int:
        self._maybe_fail("exists", key)
        return 1 if self._alive(key) else 0

    def expire(self, key: str, ttl: int) -> bool:
        self._maybe_fail("expire", key)
        if not self._alive(key):
            return False
        self._expires[key] = self._clock() + int(ttl)
        return True

    def ttl(self, key: str) -> int:
        if not self._alive(key):
            return -2
        exp = self._expires.get(key)
        if exp is None:
            return -1
        return int(exp - self._clock())

    def keys(self, pattern: str = "*") -> list[str]:
        prefix = pattern.rstrip("*")
        return [k for k in list(self._data) if self._alive(k) and k.startswith(prefix)]
