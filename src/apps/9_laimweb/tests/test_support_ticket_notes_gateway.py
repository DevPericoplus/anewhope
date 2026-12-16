"""Notas internas en laimweb: solo la puerta /api/support (JWT + AES), nunca el usuario."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from laim_web import support_gateway

_WEB = Path(__file__).resolve().parents[1] / "laim_web"
_SECRET = "secreto-de-prueba-de-soporte-0123456789"


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LAIM_SUPPORT_SECRET", _SECRET)
    calls: list[tuple[str, str, dict | None]] = []

    def fake_forward(method, path, authorization="", payload=None):
        calls.append((method, path, payload))
        return {"success": True, "items": []}

    monkeypatch.setattr(support_gateway, "laim_support_forward", fake_forward)
    app = Starlette(
        routes=[
            Route(
                "/api/support/tickets/{ticket_id:int}/notes",
                support_gateway.support_ticket_notes,
                methods=["GET", "POST"],
            )
        ]
    )
    return TestClient(app), calls


def _headers() -> dict[str, str]:
    token = support_gateway.mint_support_token(_SECRET)
    return {
        "Authorization": f"Bearer {token}",
        "X-Laim-Caller": "laim_maintenance",
        "X-Client-App": "laim_maintenance",
    }


def test_notes_need_the_support_caller(client) -> None:
    http, calls = client
    assert http.get("/api/support/tickets/42/notes").status_code == 401
    session_like = {"Authorization": "Bearer sesion-de-usuario", "X-Client-App": "laimweb"}
    assert http.get("/api/support/tickets/42/notes", headers=session_like).status_code == 401
    assert calls == []


def test_notes_body_must_be_encrypted_and_answer_is_encrypted(client) -> None:
    http, calls = client
    plain = http.post("/api/support/tickets/42/notes", json={"texto": "x"}, headers=_headers())
    assert plain.status_code == 400
    assert calls == []
    envelope = support_gateway.encrypt_support_payload({"texto": "hola", "tipo": "manual"}, _SECRET)
    sent = http.post("/api/support/tickets/42/notes", json=envelope, headers=_headers())
    assert sent.status_code == 200 and "enc" in sent.json()
    assert calls == [("POST", "/laim/support/tickets/42/notes", {"texto": "hola", "tipo": "manual"})]
    listed = http.get("/api/support/tickets/42/notes", headers=_headers())
    assert listed.status_code == 200 and "enc" in listed.json()
    assert calls[-1][:2] == ("GET", "/laim/support/tickets/42/notes")


def test_user_side_of_laimweb_never_asks_for_notes() -> None:
    """Cliente, estado y componentes del usuario: ninguna llamada a notas de ticket."""
    pattern = re.compile(r"tickets[^\n]*/notes|notas_internas")
    allowed = {"support_gateway.py", "laim_web.py"}
    offenders = [
        str(path.relative_to(_WEB))
        for path in _WEB.rglob("*.py")
        if path.name not in allowed and pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
