"""Rutas de notas internas: solo support_ops (laim_maintenance)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

_HERE = Path(__file__).resolve().parents[1]
_SECRET = "secreto-de-prueba-de-soporte-0123456789"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")
    monkeypatch.setenv("LAIM_SUPPORT_SECRET", _SECRET)


class _FakeNotes:
    def __init__(self) -> None:
        self.added: list[tuple[int, dict]] = []

    def list_notes(self, ticket_id: int) -> dict:
        if ticket_id != 42:
            return {"success": False, "error": "Ticket no encontrado.", "http_status": 404}
        return {"success": True, "items": [{"id": 1, "ticket_id": 42, "texto": "x"}]}

    def add_note(self, ticket_id: int, payload: dict) -> dict:
        self.added.append((ticket_id, payload))
        if payload.get("tipo") == "otro":
            return {"success": False, "error": "tipo de nota no válido", "http_status": 400}
        return {"success": True, "created": True, "note": {"id": 2, "ticket_id": ticket_id}}


def _client():
    spec = importlib.util.spec_from_file_location(
        "router_laim_tickets_ops_notes_test", _HERE / "router_laim_tickets_ops.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["router_laim_tickets_ops_notes_test"] = module
    spec.loader.exec_module(module)
    fake = _FakeNotes()
    module._notes_service = fake
    app = FastAPI()
    app.include_router(module.router)
    auth = sys.modules["laim_support_auth_tickets_ops"]
    token = auth.mint_support_token(_SECRET)
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Laim-Caller": "laim_maintenance",
        "X-Client-App": "laim_maintenance",
    }
    return TestClient(app), headers, fake


def test_notes_require_the_support_caller() -> None:
    client, _, fake = _client()
    assert client.get("/laim/support/tickets/42/notes").status_code == 401
    user_like = {"Authorization": "Bearer abc", "X-Client-App": "laimweb"}
    assert client.get("/laim/support/tickets/42/notes", headers=user_like).status_code == 401
    assert client.post("/laim/support/tickets/42/notes", json={}, headers=user_like).status_code == 401
    assert fake.added == []


def test_list_and_add_notes_as_operator() -> None:
    client, headers, fake = _client()
    listed = client.get("/laim/support/tickets/42/notes", headers=headers)
    assert listed.status_code == 200 and listed.json()["items"][0]["ticket_id"] == 42
    added = client.post(
        "/laim/support/tickets/42/notes",
        json={"autor": "tecnico", "actor": "perico", "tipo": "manual", "texto": "hola"},
        headers=headers,
    )
    assert added.status_code == 200 and added.json()["note"]["id"] == 2
    assert fake.added[0][0] == 42


def test_errors_keep_their_status() -> None:
    client, headers, _ = _client()
    assert client.get("/laim/support/tickets/7/notes", headers=headers).status_code == 404
    bad = client.post(
        "/laim/support/tickets/42/notes",
        json={"autor": "tecnico", "actor": "perico", "tipo": "otro", "texto": "hola"},
        headers=headers,
    )
    assert bad.status_code == 400
