"""Renovación de tokens tolerante a fallos transitorios.

Solo un rechazo real (401/403, o el 401 del backend core que el middleware
envuelve en 502) o una sesión caducada abren el login. Un 502, un 5xx, un
429, un timeout o un error de red mantienen la sesión y se reintenta.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx
import pytest

laimweb_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(laimweb_root))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_redis import FakeRedis  # noqa: E402

CORE_401 = (
    "No se pudo renovar sesión LAIM: Error del broker backend: 401 - "
    "Error renovando tokens LAIM: Error del backend core: 401 - Sesión expirada"
)
BROKER_DOWN = (
    "No se pudo renovar sesión LAIM: Error del broker backend: 401 - "
    "Error renovando tokens LAIM: No se pudo contactar con el backend core"
)


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


@pytest.fixture
def client_mod(monkeypatch: pytest.MonkeyPatch):
    from laim_web.adapters import laim_api_client

    sleeps: list[float] = []
    monkeypatch.setattr(laim_api_client, "_retry_sleep", sleeps.append)
    monkeypatch.setattr(laim_api_client, "_retry_jitter", lambda low, high: 0.0)
    laim_api_client._test_sleeps = sleeps  # type: ignore[attr-defined]
    return laim_api_client


def _transport(monkeypatch, client_mod, responses):
    """Responde en orden con ``responses`` (status, body) o una excepción."""
    calls: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        status, body = item
        return httpx.Response(status, json=body)

    monkeypatch.setattr(client_mod, "_http_transport", httpx.MockTransport(handler))
    return calls


def _fresh_tokens() -> dict:
    now = int(time.time())
    return {
        "success": True,
        "access_token": "access-new-0123456789",
        "session_token": "session-new-0123456789",
        "access_expires_at": now + 900,
        "session_expires_at": now + 2700,
    }


@pytest.mark.parametrize(
    ("status", "detail", "expected"),
    [
        (401, "Sesión inválida", "auth_rejected"),
        (403, "Prohibido", "auth_rejected"),
        (502, CORE_401, "auth_rejected"),
        (502, BROKER_DOWN, "transient"),
        (502, "Bad gateway", "transient"),
        (500, "boom", "transient"),
        (503, "busy", "transient"),
        (504, "timeout", "transient"),
        (429, "slow down", "transient"),
        (None, "Error de conexión", "transient"),
    ],
)
def test_classify_failure(client_mod, status, detail, expected) -> None:
    assert client_mod.classify_failure(status, detail) == expected


def test_refresh_502_then_200_renews(monkeypatch, client_mod) -> None:
    calls = _transport(monkeypatch, client_mod, [(502, {"detail": "Bad gateway"}), (200, _fresh_tokens())])
    result = client_mod.laim_refresh_token("session-old")
    assert result["success"] is True
    assert len(calls) == 2
    assert client_mod._test_sleeps == [0.5]


def test_refresh_401_is_not_retried(monkeypatch, client_mod) -> None:
    calls = _transport(monkeypatch, client_mod, [(401, {"detail": "Sesión inválida"})])
    result = client_mod.laim_refresh_token("session-old")
    assert result["success"] is False
    assert result["failure_kind"] == "auth_rejected"
    assert result["status_code"] == 401
    assert len(calls) == 1
    assert client_mod._test_sleeps == []


def test_refresh_network_errors_retry_with_backoff(monkeypatch, client_mod) -> None:
    err = httpx.ConnectError("refused")
    calls = _transport(monkeypatch, client_mod, [err, err, err, err])
    result = client_mod.laim_refresh_token("session-old")
    assert result["failure_kind"] == "transient"
    assert len(calls) == 4
    assert client_mod._test_sleeps == [0.5, 1.0, 2.0]


def test_jitter_is_added_to_backoff(monkeypatch, client_mod) -> None:
    monkeypatch.setattr(client_mod, "_retry_jitter", lambda low, high: high)
    _transport(monkeypatch, client_mod, [(503, {}), (200, _fresh_tokens())])
    client_mod.laim_refresh_token("session-old")
    assert client_mod._test_sleeps == [0.5 * 1.25]


def test_get_is_retried_but_plain_post_is_not(monkeypatch, client_mod) -> None:
    calls = _transport(monkeypatch, client_mod, [(503, {}), (200, {"success": True, "permissions": {}})])
    assert client_mod.laim_get_session_permissions(1, "a", "s")["success"] is True
    assert len(calls) == 2
    calls = _transport(monkeypatch, client_mod, [(503, {})])
    assert client_mod.laim_logout("a", "s")["success"] is False
    assert len(calls) == 1


def test_ensure_valid_tokens_transient_keeps_session(monkeypatch, client_mod) -> None:
    now = int(time.time())
    _transport(monkeypatch, client_mod, [(502, {"detail": "x"})] * 4)
    result = client_mod.ensure_valid_tokens("a", "s", now + 30, now + 2000)
    assert result["outcome"] == "transient"
    assert result["error"] == ""
    assert result["renewed"] is False


def test_ensure_valid_tokens_auth_rejected_sets_error(monkeypatch, client_mod) -> None:
    now = int(time.time())
    _transport(monkeypatch, client_mod, [(502, {"detail": CORE_401})])
    result = client_mod.ensure_valid_tokens("a", "s", now + 30, now + 2000)
    assert result["outcome"] == "auth_rejected"
    assert result["error"]


def test_ensure_valid_tokens_expired_session(client_mod) -> None:
    now = int(time.time())
    result = client_mod.ensure_valid_tokens("a", "s", now - 30, now - 1)
    assert result["outcome"] == "expired"
    assert "expirado" in result["error"]


# ---------------------------------------------------------------------------
# Paso de renovación del estado (fuera del lock) y su aplicación (dentro)
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    from laim_web.shared_state import laim_shared_module

    fake = FakeRedis()
    monkeypatch.setattr(laim_shared_module, "_TEST_CLIENT", fake)
    monkeypatch.setattr(laim_shared_module, "_retry_sleep", lambda _s: None)
    return fake


def _near_expiry_state():
    from state_factory import logged_in_state

    now = int(time.time())
    return logged_in_state(access_token_expires_at=now + 30)


def test_state_502_then_200_keeps_user_logged_in(monkeypatch, client_mod, fake_redis) -> None:
    from laim_web.session_renewal import run_renewal_step

    state = _near_expiry_state()
    _transport(monkeypatch, client_mod, [(502, {"detail": "Bad gateway"}), (200, _fresh_tokens())])
    snap = state._renewal_snapshot()
    decision = run_renewal_step(snap, now=int(time.time()))
    assert decision.outcome == "renewed"
    assert state._apply_renewal_decision(decision, snap) == ""
    assert state.is_logged_in is True
    assert state.access_token == "access-new-0123456789"
    stored = json.loads(fake_redis.get("laim:session_tokens:sess-1"))
    assert stored["session_token"] == "session-new-0123456789"


def test_state_transient_failures_keep_session(monkeypatch, client_mod, fake_redis) -> None:
    from laim_web.session_renewal import run_renewal_step

    state = _near_expiry_state()
    _transport(monkeypatch, client_mod, [httpx.ReadTimeout("slow")] * 4)
    snap = state._renewal_snapshot()
    decision = run_renewal_step(snap, now=int(time.time()))
    assert decision.outcome == "transient"
    assert state._apply_renewal_decision(decision, snap) == ""
    assert state.is_logged_in is True
    assert state.login_modal_open is False
    assert state.access_token == "access-old-0123456789"


def test_state_401_logs_out(monkeypatch, client_mod, fake_redis) -> None:
    from laim_web.session_renewal import run_renewal_step

    state = _near_expiry_state()
    _transport(monkeypatch, client_mod, [(401, {"detail": "Sesión inválida"})])
    snap = state._renewal_snapshot()
    decision = run_renewal_step(snap, now=int(time.time()))
    assert decision.outcome == "auth_rejected"
    assert state._apply_renewal_decision(decision, snap) == "auth_rejected"
    assert state.is_logged_in is False
    assert state.login_modal_open is True


def test_state_401_adopts_tokens_rotated_by_other_tab(monkeypatch, client_mod, fake_redis) -> None:
    """Otra pestaña renovó: el 401 releyó Redis y la sesión sigue."""
    from laim_web.session_renewal import run_renewal_step

    state = _near_expiry_state()
    now = int(time.time())
    calls = []

    def rotate_then_reject(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        fake_redis.setex(
            "laim:session_tokens:sess-1",
            2700,
            json.dumps(
                {
                    "access_token": "access-tab2-0123456789",
                    "session_token": "session-tab2-0123456789",
                    "access_expires_at": now + 900,
                    "session_expires_at": now + 2700,
                    "updated_at": "2026-12-07T11:00:00",
                }
            ),
        )
        return httpx.Response(401, json={"detail": "token rotado"})

    monkeypatch.setattr(client_mod, "_http_transport", httpx.MockTransport(rotate_then_reject))
    snap = state._renewal_snapshot()
    decision = run_renewal_step(snap, now=now)
    assert decision.outcome == "adopted"
    assert state._apply_renewal_decision(decision, snap) == ""
    assert state.is_logged_in is True
    assert state.session_token == "session-tab2-0123456789"


def test_state_401_with_redis_down_is_transient(monkeypatch, client_mod, fake_redis) -> None:
    """Sin poder releer Redis no se cierra la sesión por un 401 dudoso."""
    import redis

    from laim_web.session_renewal import run_renewal_step

    state = _near_expiry_state()
    snap = state._renewal_snapshot()

    def reject_and_break_redis(request: httpx.Request) -> httpx.Response:
        fake_redis.fail_next = [redis.ConnectionError("down")] * 4
        return httpx.Response(401, json={"detail": "x"})

    monkeypatch.setattr(client_mod, "_http_transport", httpx.MockTransport(reject_and_break_redis))
    decision = run_renewal_step(snap, now=int(time.time()))
    assert decision.outcome == "transient"


def test_state_expired_session_opens_login(client_mod, fake_redis) -> None:
    from laim_web.session_renewal import run_renewal_step
    from state_factory import logged_in_state

    now = int(time.time())
    state = logged_in_state(access_token_expires_at=now - 60, session_token_expires_at=now - 1)
    snap = state._renewal_snapshot()
    decision = run_renewal_step(snap, now=now)
    assert decision.outcome == "session_expired"
    assert state._apply_renewal_decision(decision, snap) == "session_expired"
    assert state.is_logged_in is False


def test_decision_is_dropped_if_session_changed(monkeypatch, client_mod, fake_redis) -> None:
    """Se volvió a leer bajo el lock: otra sesión no recibe estos tokens."""
    from laim_web.session_renewal import run_renewal_step

    state = _near_expiry_state()
    _transport(monkeypatch, client_mod, [(200, _fresh_tokens())])
    snap = state._renewal_snapshot()
    decision = run_renewal_step(snap, now=int(time.time()))
    state.session_id = "otra-sesion"
    assert state._apply_renewal_decision(decision, snap) == "session_changed"
    assert state.access_token == "access-old-0123456789"
