"""Redis de la sesión LAIM: pool por módulo, reintentos y lectura fallida ≠ sin sesión."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import redis

laimweb_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(laimweb_root))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_redis import FakeRedis  # noqa: E402


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


@pytest.fixture
def shared():
    from laim_web.shared_state import laim_shared_module

    return laim_shared_module


@pytest.fixture
def fake(shared, monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    client = FakeRedis()
    monkeypatch.setattr(shared, "_TEST_CLIENT", client)
    sleeps: list[float] = []
    monkeypatch.setattr(shared, "_retry_sleep", sleeps.append)
    client.sleeps = sleeps  # type: ignore[attr-defined]
    return client


def test_pool_is_created_once_per_module(shared, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shared, "_TEST_CLIENT", None)
    monkeypatch.setattr(shared, "_POOL", None)
    monkeypatch.setattr(
        shared,
        "_redis_settings",
        lambda: {"host": "127.0.0.1", "port": 6399, "password": None, "db": 0},
    )
    first = shared.get_laim_redis()
    second = shared.get_laim_redis()
    assert isinstance(first, redis.Redis)
    assert first.connection_pool is second.connection_pool
    assert first.connection_pool is shared._POOL


def test_retries_three_times_with_backoff(shared, fake: FakeRedis) -> None:
    fake.setex("laim:session_tokens:s1", 60, json.dumps({"access_token": "a"}))
    fake.fail_next = [redis.ConnectionError("x"), redis.TimeoutError("y")]
    data = shared.read_session_tokens("s1")
    assert data == {"access_token": "a"}
    assert fake.sleeps == [0.05, 0.2]  # type: ignore[attr-defined]


def test_read_failure_raises_unavailable_not_none(shared, fake: FakeRedis) -> None:
    fake.fail_next = [redis.ConnectionError("down")] * 4
    with pytest.raises(shared.LaimRedisUnavailable):
        shared.read_session_tokens("s1")
    assert fake.sleeps == [0.05, 0.2, 0.5]  # type: ignore[attr-defined]


def test_absent_session_is_none(shared, fake: FakeRedis) -> None:
    assert shared.read_session_tokens("nope") is None


def test_setex_is_retried(shared, fake: FakeRedis) -> None:
    fake.fail_next = [redis.ConnectionError("x")]
    shared.write_session_tokens("s2", {"access_token": "b"}, ttl=100)
    assert json.loads(fake.get("laim:session_tokens:s2"))["access_token"] == "b"


def test_state_load_failure_keeps_session(shared, fake: FakeRedis) -> None:
    from state_factory import make_state

    state = make_state(
        is_logged_in=True,
        session_id="s3",
        access_token="local-access",
        session_token="local-session",
    )
    fake.fail_next = [redis.ConnectionError("down")] * 4
    assert state._load_tokens_from_redis() is False
    assert state.is_logged_in is True
    assert state.access_token == "local-access"
