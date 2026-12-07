"""Sin red bajo el lock del estado; el foro deja de sondearse al salir.

Se sustituye ``__aenter__``/``__aexit__`` del estado por un contador para
saber si una llamada de red ocurre con el lock tomado.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

laimweb_root = Path(__file__).resolve().parents[1]
repo_root = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(laimweb_root))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_redis import FakeRedis  # noqa: E402


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


@pytest.fixture(autouse=True)
def _fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    from laim_web.shared_state import laim_shared_module

    fake = FakeRedis()
    monkeypatch.setattr(laim_shared_module, "_TEST_CLIENT", fake)
    monkeypatch.setattr(laim_shared_module, "_retry_sleep", lambda _s: None)
    return fake


class _Lock:
    held = 0


@pytest.fixture
def lock(monkeypatch: pytest.MonkeyPatch) -> type[_Lock]:
    from laim_web.laim_state import LaimWebState

    _Lock.held = 0

    async def enter(self):
        _Lock.held += 1
        return self

    async def exit_(self, *exc):
        _Lock.held -= 1

    monkeypatch.setattr(LaimWebState, "__aenter__", enter, raising=False)
    monkeypatch.setattr(LaimWebState, "__aexit__", exit_, raising=False)
    return _Lock


def _guard(lock, name, result):
    calls: list[str] = []

    def fn(*args, **kwargs):
        assert lock.held == 0, f"{name} llamado con el lock del estado tomado"
        calls.append(name)
        return result

    return fn, calls


async def _drain(gen) -> list:
    if gen is None:
        return []
    if hasattr(gen, "__aiter__"):
        return [item async for item in gen]
    await gen
    return []


def test_set_menu_makes_no_network_calls(monkeypatch) -> None:
    from state_factory import logged_in_state

    from laim_web.adapters import laim_api_client
    from laim_web.laim_state import LaimWebState

    def boom(*_a, **_k):
        raise AssertionError("set_menu no debe llamar a la red")

    for name in dir(laim_api_client):
        if name.startswith("laim_"):
            monkeypatch.setattr(laim_api_client, name, boom)
    state = logged_in_state(identity_type_id=1, active_menu="inicio")
    events = state.set_menu("config_foro")
    assert LaimWebState.load_config_foro_bg in events
    events = state.set_menu("instaladores")
    assert LaimWebState.forum_load_catalog_bg in events
    assert any(
        getattr(getattr(e, "handler", None), "fn", None)
        is LaimWebState.record_auditoria_seccion_bg.fn
        for e in events
    )


def test_set_menu_and_logout_stop_forum_polling(monkeypatch) -> None:
    from state_factory import logged_in_state

    from laim_web.adapters import laim_api_client

    monkeypatch.setattr(laim_api_client, "laim_logout", lambda *_a: {"success": True})
    state = logged_in_state(forum_poll_enabled=True)
    state.set_menu("instaladores")
    assert state.forum_poll_enabled is False
    state.forum_poll_enabled = True
    state.on_page_load()
    assert state.forum_poll_enabled is False
    state.forum_poll_enabled = True
    state.handle_logout()
    assert state.forum_poll_enabled is False


def test_pre_forum_poll_interval_is_15s() -> None:
    import yaml

    for env in ("pre", "dev", "silicon", "macbook", "pro"):
        data = yaml.safe_load(
            (repo_root / "infrastructure" / "environments" / env / "env.yaml").read_text(
                encoding="utf-8"
            )
        )
        assert str(data["laim_forum_poll_interval_seconds"]) == "15", env


def test_forum_poll_tick_runs_outside_the_lock(monkeypatch, lock) -> None:
    from state_factory import logged_in_state

    from laim_web.adapters import laim_api_client
    from laim_web.laim_state import LaimWebState

    pending, calls = _guard(
        lock, "pending", {"success": True, "items": [{"id": 5}, {"id": 6}]}
    )
    ack, ack_calls = _guard(lock, "ack", {"success": True})
    monkeypatch.setattr(laim_api_client, "laim_forum_pending_notifications", pending)
    monkeypatch.setattr(laim_api_client, "laim_forum_ack_notifications", ack)
    state = logged_in_state(forum_poll_enabled=True, forum_active_thread_id=0)
    asyncio.run(_drain(LaimWebState.forum_poll_tick_bg.fn(state)))
    assert calls == ["pending"] and ack_calls == ["ack"]
    assert state.forum_notifications_count == 2


def test_detached_result_is_dropped_if_session_changed(monkeypatch, lock) -> None:
    from state_factory import logged_in_state

    from laim_web.adapters import laim_api_client
    from laim_web.laim_state import LaimWebState

    state = logged_in_state(forum_poll_enabled=True)

    def pending(*_a, **_k):
        state.session_id = "otra"  # cambia la sesión mientras tanto
        return {"success": True, "items": [{"id": 1}]}

    monkeypatch.setattr(laim_api_client, "laim_forum_pending_notifications", pending)
    monkeypatch.setattr(laim_api_client, "laim_forum_ack_notifications", lambda *a, **k: {})
    asyncio.run(_drain(LaimWebState.forum_poll_tick_bg.fn(state)))
    assert state.forum_notifications_count == 0


def test_config_foro_loads_outside_the_lock(monkeypatch, lock) -> None:
    from state_factory import logged_in_state

    from laim_web.adapters import laim_api_client
    from laim_web.laim_state import LaimWebState

    categories, cat_calls = _guard(
        lock, "categories", {"success": True, "items": [{"id": 1, "nombre": "General"}]}
    )
    monkeypatch.setattr(laim_api_client, "laim_forum_list_categories", categories)
    empty, _ = _guard(lock, "other", {"success": True, "items": []})
    for name in (
        "laim_forum_list_subcategories",
        "laim_forum_admin_stats",
        "laim_forum_admin_settings",
        "laim_forum_admin_word_rules",
        "laim_forum_list_prefixes",
        "laim_forum_admin_allowed_urls",
        "laim_forum_admin_moderators",
        "laim_forum_list_avatar_catalog",
    ):
        monkeypatch.setattr(laim_api_client, name, empty)
    health, _ = _guard(lock, "health", {"success": True, "activo": True})
    monkeypatch.setattr(laim_api_client, "laim_forum_health", health)
    state = logged_in_state(identity_type_id=1)
    asyncio.run(_drain(LaimWebState.load_config_foro_bg.fn(state)))
    assert cat_calls
    assert [c.get("id") for c in state.forum_categories] == [1]


def test_auditoria_seccion_is_sent_outside_the_lock(monkeypatch, lock) -> None:
    from state_factory import logged_in_state

    from laim_web.adapters import laim_api_client
    from laim_web.laim_state import LaimWebState

    send, calls = _guard(lock, "seccion", {"success": True})
    monkeypatch.setattr(laim_api_client, "laim_auditoria_seccion", send)
    state = logged_in_state()
    asyncio.run(_drain(LaimWebState.record_auditoria_seccion_bg.fn(state, "instaladores")))
    assert calls == ["seccion"]


def test_renewal_network_runs_outside_the_lock(monkeypatch, lock) -> None:
    from state_factory import logged_in_state

    from laim_web import laim_state
    from laim_web.laim_state import LaimWebState
    from laim_web.session_renewal import RenewalDecision

    state = logged_in_state()
    seen: list[int] = []

    def step(snap, *, now):
        seen.append(lock.held)
        state._token_renewal_loop_id = "relevo"
        return RenewalDecision("ok")

    async def probe(_token):
        return True

    async def no_sleep(_s):
        return None

    monkeypatch.setattr(laim_state, "run_renewal_step", step)
    monkeypatch.setattr(laim_state, "_presence_probe", probe)
    monkeypatch.setattr(laim_state, "_loop_sleep", no_sleep)
    asyncio.run(_drain(LaimWebState.auto_renew_tokens_loop.fn(state)))
    assert seen == [0]
