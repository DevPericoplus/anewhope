"""Bucles de fondo: paran sin cliente, latidos en vez de booleanos."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest

laimweb_root = Path(__file__).resolve().parents[1]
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


# ---------------------------------------------------------------------------
# Reflex 0.8.25: registro de socket en Redis
# ---------------------------------------------------------------------------


def test_reflex_is_pinned_to_the_version_the_probe_reads() -> None:
    from reflex import constants
    from reflex.utils.token_manager import RedisTokenManager

    from laim_web.session_loops import PINNED_REFLEX_VERSION

    assert constants.Reflex.VERSION == PINNED_REFLEX_VERSION == "0.8.25"
    requirements = (laimweb_root / "requirements.txt").read_text(encoding="utf-8")
    assert "reflex==0.8.25" in requirements
    assert RedisTokenManager._token_socket_record_prefix == "token_manager_socket_record_"


class _AsyncRedis:
    def __init__(self, keys: set[str], fail: bool = False) -> None:
        self.keys = keys
        self.fail = fail
        self.asked: list[str] = []

    async def exists(self, key: str) -> int:
        self.asked.append(key)
        if self.fail:
            raise ConnectionError("down")
        return 1 if key in self.keys else 0


def _redis_token_manager(redis_client):
    from reflex.utils.token_manager import RedisTokenManager

    manager = RedisTokenManager.__new__(RedisTokenManager)
    manager.redis = redis_client
    manager.token_to_socket = {}
    manager.sid_to_token = {}
    return manager


def test_probe_reads_the_reflex_socket_record() -> None:
    from laim_web.session_loops import socket_record_present

    redis_client = _AsyncRedis({"token_manager_socket_record_tab-1"})
    manager = _redis_token_manager(redis_client)
    assert asyncio.run(socket_record_present(manager, "tab-1")) is True
    assert asyncio.run(socket_record_present(manager, "tab-2")) is False
    assert redis_client.asked == [
        "token_manager_socket_record_tab-1",
        "token_manager_socket_record_tab-2",
    ]


def test_probe_unknown_when_redis_fails_or_no_token() -> None:
    from laim_web.session_loops import socket_record_present

    manager = _redis_token_manager(_AsyncRedis(set(), fail=True))
    assert asyncio.run(socket_record_present(manager, "tab-1")) is None
    assert asyncio.run(socket_record_present(manager, "")) is None
    assert asyncio.run(socket_record_present(None, "tab-1")) is None


def test_probe_local_token_manager() -> None:
    from reflex.utils.token_manager import LocalTokenManager

    from laim_web.session_loops import socket_record_present

    manager = LocalTokenManager()
    manager.token_to_socket["tab-1"] = object()  # type: ignore[assignment]
    assert asyncio.run(socket_record_present(manager, "tab-1")) is True
    assert asyncio.run(socket_record_present(manager, "tab-9")) is False


# ---------------------------------------------------------------------------
# Gracia de 120 s y latidos
# ---------------------------------------------------------------------------


def test_presence_tracker_grace() -> None:
    from laim_web.session_loops import ClientPresenceTracker

    tracker = ClientPresenceTracker(grace_seconds=120)
    assert tracker.should_stop(False, 0) is False
    assert tracker.should_stop(False, 119) is False
    assert tracker.should_stop(True, 119.5) is False  # vuelve: se reinicia
    assert tracker.should_stop(False, 200) is False
    assert tracker.should_stop(False, 319) is False
    assert tracker.should_stop(False, 320) is True
    unknown = ClientPresenceTracker(grace_seconds=120)
    assert unknown.should_stop(None, 0) is False
    assert unknown.should_stop(None, 10_000) is False


def test_heartbeat_staleness() -> None:
    from laim_web.session_loops import loop_heartbeat_is_stale

    assert loop_heartbeat_is_stale(0.0, 60, 1000) is True
    assert loop_heartbeat_is_stale(1000 - 119, 60, 1000) is False
    assert loop_heartbeat_is_stale(1000 - 121, 60, 1000) is True


def test_page_load_restarts_a_stale_loop_but_not_a_live_one(monkeypatch) -> None:
    from state_factory import logged_in_state

    from laim_web import laim_state
    from laim_web.laim_state import LaimWebState

    monkeypatch.setattr(laim_state, "_wall_clock", lambda: 10_000.0)
    # Latido viejo (p. ej. el worker se reinició): se relanza.
    state = logged_in_state(_token_renewal_heartbeat=10_000.0 - 500, _auditoria_heartbeat_at=0.0)
    events = state._loop_start_events(10_000.0)
    assert LaimWebState.auto_renew_tokens_loop in events
    assert LaimWebState.auditoria_heartbeat_loop in events
    assert state._token_renewal_heartbeat == 10_000.0
    # Una segunda carga inmediata no lanza otra copia.
    assert state._loop_start_events(10_000.0) == []
    # Latido reciente: el bucle sigue vivo, no se duplica.
    live = logged_in_state(
        _token_renewal_heartbeat=10_000.0 - 30, _auditoria_heartbeat_at=10_000.0 - 10
    )
    assert live._loop_start_events(10_000.0) == []


def test_running_booleans_are_gone() -> None:
    source = (laimweb_root / "laim_web" / "laim_state.py").read_text(encoding="utf-8")
    mixin = (laimweb_root / "laim_web" / "laim_forum_mixin.py").read_text(encoding="utf-8")
    for name in ("_token_renewal_running", "_auditoria_heartbeat_running", "_forum_poll_running"):
        assert name not in source
        assert name not in mixin


# ---------------------------------------------------------------------------
# El bucle de renovación termina cuando el cliente se va
# ---------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def mono(self) -> float:
        return self.now

    def wall(self) -> float:
        return 1_000_000.0 + self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


async def _drain(gen) -> list:
    return [item async for item in gen]


def _patch_loop(monkeypatch, present, decision_outcome="ok"):
    from laim_web import laim_state
    from laim_web.session_renewal import RenewalDecision

    clock = _Clock()
    probes: list[str] = []

    async def probe(token: str):
        probes.append(token)
        return present() if callable(present) else present

    steps: list = []

    def step(snap, *, now):
        steps.append(snap)
        return RenewalDecision(decision_outcome)

    monkeypatch.setattr(laim_state, "_mono_clock", clock.mono)
    monkeypatch.setattr(laim_state, "_wall_clock", clock.wall)
    monkeypatch.setattr(laim_state, "_loop_sleep", clock.sleep)
    monkeypatch.setattr(laim_state, "_presence_probe", probe)
    monkeypatch.setattr(laim_state, "run_renewal_step", step)
    return clock, probes, steps


def test_renewal_loop_exits_without_socket_record_after_grace(monkeypatch, caplog) -> None:
    from state_factory import logged_in_state

    from laim_web.laim_state import LaimWebState

    now = int(time.time())
    state = logged_in_state(session_token_expires_at=now + 10_000)
    clock, probes, steps = _patch_loop(monkeypatch, present=False)
    with caplog.at_level("INFO", logger="laimweb.session"):
        events = asyncio.run(_drain(LaimWebState.auto_renew_tokens_loop.fn(state)))
    # t=0 ausente, t=60 ausente, t=120 → para (gracia de 120 s).
    assert clock.now == 120
    assert len(probes) == 3
    assert events == []  # sin cliente no se sondean avisos
    assert state.is_logged_in is True  # la sesión no se toca
    assert state._token_renewal_loop_id == ""
    assert state._token_renewal_heartbeat == 0.0
    assert "reason=client_gone" in caplog.text


def test_renewal_loop_keeps_running_while_client_present(monkeypatch) -> None:
    from state_factory import logged_in_state

    from laim_web.laim_state import LaimWebState

    state = logged_in_state()
    calls = {"n": 0}

    def present():
        calls["n"] += 1
        if calls["n"] >= 4:
            state._token_renewal_loop_id = "otro-bucle"  # relevo
        return True

    clock, probes, steps = _patch_loop(monkeypatch, present=present)
    events = asyncio.run(_drain(LaimWebState.auto_renew_tokens_loop.fn(state)))
    assert len(steps) == 4
    assert LaimWebState.poll_ticket_notifications in events
    assert state.is_logged_in is True


def test_renewal_loop_stops_and_logs_out_on_auth_rejected(monkeypatch, caplog, _fake_redis) -> None:
    from state_factory import logged_in_state

    from laim_web.laim_state import LaimWebState

    _fake_redis.setex("laim:session_tokens:sess-1", 100, "{}")
    state = logged_in_state()
    _patch_loop(monkeypatch, present=True, decision_outcome="auth_rejected")
    with caplog.at_level("INFO", logger="laimweb.session"):
        asyncio.run(_drain(LaimWebState.auto_renew_tokens_loop.fn(state)))
    assert state.is_logged_in is False
    assert state.login_modal_open is True
    assert "reason=auth_rejected" in caplog.text
    # Redis se limpió después, fuera del lock.
    assert _fake_redis.get("laim:session_tokens:sess-1") is None


def test_renewal_loop_transient_keeps_session(monkeypatch) -> None:
    from state_factory import logged_in_state

    from laim_web.laim_state import LaimWebState

    state = logged_in_state()
    calls = {"n": 0}

    def present():
        calls["n"] += 1
        if calls["n"] >= 3:
            state._token_renewal_loop_id = "otro"
        return True

    _patch_loop(monkeypatch, present=present, decision_outcome="transient")
    asyncio.run(_drain(LaimWebState.auto_renew_tokens_loop.fn(state)))
    assert state.is_logged_in is True
    assert state.login_modal_open is False


def test_auditoria_loop_exits_without_client(monkeypatch, caplog) -> None:
    from state_factory import logged_in_state

    from laim_web.laim_state import LaimWebState

    state = logged_in_state()
    clock, probes, _steps = _patch_loop(monkeypatch, present=False)
    with caplog.at_level("INFO", logger="laimweb.session"):
        events = asyncio.run(_drain(LaimWebState.auditoria_heartbeat_loop.fn(state)))
    assert events == []
    assert state._auditoria_heartbeat_at == 0.0
    assert "name=auditoria reason=client_gone" in caplog.text


def test_entrypoint_sets_socket_ping_defaults() -> None:
    """Socket muerto detectado en <= 45 s; el compose puede cambiarlo."""
    entry = (laimweb_root / "entrypoint.sh").read_text(encoding="utf-8")
    assert 'export REFLEX_SOCKET_INTERVAL="${REFLEX_SOCKET_INTERVAL:-15}"' in entry
    assert 'export REFLEX_SOCKET_TIMEOUT="${REFLEX_SOCKET_TIMEOUT:-30}"' in entry
    assert entry.index("REFLEX_SOCKET_TIMEOUT") < entry.index("exec reflex run")
