"""Ids del foro guardados tal y como están escritos en su tabla padre (migración 037).

La 017 sembró «general» y la categoría pasó después a «General»; las
subcategorías siguieron con «general». La colación de MariaDB no distingue
mayúsculas (aquí, SQLite con COLLATE NOCASE), así que el foro las contaba bien,
pero laim_qa (comparación exacta) veía «General muestra 41 hilos y suma 32» en
pre (2026-12-07). Regla del usuario: lo mismo en todos los entornos.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

_ROOT = Path(__file__).resolve().parents[4]
_REPO_PATH = _ROOT / "src" / "2_shared_application" / "adapters" / "laim_forum_repository.py"
_MIGRATION = _ROOT / "infrastructure" / "database" / "migrations" / "037_laim_forum_canonical_ids.sql"

_SCHEMA = """
CREATE TABLE laim_forum_categories (
    id TEXT COLLATE NOCASE PRIMARY KEY, nombre TEXT, descripcion TEXT, orden INTEGER DEFAULT 0,
    activa INTEGER DEFAULT 1
);
INSERT INTO laim_forum_categories (id, nombre) VALUES ('General', 'General');
"""


def _repository():
    name = "laim_forum_repository_canonical_test"
    spec = importlib.util.spec_from_file_location(name, _REPO_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module.LaimForumRepository


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("STORAGE_MODE", "mock")
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        for statement in _SCHEMA.split(";"):
            if statement.strip():
                conn.execute(text(statement))
    return engine


def test_a_subcategory_takes_the_stored_spelling_of_its_category(engine) -> None:
    repository = _repository()
    with engine.connect() as conn:
        assert repository._canonical_category_id(conn, "general") == "General"
        assert repository._canonical_category_id(conn, "GENERAL") == "General"
        assert repository._canonical_category_id(conn, "General") == "General"


def test_an_unknown_category_keeps_the_given_id(engine) -> None:
    with engine.connect() as conn:
        assert _repository()._canonical_category_id(conn, "nueva") == "nueva"


def test_the_migration_normalizes_every_forum_reference_and_only_case_differences() -> None:
    sql = _MIGRATION.read_text(encoding="utf-8")
    statements = [s for s in re.split(r";\s*\n", sql) if s.strip().upper().startswith("UPDATE") or "UPDATE `" in s]
    expected = {
        ("laim_forum_subcategories", "categoria_id", "laim_forum_categories"),
        ("laim_forum_threads", "subcategory_id", "laim_forum_subcategories"),
        ("laim_forum_moderators", "subcategory_id", "laim_forum_subcategories"),
        ("laim_forum_bans", "subcategory_id", "laim_forum_subcategories"),
        ("laim_forum_infractions", "subcategory_id", "laim_forum_subcategories"),
        ("laim_forum_moderation_logs", "subcategory_id", "laim_forum_subcategories"),
        ("laim_forum_notifications", "category_id", "laim_forum_categories"),
        ("laim_forum_notifications", "subcategory_id", "laim_forum_subcategories"),
    }
    found = set()
    for statement in statements:
        match = re.search(r"UPDATE `(\w+)` \w+\s+JOIN `(\w+)` \w+ ON \w+\.`(\w+)` = \w+\.`id`", statement)
        assert match, statement
        child, parent, column = match.groups()
        # Idempotente y sin tocar nada más que la diferencia de mayúsculas.
        assert re.search(rf"WHERE BINARY \w+\.`{column}` <> BINARY \w+\.`id`", statement), statement
        found.add((child, column, parent))
    assert found == expected
