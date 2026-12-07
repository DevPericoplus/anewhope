"""Carga dinámica de LaimSharedSessionState."""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

from laim_web.dynamic_import import load_module_from_path


def load_laim_shared_module() -> ModuleType:
    """Carga el módulo compartido evitando imports de paquetes numéricos."""
    shared_state_path = (
        Path(__file__).resolve().parent.parent.parent.parent
        / "2_shared_application"
        / "reflex_shared"
        / "laim_shared_session_state.py"
    )
    return load_module_from_path(shared_state_path, "laim_shared_session_state")


# Un solo módulo por proceso: su ConnectionPool y sus helpers Redis
# (read/write_session_tokens, redis_call) los usan también session_resume
# y el bucle de renovación.
laim_shared_module = load_laim_shared_module()


def load_laim_shared_session_state():
    """LaimSharedSessionState del módulo compartido ya cargado."""
    return laim_shared_module.LaimSharedSessionState


LaimSharedSessionState = laim_shared_module.LaimSharedSessionState
