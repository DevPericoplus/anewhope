"""Notas internas de tickets: support_ops 7→8→3 y nunca en las rutas del usuario."""

from __future__ import annotations

import re
from pathlib import Path

_MW = Path(__file__).resolve().parents[1]
_BROKER = Path(__file__).resolve().parents[2] / "8_service_backend"
_CORE = Path(__file__).resolve().parents[2] / "3_backend"
_WEB = Path(__file__).resolve().parents[2] / "9_laimweb"


def test_notes_path_core_to_laimweb() -> None:
    files = {
        _CORE / "router_laim_tickets_ops.py": '"/{ticket_id}/notes"',
        _BROKER / "apibe.py": "/laim/support/tickets/{ticket_id}/notes",
        _MW / "apife.py": "/laim/support/tickets/{ticket_id}/notes",
        _WEB / "laim_web" / "support_gateway.py": "/laim/support/tickets/{ticket_id}/notes",
        _WEB / "laim_web" / "laim_web.py": "/api/support/tickets/{ticket_id:int}/notes",
    }
    for path, needle in files.items():
        assert needle in path.read_text(encoding="utf-8"), path.name


def test_user_ticket_routes_never_reach_notes() -> None:
    """Las rutas /laim/tickets* del usuario (7→8→3) no conocen las notas."""
    for path in (
        _CORE / "router_laim_tickets.py",
        _CORE / "laim_tickets_service.py",
        _MW / "broker_backend_client.py",
        _BROKER / "interfacetocore.py",
    ):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"tickets[^\n]*/notes", text), path.name
        assert "notas_internas" not in text, path.name
    for path in (_MW / "apife.py", _BROKER / "apibe.py"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if "@app." in line and re.search(r"tickets[^\n]*/notes", line):
                assert "/laim/support/tickets/" in line, f"{path.name}: {line}"
