"""Notas internas de tickets: validación, solo operador, nunca al usuario."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_HERE = Path(__file__).resolve().parents[1]

SENTINEL = "eyJTRU5USU5FTF9BVVRIT1JJWkFUSU9OIjoxfQ.c2lnbmF0dXJhLWRlLXBydWViYS1zZW50aW5lbGE"


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


def _load(file_name: str, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, _HERE / file_name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _service(repo):
    module = _load("laim_ticket_notes_service.py", "laim_ticket_notes_service_test")
    return module.LaimTicketNotesService(repository=repo)


def _payload(**over):
    base = {
        "autor": "operador",
        "actor": "perico@silicon",
        "tipo": "recovery_mail",
        "texto": "Correo de recuperación enviado a ana@example.com.",
        "metadatos": {
            "request_id": "r1",
            "scope": "summary",
            "expires_at": "2026-12-18T10:00:00Z",
            "key_id": "k1",
            "serial_masked": "2-ABCD-••••-••••-TUVWXYZ",
        },
        "source_ref": "recovery:r1:m1",
        "gmail_message_id": "m1",
        "gmail_thread_id": "t1",
    }
    base.update(over)
    return base


def _repo_ok():
    repo = MagicMock()
    repo.ticket_exists.return_value = True
    repo.add_note.return_value = (
        {
            "id": 5,
            "ticket_id": 42,
            "autor": "operador",
            "actor_name": "perico@silicon",
            "tipo": "recovery_mail",
            "texto": "x",
            "metadatos": {"scope": "summary"},
            "source_ref": "recovery:r1:m1",
            "gmail_message_id": "m1",
            "gmail_thread_id": "t1",
            "created_at": "2026-12-16 10:00:00",
        },
        True,
    )
    repo.list_notes.return_value = []
    return repo


def test_add_note_stores_metadata_and_gmail_reference() -> None:
    repo = _repo_ok()
    result = _service(repo).add_note(42, _payload())
    assert result["success"] is True
    assert result["created"] is True
    assert result["note"]["gmail_message_id"] == "m1"
    kwargs = repo.add_note.call_args.kwargs
    assert kwargs["metadatos"]["serial_masked"].count("•") >= 1
    assert kwargs["source_ref"] == "recovery:r1:m1"


@pytest.mark.parametrize(
    "metadatos",
    [
        {"authorization": "x"},
        {"autorizacion": "x"},
        {"private_key": "x"},
        {"support_secret": "x"},
        {"password": "x"},
        {"token": "x"},
        {"mail_body": "x"},
        {"cuerpo": "x"},
        {"serial": "2-ABCD-EFGH-IJKL-MNOPQRS-TUVWXYZ"},
        {"serial_masked": "2-ABCD-EFGH-IJKL-MNOPQRS-TUVWXYZ"},
        {"request_id": SENTINEL},
        {"nested": {"a": 1}},
    ],
)
def test_forbidden_metadata_is_rejected(metadatos) -> None:
    repo = _repo_ok()
    result = _service(repo).add_note(42, _payload(metadatos=metadatos))
    assert result["success"] is False
    assert result["http_status"] == 400
    repo.add_note.assert_not_called()


def test_text_carrying_an_authorization_is_rejected() -> None:
    repo = _repo_ok()
    result = _service(repo).add_note(42, _payload(texto=f"autorización: {SENTINEL}"))
    assert result["success"] is False
    repo.add_note.assert_not_called()


@pytest.mark.parametrize(
    "over",
    [
        {"tipo": "otro"},
        {"autor": "usuario"},
        {"texto": ""},
        {"texto": "x" * 501},
        {"actor": ""},
        {"metadatos": "no es un objeto"},
        {"metadatos": {f"k{i}": "v" for i in range(31)}},
    ],
)
def test_invalid_payload_is_rejected(over) -> None:
    repo = _repo_ok()
    result = _service(repo).add_note(42, _payload(**over))
    assert result["success"] is False and result["http_status"] == 400
    repo.add_note.assert_not_called()


def test_manual_note_by_a_technician() -> None:
    repo = _repo_ok()
    result = _service(repo).add_note(
        42,
        {"autor": "tecnico", "actor": "perico@silicon", "tipo": "manual", "texto": "Llamé al usuario."},
    )
    assert result["success"] is True
    kwargs = repo.add_note.call_args.kwargs
    assert kwargs["tipo"] == "manual" and kwargs["source_ref"] is None


def test_unknown_ticket_is_404() -> None:
    repo = _repo_ok()
    repo.add_note.return_value = (None, False)
    repo.ticket_exists.return_value = False
    assert _service(repo).add_note(7, _payload())["http_status"] == 404
    assert _service(repo).list_notes(7)["http_status"] == 404


def test_a_note_never_notifies_the_user() -> None:
    """La nota no pasa por LaimTicketsService: no crea avisos ni toca el hilo."""
    source = (_HERE / "laim_ticket_notes_service.py").read_text(encoding="utf-8")
    assert "_notify" not in source
    assert "add_notification" not in source
    assert "laim_ticket_mensajes" not in source


def test_user_views_never_carry_notes() -> None:
    """Detalle, listado y avisos del usuario: ni la tabla ni las claves de notas."""
    tickets = _load("laim_tickets_service.py", "laim_tickets_service_notes_test")
    repo = MagicMock()
    repo.get_ticket.return_value = {
        "id": 42,
        "user_id": 9,
        "user_name": "ana",
        "user_email": "ana@example.com",
        "estado_clave": "en_curso",
        "estado_nombre": "En curso",
        "edition": "community_edition",
        "subject": "s",
        "body": "b",
    }
    repo.list_messages.return_value = []
    repo.list_events.return_value = []
    repo.list_tickets.return_value = [repo.get_ticket.return_value]
    repo.list_pending_notifications.return_value = []
    service = tickets.LaimTicketsService(repository=repo)
    detail = service.get_my_ticket(42, 9)
    assert set(detail) == {"success", "ticket", "messages", "events"}
    for result in (detail, service.list_my_tickets(9), service.list_my_notifications(9)):
        flat = repr(result).lower()
        assert "nota" not in flat and "notes" not in flat and "gmail" not in flat
    for name in ("laim_tickets_service.py", "router_laim_tickets.py"):
        text = (_HERE / name).read_text(encoding="utf-8")
        assert "notas_internas" not in text and "/notes" not in text, name
