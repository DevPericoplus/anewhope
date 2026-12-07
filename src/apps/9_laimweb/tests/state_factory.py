"""Instancia de LaimWebState con su árbol de estados padre.

``LaimWebState()`` a secas no tiene padre y no admite asignar campos
heredados de ``SharedSessionState`` (``is_logged_in``, tokens…). Los tests
de sesión necesitan el árbol completo, como en producción.
"""

from __future__ import annotations

from typing import Any


def make_state(**fields: Any):
    """LaimWebState dentro de su raíz, con ``fields`` ya asignados."""
    from laim_web.laim_state import LaimWebState

    root = LaimWebState.get_root_state()(_reflex_internal_init=True)
    state = root.get_substate(LaimWebState.get_full_name().split("."))
    for name, value in fields.items():
        setattr(state, name, value)
    return state


def logged_in_state(**fields: Any):
    """Estado con una sesión LAIM ya cargada (tokens de prueba)."""
    import time

    now = int(time.time())
    base: dict[str, Any] = {
        "is_logged_in": True,
        "user_id": 7,
        "user_name": "ana",
        "session_id": "sess-1",
        "access_token": "access-old-0123456789",
        "session_token": "session-old-0123456789",
        "access_token_expires_at": now + 900,
        "session_token_expires_at": now + 2700,
        "last_activity": "2026-12-07T10:00:00",
    }
    base.update(fields)
    return make_state(**base)
