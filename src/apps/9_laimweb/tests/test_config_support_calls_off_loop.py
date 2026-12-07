"""Configuración › General: las llamadas de soporte no bloquean el proceso (laimweb 0.13.2).

``support_admin_call`` es HTTP síncrono. Dentro de un evento asíncrono bloqueaba el bucle
del proceso; con el ping de Socket.IO a 15/30 s (laimweb 0.13) un backend lento podía
cerrar el websocket y perder la ficha de usuario (silicon 2026-12-07, laim_qa LAIMWEB
Configuration paso 3). Toda llamada va por ``asyncio.to_thread``.
"""

from __future__ import annotations

import ast
from pathlib import Path

MIXIN = Path(__file__).resolve().parents[1] / "laim_web" / "laim_config_mixin.py"


def test_every_support_call_in_an_async_handler_goes_through_a_thread() -> None:
    tree = ast.parse(MIXIN.read_text(encoding="utf-8"))
    direct = []
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef):
            for call in ast.walk(node):
                if isinstance(call, ast.Call) and getattr(call.func, "id", "") == "support_admin_call":
                    direct.append(f"{node.name}:{call.lineno}")
    assert direct == [], f"support_admin_call directo en un evento asíncrono: {direct}"


def test_the_calls_still_exist() -> None:
    source = MIXIN.read_text(encoding="utf-8")
    assert source.count("asyncio.to_thread(support_admin_call,") >= 9
