"""Los eventos en segundo plano se ejecutan con el StateProxy de Reflex.

laimweb 0.13.1 (silicon, 2026-12-08): ``/foro`` dejaba vacíos Categoría y
Subcategoría. ``_run_detached`` llamaba a ``type(self)._run_detached_sync``
y, en un evento ``background=True``, ``self`` es un
``reflex.istate.proxy.StateProxy``: ``type(self)`` es ``StateProxy``, el
``AttributeError`` se registraba como «falló fuera del lock» y el foro no
cargaba nunca. Los tests de lock llaman a los handlers con el estado a
secas, donde ``type(self)`` sí es ``LaimWebState``, y no lo veían.

Aquí el handler recibe un StateProxy real (``app.modify_state`` en memoria),
como en producción.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

laimweb_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(laimweb_root))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_redis import FakeRedis  # noqa: E402


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


@pytest.fixture(autouse=True)
def _fake_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    from laim_web.shared_state import laim_shared_module

    monkeypatch.setattr(laim_shared_module, "_TEST_CLIENT", FakeRedis())
    monkeypatch.setattr(laim_shared_module, "_retry_sleep", lambda _s: None)


def _proxy_for(state, monkeypatch: pytest.MonkeyPatch):
    """StateProxy real cuyo ``async with`` devuelve el árbol de ``state``."""
    from reflex.istate import proxy as proxy_module

    root = state
    while root.parent_state is not None:
        root = root.parent_state

    @contextlib.asynccontextmanager
    async def modify_state(token, background=False, previous_dirty_vars=None):
        del token, background, previous_dirty_vars
        yield root

    app = SimpleNamespace(modify_state=modify_state)
    monkeypatch.setattr(
        proxy_module.prerequisites,
        "get_and_validate_app",
        lambda: SimpleNamespace(app=app),
    )
    return proxy_module.StateProxy(state)


def _forum_api(monkeypatch: pytest.MonkeyPatch) -> None:
    from laim_web.adapters import laim_api_client

    def items(values):
        return lambda *_a, **_k: {"success": True, "items": values}

    monkeypatch.setattr(laim_api_client, "laim_forum_health", lambda: {"success": True})
    monkeypatch.setattr(
        laim_api_client,
        "laim_forum_list_categories",
        items([{"id": "general", "nombre": "General"}]),
    )
    monkeypatch.setattr(
        laim_api_client,
        "laim_forum_list_subcategories",
        items([{"id": "presentaciones", "nombre": "Presentaciones"}]),
    )
    for name in dir(laim_api_client):
        if name.startswith("laim_forum_") and name not in {
            "laim_forum_health",
            "laim_forum_list_categories",
            "laim_forum_list_subcategories",
            "laim_forum_get_poll_interval_seconds",
            "laim_forum_get_image_data_url",
            "laim_forum_runtime_snapshot",
        }:
            monkeypatch.setattr(laim_api_client, name, items([]))


async def _run(handler, proxy) -> None:
    result = handler.fn(proxy)
    if hasattr(result, "__aiter__"):
        async for _ in result:
            pass
    else:
        await result


def test_forum_catalog_loads_through_the_state_proxy(monkeypatch, caplog) -> None:
    """/foro: Categoría y Subcategoría llegan con el StateProxy de Reflex."""
    from state_factory import logged_in_state

    from laim_web.laim_state import LaimWebState

    _forum_api(monkeypatch)
    state = logged_in_state(identity_type_id=1)
    proxy = _proxy_for(state, monkeypatch)
    assert type(proxy) is not LaimWebState  # lo que ve el handler en producción

    with caplog.at_level(logging.WARNING, logger="laimweb.session"):
        asyncio.run(_run(LaimWebState.forum_load_catalog_bg, proxy))

    assert "falló fuera del lock" not in caplog.text
    assert [c["id"] for c in state.forum_categories] == ["general"]
    assert state.forum_selected_category_id == "general"
    assert [s["id"] for s in state.forum_subcategories] == ["presentaciones"]
    assert state.forum_selected_subcategory_id == "presentaciones"


@pytest.mark.parametrize(
    "handler_name",
    ["forum_page_extras_bg", "load_config_foro_bg", "forum_poll_tick_bg"],
)
def test_detached_background_events_run_through_the_state_proxy(
    monkeypatch, caplog, handler_name
) -> None:
    """Ningún evento que usa ``_run_detached`` falla con el StateProxy."""
    from state_factory import logged_in_state

    from laim_web.laim_state import LaimWebState

    _forum_api(monkeypatch)
    state = logged_in_state(identity_type_id=1, forum_poll_enabled=True)
    proxy = _proxy_for(state, monkeypatch)

    with caplog.at_level(logging.WARNING, logger="laimweb.session"):
        asyncio.run(_run(getattr(LaimWebState, handler_name), proxy))

    assert "falló fuera del lock" not in caplog.text


def test_no_state_code_uses_type_of_self() -> None:
    """``type(self)`` en un handler de estado es StateProxy en segundo plano."""
    offenders: list[str] = []
    for path in sorted((laimweb_root / "laim_web").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "type"
                and len(node.args) == 1
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == "self"
            ):
                offenders.append(f"{path.relative_to(laimweb_root)}:{node.lineno}")
    assert not offenders, (
        "type(self) en código de estado: en un evento en segundo plano es "
        f"StateProxy. Usa self.<classmethod> o la clase explícita: {offenders}"
    )
