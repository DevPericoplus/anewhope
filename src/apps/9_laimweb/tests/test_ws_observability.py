"""Logs [LAIM WS] y límite de avisos repetitivos de Reflex."""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

import pytest

laimweb_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(laimweb_root))

TOKEN = "0123456789abcdef-tab"


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


def _record(msg: str) -> logging.LogRecord:
    return logging.LogRecord("laimweb.reflex", logging.WARNING, __file__, 0, msg, (), None)


def test_owner_not_found_once_per_minute_per_token_with_counter() -> None:
    from laim_web.ws_observability import ReflexWarningRateLimitFilter

    now = {"t": 0.0}
    flt = ReflexWarningRateLimitFilter(interval=60, clock=lambda: now["t"])
    msg = f"Redis token owner not found for token {TOKEN}"
    first = _record(msg)
    assert flt.filter(first) is True
    assert TOKEN not in first.getMessage()
    assert TOKEN[:8] in first.getMessage()
    for i in range(4):
        now["t"] = 10.0 + i
        assert flt.filter(_record(msg)) is False
    # Otro token no comparte el límite.
    assert flt.filter(_record("Redis token owner not found for token other-token-xyz")) is True
    now["t"] = 61.0
    later = _record(msg)
    assert flt.filter(later) is True
    assert "(+4 repetidos en el último minuto)" in later.getMessage()


def test_lost_and_found_is_rate_limited_and_other_messages_pass() -> None:
    from laim_web.ws_observability import ReflexWarningRateLimitFilter

    now = {"t": 0.0}
    flt = ReflexWarningRateLimitFilter(interval=60, clock=lambda: now["t"])
    msg = f"Failed to send delta to lost and found for client '{TOKEN}_reflex___state'"
    assert flt.filter(_record(msg)) is True
    assert flt.filter(_record(msg)) is False
    assert flt.filter(_record("Some other Reflex warning")) is True
    assert flt.filter(_record("Some other Reflex warning")) is True


def test_console_warn_wrapper_drops_repeats(monkeypatch) -> None:
    from reflex.utils import console

    from laim_web import ws_observability

    printed: list[str] = []

    def fake_warn(msg, *a, **k):
        printed.append(str(msg))

    monkeypatch.setattr(console, "warn", fake_warn)
    flt = ws_observability.ReflexWarningRateLimitFilter(interval=60, clock=lambda: 5.0)
    monkeypatch.setattr(ws_observability, "_FILTER", flt)
    ws_observability._wrap_console_warn()
    for _ in range(3):
        console.warn(f"Redis token owner not found for token {TOKEN}")
    console.warn("otro aviso")
    assert len(printed) == 2
    assert TOKEN not in printed[0]
    assert printed[1] == "otro aviso"


class _Namespace:
    def __init__(self) -> None:
        self.sid_to_token = {"sid-0123456789": TOKEN}
        self.calls: list[str] = []

    async def on_connect(self, sid, environ):
        self.calls.append("connect")

    def on_disconnect(self, sid):
        self.calls.append("disconnect")


class _Manager:
    def __init__(self, new_token):
        self.new_token = new_token

    async def link_token_to_sid(self, token, sid):
        return self.new_token


def test_connect_disconnect_and_new_token_are_logged(caplog) -> None:
    from laim_web import ws_observability

    ws_observability._wrap_event_namespace(_Namespace)
    ws_observability._wrap_token_manager(_Manager)
    ns = _Namespace()
    with caplog.at_level("INFO", logger="laimweb.ws"):
        asyncio.run(ns.on_connect("sid-0123456789", {"QUERY_STRING": f"token={TOKEN}"}))
        ns.on_disconnect("sid-0123456789", "client disconnect")
        assert asyncio.run(_Manager("new-token-abcdefgh").link_token_to_sid(TOKEN, "sid-0123456789")) == "new-token-abcdefgh"
        assert asyncio.run(_Manager(None).link_token_to_sid(TOKEN, "sid-0123456789")) is None
    assert ns.calls == ["connect", "disconnect"]
    text = caplog.text
    assert f"[LAIM WS] connect token={TOKEN[:8]} sid=sid-0123" in text
    assert f"[LAIM WS] disconnect token={TOKEN[:8]}" in text
    assert f"[LAIM WS] new_token token={TOKEN[:8]} new=new-toke" in text
    assert text.count("new_token") == 1
    assert TOKEN not in text
    assert "pid=" in text


def test_install_wraps_reflex_classes() -> None:
    from reflex.app import EventNamespace
    from reflex.utils.token_manager import LocalTokenManager, RedisTokenManager

    from laim_web import ws_observability

    ws_observability.install()
    assert getattr(EventNamespace, "_laim_ws_logged", False) is True
    assert RedisTokenManager.__dict__.get("_laim_ws_logged") is True
    assert LocalTokenManager.__dict__.get("_laim_ws_logged") is True
    assert asyncio.iscoroutinefunction(EventNamespace.on_connect)
    assert not asyncio.iscoroutinefunction(EventNamespace.on_disconnect)
    source = (laimweb_root / "laim_web" / "laim_web.py").read_text(encoding="utf-8")
    assert "ws_observability.install()" in source
