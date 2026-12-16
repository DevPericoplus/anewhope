"""Notas internas de los tickets de soporte LAIM (migración 038).

Decisión del usuario (2026-12-16): cualquier técnico que abra un ticket ve qué
se le envió al usuario; el usuario **nunca** ve estas notas. Solo las usan las
rutas de operador (router_laim_tickets_ops, support_ops + AES). No pasan por
LaimTicketsService: no crean avisos ni entran en el hilo público.

Una nota guarda metadatos y la referencia al correo del buzón soporte@laim.app
(gmail_message_id, gmail_thread_id). Nunca la autorización, el cuerpo del
correo, un secreto ni la serie completa: se rechazan aquí aunque el cliente ya
los quite.
"""

from __future__ import annotations

import importlib.util
import logging
import re
import sys
from pathlib import Path
from typing import Any

_logger = logging.getLogger(__name__)


def _load_module(relative_path: str, module_name: str) -> Any:
    module_path = Path(__file__).resolve().parents[3] / relative_path
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"No se pudo cargar {relative_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


NOTE_TIPOS = frozenset({"recovery_mail", "manual"})
NOTE_AUTORES = frozenset({"operador", "tecnico"})
MAX_TEXTO = 500
MAX_ACTOR = 128
MAX_META_KEYS = 30
MAX_META_VALUE = 300
MAX_REF = 191
MAX_GMAIL_ID = 64

# Fragmentos de nombre de clave que nunca van en una nota (en minúsculas).
FORBIDDEN_META_FRAGMENTS = (
    "authorization",
    "autorizacion",
    "autorización",
    "secret",
    "secreto",
    "private",
    "privada",
    "password",
    "contraseña",
    "token",
    "body",
    "cuerpo",
    "content",
    "contenido",
)

# Algo con forma de autorización firmada (base64url.base64url, larga) o de
# clave: no se guarda aunque venga en un campo permitido.
_SIGNED_BLOB = re.compile(r"[A-Za-z0-9_-]{24,}\.[A-Za-z0-9_-]{24,}")
_GMAIL_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MASK = "•"


class NoteValidationError(ValueError):
    """La nota no se guarda: dato no válido o prohibido."""


def _check_text(name: str, value: str) -> None:
    if _SIGNED_BLOB.search(value):
        raise NoteValidationError(f"{name}: parece una autorización o una clave; no se guarda en una nota")


def validate_metadata(raw: Any) -> dict[str, Any]:
    """Metadatos planos y cortos, sin claves prohibidas ni serie en claro."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise NoteValidationError("metadatos: tiene que ser un objeto")
    if len(raw) > MAX_META_KEYS:
        raise NoteValidationError(f"metadatos: como mucho {MAX_META_KEYS} campos")
    clean: dict[str, Any] = {}
    for key, value in raw.items():
        name = str(key).strip()
        lower = name.lower()
        if not name or len(name) > 64:
            raise NoteValidationError("metadatos: nombre de campo no válido")
        if any(fragment in lower for fragment in FORBIDDEN_META_FRAGMENTS):
            raise NoteValidationError(f"metadatos: el campo «{name}» no puede ir en una nota")
        if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
            clean[name] = value
            continue
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            joined = ",".join(value)
            if len(joined) > MAX_META_VALUE:
                raise NoteValidationError(f"metadatos: «{name}» es demasiado largo")
            _check_text(name, joined)
            clean[name] = [str(v) for v in value]
            continue
        if not isinstance(value, str):
            raise NoteValidationError(f"metadatos: «{name}» tiene que ser texto, número o lista de textos")
        if len(value) > MAX_META_VALUE:
            raise NoteValidationError(f"metadatos: «{name}» es demasiado largo")
        _check_text(name, value)
        if "serial" in lower and (lower != "serial_masked" or _MASK not in value):
            raise NoteValidationError("metadatos: la serie solo va enmascarada (serial_masked)")
        clean[name] = value
    return clean


class LaimTicketNotesService:
    """Valida y persiste las notas internas de un ticket."""

    def __init__(self, repository: Any | None = None) -> None:
        resolved = repository
        if resolved is None:
            repo_mod = _load_module(
                "src/2_shared_application/adapters/laim_ticket_notes_repository.py",
                "laim_ticket_notes_repository_svc",
            )
            session_mod = _load_module(
                "src/2_shared_application/adapters/laim_mariadb_session_repository.py",
                "laim_session_repo_ticket_notes",
            )
            storage = _load_module(
                "src/apps/3_backend/4_infrastructure/persistence/storage_adapter.py",
                "laim_storage_ticket_notes",
            )
            engine = session_mod.create_laim_session_engine(storage.load_laim_mariadb_settings())
            resolved = repo_mod.LaimTicketNotesRepository(engine)
        self._repository = resolved

    def list_notes(self, ticket_id: int) -> dict[str, Any]:
        if int(ticket_id) <= 0 or not self._repository.ticket_exists(int(ticket_id)):
            return {"success": False, "error": "Ticket no encontrado.", "http_status": 404}
        items = self._repository.list_notes(int(ticket_id))
        return {"success": True, "items": [self._public(item) for item in items]}

    def add_note(self, ticket_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            fields = self._validate(payload)
        except NoteValidationError as exc:
            return {"success": False, "error": str(exc), "http_status": 400}
        try:
            note, created = self._repository.add_note(ticket_id=int(ticket_id), **fields)
        except Exception as exc:  # noqa: BLE001
            _logger.exception("Error guardando la nota interna del ticket %s: %s", ticket_id, exc)
            return {"success": False, "error": "No se pudo guardar la nota interna.", "http_status": 500}
        if note is None:
            return {"success": False, "error": "Ticket no encontrado.", "http_status": 404}
        return {"success": True, "created": bool(created), "note": self._public(note)}

    @staticmethod
    def _validate(payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise NoteValidationError("cuerpo no válido")
        tipo = str(payload.get("tipo") or "").strip()
        if tipo not in NOTE_TIPOS:
            raise NoteValidationError("tipo de nota no válido")
        autor = str(payload.get("autor") or "").strip()
        if autor not in NOTE_AUTORES:
            raise NoteValidationError("autor de nota no válido")
        actor = str(payload.get("actor") or "").strip()
        if not actor or len(actor) > MAX_ACTOR:
            raise NoteValidationError("falta quién escribe la nota")
        texto = str(payload.get("texto") or "").strip()
        if not texto or len(texto) > MAX_TEXTO:
            raise NoteValidationError(f"el texto de la nota tiene que tener entre 1 y {MAX_TEXTO} caracteres")
        _check_text("texto", texto)
        source_ref = str(payload.get("source_ref") or "").strip() or None
        if source_ref is not None:
            if len(source_ref) > MAX_REF:
                raise NoteValidationError("source_ref demasiado largo")
            _check_text("source_ref", source_ref)
        gmail = {}
        for key in ("gmail_message_id", "gmail_thread_id"):
            value = str(payload.get(key) or "").strip() or None
            if value is not None and not _GMAIL_ID.match(value):
                raise NoteValidationError(f"{key} no válido")
            gmail[key] = value
        return {
            "autor": autor,
            "actor_name": actor,
            "tipo": tipo,
            "texto": texto,
            "metadatos": validate_metadata(payload.get("metadatos")),
            "source_ref": source_ref,
            **gmail,
        }

    @staticmethod
    def _public(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": item.get("id"),
            "ticket_id": item.get("ticket_id"),
            "autor": item.get("autor") or "",
            "actor_name": item.get("actor_name") or "",
            "tipo": item.get("tipo") or "",
            "texto": item.get("texto") or "",
            "metadatos": item.get("metadatos") or {},
            "source_ref": item.get("source_ref") or "",
            "gmail_message_id": item.get("gmail_message_id") or "",
            "gmail_thread_id": item.get("gmail_thread_id") or "",
            "created_at": str(item.get("created_at") or ""),
        }
