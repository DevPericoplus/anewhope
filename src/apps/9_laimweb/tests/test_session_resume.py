"""Reanudar la sesión con la cookie __Host-laim_resume (solo con permiso)."""

from __future__ import annotations

import asyncio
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

UA = "Mozilla/5.0 (Macintosh) Firefox/140.0"
OTHER_UA = "curl/8.0"


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


@pytest.fixture
def clock() -> dict:
    return {"now": float(int(time.time()))}


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, clock) -> FakeRedis:
    from laim_web.shared_state import laim_shared_module

    redis_fake = FakeRedis(clock=lambda: clock["now"])
    monkeypatch.setattr(laim_shared_module, "_TEST_CLIENT", redis_fake)
    monkeypatch.setattr(laim_shared_module, "_retry_sleep", lambda _s: None)
    return redis_fake


@pytest.fixture
def middleware(monkeypatch: pytest.MonkeyPatch):
    """Middleware falso: refresh y permisos. ``mode`` cambia la respuesta."""
    from laim_web.adapters import laim_api_client

    state = {"mode": "ok", "refresh_calls": 0}
    monkeypatch.setattr(laim_api_client, "_retry_sleep", lambda _s: None)
    monkeypatch.setattr(laim_api_client, "_retry_jitter", lambda a, b: 0.0)

    def handler(request: httpx.Request) -> httpx.Response:
        now = int(time.time())
        if request.url.path.endswith("/laim/refresh-token"):
            state["refresh_calls"] += 1
            if state["mode"] == "rejected":
                return httpx.Response(401, json={"detail": "Sesión revocada"})
            if state["mode"] == "down":
                return httpx.Response(503, json={"detail": "caído"})
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "access_token": "access-res-0123456789",
                    "session_token": "session-res-0123456789",
                    "access_expires_at": now + 900,
                    "session_expires_at": now + 2700,
                },
            )
        if "/laim/session/permissions" in request.url.path:
            return httpx.Response(200, json={"success": True, "permissions": {"folder_read": True}})
        return httpx.Response(404, json={})

    monkeypatch.setattr(laim_api_client, "_http_transport", httpx.MockTransport(handler))
    return state


def _seed_session(fake: FakeRedis, session_id: str = "sess-1") -> None:
    now = int(time.time())
    fake.setex(
        f"laim:session_tokens:{session_id}",
        2700,
        json.dumps(
            {
                "access_token": "access-old-0123456789",
                "session_token": "session-old-0123456789",
                "access_expires_at": now + 300,
                "session_expires_at": now + 2000,
                "updated_at": "2026-12-07T10:00:00",
            }
        ),
    )


PROFILE = {
    "user_id": 7,
    "organization_id": 1,
    "identity_type_id": 3,
    "user_name": "ana",
    "user_email": "ana@example.com",
    "user_mobile": "",
}


def _issue(fake, clock, ua: str = UA, session_id: str = "sess-1") -> str:
    from laim_web import session_resume

    _seed_session(fake, session_id)
    resume_id, _h, _n = session_resume.store_resume(
        session_id, ua, PROFILE, int(clock["now"]) + 2000, clock["now"]
    )
    return resume_id


# ---------------------------------------------------------------------------
# Almacenamiento: hash, TTL, nonce de un solo uso
# ---------------------------------------------------------------------------


def test_store_keeps_only_the_hash_and_ttl_is_session_lifetime(fake, clock) -> None:
    from laim_web import session_resume

    resume_id, resume_hash, nonce = session_resume.store_resume(
        "sess-1", UA, PROFILE, int(clock["now"]) + 1800, clock["now"]
    )
    assert len(resume_id) == 43  # 256 bits en base64url
    keys = fake.keys("laim:resume:")
    assert keys == [f"laim:resume:{resume_hash}"]
    assert resume_id not in json.dumps(fake._data)  # nunca en claro en Redis
    assert fake.ttl(keys[0]) == 1800
    record = json.loads(fake.get(keys[0]))
    assert record["session_id"] == "sess-1"
    assert record["ua_hash"] == session_resume.ua_hash(UA)
    assert "access_token" not in json.dumps(record)
    data = session_resume.consume_nonce(nonce)
    assert data["resume_id"] == resume_id
    assert session_resume.consume_nonce(nonce) is None  # un solo uso


def test_nonce_expires_after_60s(fake, clock) -> None:
    from laim_web import session_resume

    _rid, _h, nonce = session_resume.store_resume(
        "sess-1", UA, PROFILE, int(clock["now"]) + 1800, clock["now"]
    )
    clock["now"] += 61
    assert session_resume.consume_nonce(nonce) is None


def test_cookie_header_parsing() -> None:
    from laim_web import session_resume

    good = "A" * 43
    header = f"other=1; __Host-laim_resume={good}; laim_cookie_consent=accepted"
    assert session_resume.resume_id_from_cookie_header(header) == good
    assert session_resume.consent_from_cookie_header(header) == "accepted"
    assert session_resume.resume_id_from_cookie_header("__Host-laim_resume=short") == ""
    assert session_resume.resume_id_from_cookie_header("") == ""


def test_set_cookie_has_all_protections() -> None:
    from laim_web import session_resume

    cookie = session_resume.build_set_cookie("A" * 43, 1800)
    for part in ("__Host-laim_resume=", "HttpOnly", "Secure", "SameSite=Strict", "Path=/", "Max-Age=1800"):
        assert part in cookie
    assert "Domain" not in cookie
    clear = session_resume.build_clear_cookie()
    assert "Max-Age=0" in clear and "HttpOnly" in clear


# ---------------------------------------------------------------------------
# attempt_resume: validación, rotación y rechazos
# ---------------------------------------------------------------------------


def test_resume_restores_and_rotates(fake, clock, middleware) -> None:
    from laim_web import session_resume

    resume_id = _issue(fake, clock)
    result = session_resume.attempt_resume(resume_id, UA, clock["now"])
    assert result.ok is True
    assert result.session_id == "sess-1"
    assert result.profile["user_name"] == "ana"
    assert result.tokens["session_token"] == "session-res-0123456789"
    assert result.permissions == {"folder_read": True}
    assert middleware["refresh_calls"] == 1  # validado contra el middleware
    # Rotación: el id usado ya no vale y hay otro.
    assert fake.get(f"laim:resume:{session_resume.hash_id(resume_id)}") is None
    assert result.new_hash and fake.get(f"laim:resume:{result.new_hash}")
    assert result.nonce
    again = session_resume.attempt_resume(resume_id, UA, clock["now"])
    assert again.ok is False and again.reason == "unknown_or_expired"
    stored = json.loads(fake.get("laim:session_tokens:sess-1"))
    assert stored["session_token"] == "session-res-0123456789"


def test_resume_rejected_on_user_agent_mismatch(fake, clock, middleware) -> None:
    from laim_web import session_resume

    resume_id = _issue(fake, clock)
    result = session_resume.attempt_resume(resume_id, OTHER_UA, clock["now"])
    assert result.ok is False and result.reason == "ua_mismatch"
    assert middleware["refresh_calls"] == 0
    # Una cookie usada desde otro navegador queda revocada.
    assert fake.keys("laim:resume:") == []


def test_resume_rejected_when_revoked(fake, clock, middleware) -> None:
    from laim_web import session_resume

    resume_id = _issue(fake, clock)
    session_resume.revoke_resume_hash(session_resume.hash_id(resume_id))
    result = session_resume.attempt_resume(resume_id, UA, clock["now"])
    assert result.ok is False and result.reason == "unknown_or_expired"


def test_resume_rejected_when_session_logged_out(fake, clock, middleware) -> None:
    from laim_web import session_resume

    resume_id = _issue(fake, clock)
    fake.delete("laim:session_tokens:sess-1")
    result = session_resume.attempt_resume(resume_id, UA, clock["now"])
    assert result.ok is False and result.reason == "revoked"
    assert fake.keys("laim:resume:") == []


def test_resume_rejected_when_expired(fake, clock, middleware) -> None:
    from laim_web import session_resume

    resume_id = _issue(fake, clock)
    clock["now"] += 2001  # pasó la vida de la sesión (TTL del resume)
    result = session_resume.attempt_resume(resume_id, UA, clock["now"])
    assert result.ok is False and result.reason == "unknown_or_expired"


def test_resume_rejected_when_backend_rejects(fake, clock, middleware) -> None:
    from laim_web import session_resume

    middleware["mode"] = "rejected"
    resume_id = _issue(fake, clock)
    result = session_resume.attempt_resume(resume_id, UA, clock["now"])
    assert result.ok is False and result.reason == "auth_rejected"
    assert fake.keys("laim:resume:") == []


def test_resume_transient_keeps_the_id(fake, clock, middleware) -> None:
    from laim_web import session_resume

    middleware["mode"] = "down"
    resume_id = _issue(fake, clock)
    result = session_resume.attempt_resume(resume_id, UA, clock["now"])
    assert result.ok is False and result.transient is True
    assert fake.get(f"laim:resume:{session_resume.hash_id(resume_id)}")


# ---------------------------------------------------------------------------
# Estado: consentimiento, hydrate y logout
# ---------------------------------------------------------------------------


async def _drain(gen) -> list:
    return [item async for item in gen]


def _scripts(events) -> list[str]:
    out = []
    for item in events:
        args = getattr(item, "args", ()) or ()
        for _name, value in args:
            text = str(getattr(value, "_js_expr", value))
            out.append(text)
    return out


def test_consent_rejected_creates_nothing(fake) -> None:
    from state_factory import logged_in_state

    from laim_web.laim_state import LaimWebState

    state = logged_in_state()
    events = asyncio.run(_drain(LaimWebState.resume_consent_checked.fn(state, "rejected")))
    assert events == []
    assert fake.keys("laim:resume") == []
    assert state._resume_id_hash == ""
    events = asyncio.run(_drain(LaimWebState.resume_consent_checked.fn(state, "")))
    assert events == []


def test_consent_accepted_creates_id_and_calls_cookie_route(fake) -> None:
    from state_factory import logged_in_state

    from laim_web.laim_state import LaimWebState

    state = logged_in_state()
    events = asyncio.run(_drain(LaimWebState.resume_consent_checked.fn(state, "accepted")))
    assert state._resume_id_hash
    assert fake.get(f"laim:resume:{state._resume_id_hash}")
    joined = " ".join(_scripts(events))
    assert "/api/laim-session/resume-cookie" in joined
    assert "X-Laim-Resume-Nonce" in joined


def test_login_asks_for_consent_before_any_cookie() -> None:
    source = (laimweb_root / "laim_web" / "laim_state.py").read_text(encoding="utf-8")
    post = source.split("def _post_login_events", 1)[1].split("\n    def ", 1)[0]
    assert "READ_CONSENT_SCRIPT" in post
    assert "callback=LaimWebState.resume_consent_checked" in post
    assert "store_resume" not in post


def _anonymous_state(cookie: str, ua: str = UA):
    from state_factory import make_state

    from reflex.istate.data import RouterData

    state = make_state()
    router_data = {
        "headers": {"cookie": cookie, "user-agent": ua},
        "token": "tab-new-0123456789",
    }
    state.router = RouterData.from_router_data(router_data)
    return state


def test_hydrate_with_cookie_resumes_and_rotates(fake, clock, middleware, monkeypatch, caplog) -> None:
    from laim_web import laim_state
    from laim_web.laim_state import LaimWebState

    monkeypatch.setattr(laim_state, "_wall_clock", lambda: clock["now"])
    resume_id = _issue(fake, clock)
    state = _anonymous_state(f"__Host-laim_resume={resume_id}; laim_cookie_consent=accepted")
    first = state.on_page_load()
    assert first is LaimWebState.resume_session_bg or LaimWebState.resume_session_bg in (first or [])
    with caplog.at_level("INFO", logger="laimweb.session"):
        events = asyncio.run(_drain(LaimWebState.resume_session_bg.fn(state)))
    assert state.is_logged_in is True
    assert state.user_name == "ana"
    assert state.session_id == "sess-1"
    assert state.session_token == "session-res-0123456789"
    assert state.can_folder_read is True
    assert state._resume_id_hash and state._resume_id_hash != laim_state.session_resume.hash_id(resume_id)
    assert "/api/laim-session/resume-cookie" in " ".join(_scripts(events))
    assert LaimWebState.auto_renew_tokens_loop in events
    assert "resume ok" in caplog.text
    assert resume_id not in caplog.text
    assert "session-res-0123456789" not in caplog.text


def test_hydrate_with_foreign_user_agent_stays_anonymous(fake, clock, middleware, caplog) -> None:
    from laim_web.laim_state import LaimWebState

    resume_id = _issue(fake, clock)
    state = _anonymous_state(f"__Host-laim_resume={resume_id}", ua=OTHER_UA)
    with caplog.at_level("INFO", logger="laimweb.session"):
        events = asyncio.run(_drain(LaimWebState.resume_session_bg.fn(state)))
    assert state.is_logged_in is False
    assert "resume rejected reason=ua_mismatch" in caplog.text
    assert "/api/laim-session/resume-cookie/clear" in " ".join(_scripts(events))


def test_hydrate_without_cookie_does_not_try(fake) -> None:
    state = _anonymous_state("laim_cookie_consent=rejected")
    assert state.on_page_load() is None


def test_logout_revokes_resume_and_expires_cookie(fake, clock, monkeypatch) -> None:
    from state_factory import logged_in_state

    from laim_web import session_resume
    from laim_web.adapters import laim_api_client

    monkeypatch.setattr(laim_api_client, "laim_logout", lambda *_a: {"success": True})
    _rid, resume_hash, _n = session_resume.store_resume(
        "sess-1", UA, PROFILE, int(clock["now"]) + 1800, clock["now"]
    )
    state = logged_in_state(_resume_id_hash=resume_hash)
    events = state.handle_logout()
    assert fake.get(f"laim:resume:{resume_hash}") is None
    assert state._resume_id_hash == ""
    assert "/api/laim-session/resume-cookie/clear" in " ".join(_scripts(events))


def test_renewal_refreshes_resume_ttl(fake, clock, monkeypatch) -> None:
    from laim_web import session_resume

    _rid, resume_hash, _n = session_resume.store_resume(
        "sess-1", UA, PROFILE, int(clock["now"]) + 100, clock["now"]
    )
    session_resume.refresh_resume_ttl(resume_hash, int(clock["now"]) + 2700, clock["now"])
    assert fake.ttl(f"laim:resume:{resume_hash}") == 2700


# ---------------------------------------------------------------------------
# Rutas HTTP
# ---------------------------------------------------------------------------


def _app():
    from starlette.applications import Starlette

    from laim_web import session_resume

    app = Starlette()

    class _Holder:
        _api = app

    session_resume.register_routes(_Holder)
    return app


def _client():
    from starlette.testclient import TestClient

    return TestClient(_app(), base_url="https://laim.test")


def test_route_sets_cookie_once_with_nonce(fake, clock) -> None:
    from laim_web import session_resume

    resume_id, _h, nonce = session_resume.store_resume(
        "sess-1", UA, PROFILE, int(clock["now"]) + 1800, clock["now"]
    )
    client = _client()
    headers = {
        "X-Laim-Resume-Nonce": nonce,
        "User-Agent": UA,
        "Cookie": "laim_cookie_consent=accepted",
        "Origin": "https://laim.test",
        "Sec-Fetch-Site": "same-origin",
    }
    response = client.post(session_resume.ROUTE_SET_COOKIE, headers=headers)
    assert response.status_code == 204
    set_cookie = response.headers["set-cookie"]
    assert f"__Host-laim_resume={resume_id}" in set_cookie
    for part in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/"):
        assert part in set_cookie
    assert response.content == b""
    # El nonce no se puede reutilizar.
    assert client.post(session_resume.ROUTE_SET_COOKIE, headers=headers).status_code == 403


def test_route_refuses_without_consent_or_cross_site(fake, clock) -> None:
    from laim_web import session_resume

    _rid, _h, nonce = session_resume.store_resume(
        "sess-1", UA, PROFILE, int(clock["now"]) + 1800, clock["now"]
    )
    client = _client()
    base = {"X-Laim-Resume-Nonce": nonce, "User-Agent": UA}
    no_consent = client.post(session_resume.ROUTE_SET_COOKIE, headers=base)
    assert no_consent.status_code == 403
    assert "set-cookie" not in no_consent.headers
    cross = client.post(
        session_resume.ROUTE_SET_COOKIE,
        headers={**base, "Cookie": "laim_cookie_consent=accepted", "Sec-Fetch-Site": "cross-site"},
    )
    assert cross.status_code == 403
    other_origin = client.post(
        session_resume.ROUTE_SET_COOKIE,
        headers={**base, "Cookie": "laim_cookie_consent=accepted", "Origin": "https://evil.test"},
    )
    assert other_origin.status_code == 403
    other_ua = client.post(
        session_resume.ROUTE_SET_COOKIE,
        headers={**base, "Cookie": "laim_cookie_consent=accepted", "User-Agent": OTHER_UA},
    )
    assert other_ua.status_code == 403


def test_route_clear_expires_and_revokes(fake, clock) -> None:
    from laim_web import session_resume

    resume_id, resume_hash, _n = session_resume.store_resume(
        "sess-1", UA, PROFILE, int(clock["now"]) + 1800, clock["now"]
    )
    response = _client().post(
        session_resume.ROUTE_CLEAR_COOKIE,
        headers={"Cookie": f"__Host-laim_resume={resume_id}"},
    )
    assert response.status_code == 204
    assert "Max-Age=0" in response.headers["set-cookie"]
    assert fake.get(f"laim:resume:{resume_hash}") is None


def test_app_registers_the_routes() -> None:
    source = (laimweb_root / "laim_web" / "laim_web.py").read_text(encoding="utf-8")
    assert "session_resume.register_routes(app)" in source
