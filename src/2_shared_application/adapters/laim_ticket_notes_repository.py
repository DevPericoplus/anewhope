"""Repositorio MariaDB de notas internas de tickets (migración 038).

Solo lo usan las rutas de operador (support_ops). Las rutas del usuario
(/laim/tickets*) usan LaimTicketsRepository, que no conoce esta tabla: el
usuario nunca ve una nota interna.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

NOTES_TABLE = "laim_ticket_notas_internas"
TICKETS_TABLE = "laim_tickets"

_NOTE_COLUMNS = """
    id, ticket_id, autor, actor_name, tipo, texto, metadatos, source_ref,
    gmail_message_id, gmail_thread_id, created_at
"""


class LaimTicketNotesRepository:
    """Persistencia de las notas internas de un ticket."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._logger = logging.getLogger("LaimTicketNotesRepository")

    def ticket_exists(self, ticket_id: int) -> bool:
        with self._engine.connect() as conn:
            row = conn.execute(
                text(f"SELECT id FROM {TICKETS_TABLE} WHERE id = :ticket_id"),
                {"ticket_id": int(ticket_id)},
            ).fetchone()
        return row is not None

    def add_note(
        self,
        ticket_id: int,
        autor: str,
        actor_name: str,
        tipo: str,
        texto: str,
        metadatos: dict[str, Any] | None,
        source_ref: str | None,
        gmail_message_id: str | None,
        gmail_thread_id: str | None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Inserta la nota. Con source_ref ya guardada devuelve la existente.

        Devuelve (nota, creada). (None, False) si el ticket no existe.
        """
        params = {
            "ticket_id": int(ticket_id),
            "autor": autor,
            "actor_name": actor_name[:128],
            "tipo": tipo,
            "texto": texto,
            "metadatos": json.dumps(metadatos or {}, ensure_ascii=False, sort_keys=True),
            "source_ref": source_ref or None,
            "gmail_message_id": gmail_message_id or None,
            "gmail_thread_id": gmail_thread_id or None,
        }
        with self._engine.begin() as conn:
            exists = conn.execute(
                text(f"SELECT id FROM {TICKETS_TABLE} WHERE id = :ticket_id"),
                {"ticket_id": params["ticket_id"]},
            ).fetchone()
            if exists is None:
                return None, False
            if params["source_ref"]:
                existing = self._fetch_by_ref(conn, params["ticket_id"], params["source_ref"])
                if existing is not None:
                    return existing, False
            result = conn.execute(
                text(
                    f"""
                    INSERT INTO {NOTES_TABLE} (
                        ticket_id, autor, actor_name, tipo, texto, metadatos,
                        source_ref, gmail_message_id, gmail_thread_id
                    ) VALUES (
                        :ticket_id, :autor, :actor_name, :tipo, :texto, :metadatos,
                        :source_ref, :gmail_message_id, :gmail_thread_id
                    )
                    """
                ),
                params,
            )
            note_id = int(result.lastrowid)
            row = conn.execute(
                text(f"SELECT {_NOTE_COLUMNS} FROM {NOTES_TABLE} WHERE id = :id"),
                {"id": note_id},
            ).mappings().fetchone()
        return (self._row(row) if row else None), True

    def list_notes(self, ticket_id: int) -> list[dict[str, Any]]:
        """Notas del ticket, de la más antigua a la más nueva."""
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    f"""
                    SELECT {_NOTE_COLUMNS}
                    FROM {NOTES_TABLE}
                    WHERE ticket_id = :ticket_id
                    ORDER BY created_at ASC, id ASC
                    """
                ),
                {"ticket_id": int(ticket_id)},
            ).mappings().fetchall()
        return [self._row(row) for row in rows]

    def _fetch_by_ref(self, conn: Any, ticket_id: int, source_ref: str) -> dict[str, Any] | None:
        row = conn.execute(
            text(
                f"""
                SELECT {_NOTE_COLUMNS}
                FROM {NOTES_TABLE}
                WHERE ticket_id = :ticket_id AND source_ref = :source_ref
                """
            ),
            {"ticket_id": ticket_id, "source_ref": source_ref},
        ).mappings().fetchone()
        return self._row(row) if row else None

    def _row(self, row: Any) -> dict[str, Any]:
        item = dict(row)
        raw = item.get("metadatos")
        try:
            item["metadatos"] = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            self._logger.warning("Metadatos ilegibles en la nota %s", item.get("id"))
            item["metadatos"] = {}
        return item
