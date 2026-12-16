"""Repositorio de notas internas de tickets (migración 038), con SQLite real."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

_REPO_PATH = Path(__file__).resolve().parents[1] / "adapters" / "laim_ticket_notes_repository.py"
_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "infrastructure"
    / "database"
    / "migrations"
    / "038_laim_ticket_notas_internas.sql"
)


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


def _load():
    name = "laim_ticket_notes_repository_test"
    spec = importlib.util.spec_from_file_location(name, _REPO_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with eng.begin() as conn:
        conn.execute(text("CREATE TABLE laim_tickets (id INTEGER PRIMARY KEY, subject TEXT)"))
        conn.execute(
            text(
                """
                CREATE TABLE laim_ticket_notas_internas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticket_id INTEGER NOT NULL,
                    autor TEXT NOT NULL,
                    actor_name TEXT NOT NULL,
                    tipo TEXT NOT NULL,
                    texto TEXT NOT NULL,
                    metadatos TEXT,
                    source_ref TEXT,
                    gmail_message_id TEXT,
                    gmail_thread_id TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (ticket_id, source_ref)
                )
                """
            )
        )
        conn.execute(text("INSERT INTO laim_tickets (id, subject) VALUES (42, 'asunto')"))
    return eng


def _note(**over):
    base = {
        "ticket_id": 42,
        "autor": "operador",
        "actor_name": "perico@silicon",
        "tipo": "recovery_mail",
        "texto": "Correo de recuperación enviado.",
        "metadatos": {"request_id": "r1", "scope": "summary"},
        "source_ref": "recovery:r1:m1",
        "gmail_message_id": "m1",
        "gmail_thread_id": "t1",
    }
    base.update(over)
    return base


def test_add_and_list_keep_metadata_and_gmail_reference(engine) -> None:
    repo = _load().LaimTicketNotesRepository(engine)
    note, created = repo.add_note(**_note())
    assert created is True
    assert note["ticket_id"] == 42
    assert note["metadatos"] == {"request_id": "r1", "scope": "summary"}
    assert note["gmail_message_id"] == "m1" and note["gmail_thread_id"] == "t1"
    items = repo.list_notes(42)
    assert [i["id"] for i in items] == [note["id"]]
    assert items[0]["metadatos"]["scope"] == "summary"


def test_same_source_ref_returns_the_existing_note(engine) -> None:
    """Un reintento de laim_maintenance no duplica la nota."""
    repo = _load().LaimTicketNotesRepository(engine)
    first, created = repo.add_note(**_note())
    again, created_again = repo.add_note(**_note(texto="otro texto"))
    assert created is True and created_again is False
    assert again["id"] == first["id"]
    assert again["texto"] == "Correo de recuperación enviado."
    assert len(repo.list_notes(42)) == 1


def test_manual_notes_without_source_ref_are_independent(engine) -> None:
    repo = _load().LaimTicketNotesRepository(engine)
    repo.add_note(**_note(source_ref=None, tipo="manual", autor="tecnico", gmail_message_id=None, gmail_thread_id=None))
    repo.add_note(**_note(source_ref=None, tipo="manual", autor="tecnico", gmail_message_id=None, gmail_thread_id=None))
    assert len(repo.list_notes(42)) == 2


def test_unknown_ticket_has_no_note(engine) -> None:
    repo = _load().LaimTicketNotesRepository(engine)
    assert repo.ticket_exists(42) is True
    assert repo.ticket_exists(7) is False
    note, created = repo.add_note(**_note(ticket_id=7))
    assert note is None and created is False


def test_migration_038_is_internal_only_and_idempotent() -> None:
    sql = _MIGRATION.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS `laim_ticket_notas_internas`" in sql
    assert "uk_laim_ticket_notas_source" in sql
    assert "ON DELETE CASCADE" in sql
    assert "el usuario nunca las ve" in sql
    others = [
        p.name
        for p in _MIGRATION.parent.iterdir()
        if p.name.startswith("038_") and p != _MIGRATION
    ]
    assert others == []
