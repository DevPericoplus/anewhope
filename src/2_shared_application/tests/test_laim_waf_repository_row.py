"""_row del repositorio del WAF: los agregados de MariaDB salen como números.

silicon, 2026-12-22: SUM(CASE ...) de attackers() llega de MariaDB como
DECIMAL, _row lo dejaba como Decimal y el JSON de backend_core lo enviaba como
texto ("1"); laim_maintenance (Security level 3) no podía leer la lista de
atacantes («cannot unmarshal string into ... bloqueadas of type int»).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

_FILE = Path(__file__).resolve().parents[1] / "adapters" / "laim_waf_repository.py"


def _load():
    pytest = __import__("pytest")
    pytest.importorskip("sqlalchemy")
    spec = importlib.util.spec_from_file_location("laim_waf_repository_under_test", _FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _Row:
    def __init__(self, **kw):
        self._mapping = kw


def test_sum_from_mariadb_is_an_int_and_serializes_as_a_number() -> None:
    repo = _load()
    out = repo._row(_Row(ip="192.168.64.1", eventos=1, bloqueadas=Decimal("0"), sospechosas=Decimal("1"),
                         ultimo=datetime(2026, 12, 22, 18, 2, 30)))
    assert out["bloqueadas"] == 0 and type(out["bloqueadas"]) is int
    assert out["sospechosas"] == 1 and type(out["sospechosas"]) is int
    assert json.loads(json.dumps(out))["sospechosas"] == 1
    assert out["ultimo"] == "2026-12-22T18:02:30Z"


def test_a_non_integral_decimal_is_a_float() -> None:
    repo = _load()
    out = repo._row(_Row(media=Decimal("2.5")))
    assert out["media"] == 2.5 and type(out["media"]) is float
