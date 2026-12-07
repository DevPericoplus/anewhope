"""Baja lógica de cuentas de laimweb (laim_qa D00871559da39, usuario 2026-12-07).

Una cuenta dada de baja es ``laim_users.active = 0``. Nunca se borra ni se
anonimiza nada: la fila, su contacto y sus logs siguen ahí. La puede dar de
baja su propio usuario (con la contraseña actual) o un administrador desde
Configuración › General › Usuarios (canal support_ops). Esquema real de 012
más las columnas de 036, Fernet de verdad y SQLite en memoria.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, text

_BACKEND = Path(__file__).resolve().parents[1]
_SHARED = Path(__file__).resolve().parents[3] / "2_shared_application"
_REPO_PATH = _SHARED / "adapters" / "laim_user_repository.py"
_SERVICE_PATH = _BACKEND / "laim_auth_service.py"
_OPS_PATH = _BACKEND / "laim_users_ops_service.py"
_CRYPTO_PATH = _SHARED / "security" / "laim_password_crypto.py"
_MIGRATIONS = Path(__file__).resolve().parents[4] / "infrastructure" / "database" / "migrations"
_MIGRATION_036 = _MIGRATIONS / "036_laim_users_deactivation.sql"

GOOD = "ClaveValida1"
BAD = "ClaveMala99"
MSG_CLOSED = "Esta cuenta está dada de baja. Si quieres recuperarla, contacta con soporte."
MSG_CLOSED_EN = "This account has been closed. If you want it back, contact support."
EVENTS_012 = (
    "login_success",
    "login_failed",
    "logout",
    "password_change",
    "otp_verification",
    "token_refresh",
    "permission_denied",
    "login_attempt",
    "login_blocked",
    "otp_request",
)


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_EVENTS_SQL = ",".join(f"'{e}'" for e in (*EVENTS_012, "account_deactivated"))
_SCHEMA = f"""
CREATE TABLE laim_users (
    user_id INTEGER PRIMARY KEY AUTOINCREMENT,
    organization_id INTEGER NOT NULL,
    identity_type_id INTEGER NOT NULL,
    user_name TEXT NOT NULL UNIQUE,
    user_password TEXT NOT NULL,
    user_email TEXT NOT NULL,
    user_mobile TEXT,
    user_otp TEXT,
    active INTEGER DEFAULT 1,
    blocked INTEGER DEFAULT 0,
    deactivated_at TEXT NULL,
    deactivated_by TEXT NULL
);
CREATE TABLE laim_organizations (
    organization_id INTEGER PRIMARY KEY AUTOINCREMENT,
    organization_name TEXT NOT NULL,
    active INTEGER DEFAULT 1
);
CREATE TABLE laim_user_contact_info (
    user_id INTEGER PRIMARY KEY,
    first_name TEXT,
    sur_name TEXT
);
CREATE TABLE laim_sessions (
    session_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active','inactive','expired','revoked'))
);
CREATE TABLE laim_password_reset_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    token_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT NULL,
    request_ip TEXT NULL
);
CREATE TABLE laim_auth_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT DEFAULT CURRENT_TIMESTAMP,
    user_name TEXT,
    event TEXT NOT NULL CHECK (event IN ({_EVENTS_SQL})),
    status TEXT NOT NULL CHECK (status IN ('success','failure','failed','blocked')),
    ip_address TEXT,
    session_id TEXT,
    user_agent TEXT,
    details TEXT
)
"""


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


class _Env:
    def __init__(self) -> None:
        self.engine = create_engine("sqlite:///:memory:")
        with self.engine.begin() as conn:
            for statement in _SCHEMA.split(";"):
                if statement.strip():
                    conn.execute(text(statement.strip()))
            conn.execute(text("INSERT INTO laim_organizations (organization_name) VALUES ('laim')"))
        self.repo_mod = _load("laim_user_repository_deactivation_test", _REPO_PATH)
        self.crypto = _load("laim_password_crypto_deactivation_test", _CRYPTO_PATH)
        self.svc_mod = _load("laim_auth_service_deactivation_test", _SERVICE_PATH)
        self.ops_mod = _load("laim_users_ops_service_deactivation_test", _OPS_PATH)
        self.repo = self.repo_mod.LaimUserRepository(self.engine)
        self.auth = self.svc_mod.LaimAuthService(user_repo=self.repo, auditoria=MagicMock())
        self.auth._session_service = _fake_session_service()
        self.ops = self.ops_mod.LaimUsersOpsService(user_repo=self.repo)

    def create(self, name: str, identity: int = 4) -> int:
        return self.repo.create_user(
            organization_id=1,
            identity_type_id=identity,
            user_name=name,
            encrypted_password=self.crypto.encrypt_password(GOOD),
            user_email=f"{name}@laim.example",
            user_mobile="+34600111222",
            first_name=name.capitalize(),
            sur_name="Laim",
        )

    def open_session(self, user_id: int, session_id: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text("INSERT INTO laim_sessions (session_id, user_id) VALUES (:s, :u)"),
                {"s": session_id, "u": user_id},
            )

    def session_status(self, session_id: str) -> str:
        with self.engine.connect() as conn:
            return str(
                conn.execute(
                    text("SELECT status FROM laim_sessions WHERE session_id = :s"),
                    {"s": session_id},
                ).scalar()
            )

    def row(self, user_id: int) -> dict:
        with self.engine.connect() as conn:
            return dict(
                conn.execute(
                    text("SELECT * FROM laim_users WHERE user_id = :u"), {"u": user_id}
                ).mappings().fetchone()
            )

    def logs(self, user_name: str) -> list[dict]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT event, status, details FROM laim_auth_logs "
                    "WHERE user_name = :u ORDER BY id"
                ),
                {"u": user_name},
            ).mappings().fetchall()
        return [dict(r) for r in rows]

    def as_session_of(self, user_id: int) -> None:
        """La sesión de laimweb es de ``user_id`` (JWT ya validado)."""
        self.auth.resolve_optional_session_context = MagicMock(
            return_value={"user_id": user_id, "user_name": "", "session_id": "s-own"}
        )


def _fake_session_service() -> MagicMock:
    token_pair = MagicMock()
    token_pair.access_token = "a"
    token_pair.session_token = "s"
    token_pair.access_expires_at = 1
    token_pair.session_expires_at = 2
    token_pair.session_id = "sess-1"
    created = MagicMock()
    created.session.session_id = "sess-1"
    created.token_pair = token_pair
    service = MagicMock()
    service.create_session.return_value = created
    return service


@pytest.fixture
def env() -> _Env:
    return _Env()


# --------------------------------------------------------------------------
# Migración 036
# --------------------------------------------------------------------------


def test_migration_036_adds_columns_idempotently_and_keeps_every_event() -> None:
    sql = _MIGRATION_036.read_text(encoding="utf-8")
    assert "USE `laim_core_db`;" in sql
    assert "`deactivated_at` DATETIME NULL" in sql
    assert "`deactivated_by` VARCHAR(255) NULL" in sql
    # Idempotente: solo añade si information_schema no tiene la columna.
    assert "information_schema.COLUMNS" in sql
    assert "COLUMN_NAME = 'deactivated_at'" in sql
    enum = sql.split("MODIFY COLUMN `event` enum(", 1)[1].split(")", 1)[0]
    for event in (*EVENTS_012, "account_deactivated"):
        assert f"'{event}'" in enum
    lowered = sql.lower()
    for forbidden in ("delete from", "drop table", "drop column", "truncate"):
        assert forbidden not in lowered
    assert not any(
        p.name.startswith("036_") for p in _MIGRATIONS.iterdir() if p != _MIGRATION_036
    )


# --------------------------------------------------------------------------
# Baja por el propio usuario
# --------------------------------------------------------------------------


def test_self_deactivation_needs_the_current_password(env: _Env) -> None:
    ana = env.create("ana")
    env.open_session(ana, "s-own")
    env.as_session_of(ana)
    wrong = env.auth.deactivate_self("acc", "ses", BAD)
    assert wrong == {"success": False, "error": "Contraseña incorrecta"}
    assert env.row(ana)["active"] == 1
    assert env.session_status("s-own") == "active"
    # Un fallo aquí no cuenta para el bloqueo de 5 intentos del login.
    assert env.repo.count_failed_password_attempts("ana") == 0


def test_self_deactivation_keeps_every_datum_and_revokes_sessions(env: _Env) -> None:
    ana = env.create("ana")
    bruno = env.create("bruno")
    env.open_session(ana, "s-own")
    env.open_session(ana, "s-other-device")
    env.open_session(bruno, "s-bruno")
    before = env.row(ana)
    env.as_session_of(ana)
    result = env.auth.deactivate_self("acc", "ses", GOOD)
    assert result["success"] is True
    assert result["message"] == "Tu cuenta se ha dado de baja."
    after = env.row(ana)
    assert after["active"] == 0
    assert after["deactivated_by"] == "self"
    assert after["deactivated_at"]
    for column in ("user_name", "user_email", "user_mobile", "user_password", "blocked"):
        assert after[column] == before[column], column
    with env.engine.connect() as conn:
        contact = conn.execute(
            text("SELECT first_name, sur_name FROM laim_user_contact_info WHERE user_id = :u"),
            {"u": ana},
        ).fetchone()
    assert tuple(contact) == ("Ana", "Laim")
    assert env.session_status("s-own") == "revoked"
    assert env.session_status("s-other-device") == "revoked"
    assert env.session_status("s-bruno") == "active"
    last = env.logs("ana")[-1]
    assert last["event"] == "account_deactivated"
    assert json.loads(last["details"])["by"] == "self"


def test_self_deactivation_without_session_changes_nothing(env: _Env) -> None:
    ana = env.create("ana")
    env.auth.resolve_optional_session_context = MagicMock(return_value={})
    result = env.auth.deactivate_self("", "", GOOD)
    assert result["success"] is False
    assert result.get("http_status") == 401
    assert env.row(ana)["active"] == 1


# --------------------------------------------------------------------------
# Efectos en el login, la recuperación y el alta
# --------------------------------------------------------------------------


def test_closed_account_cannot_log_in(env: _Env) -> None:
    ana = env.create("ana")
    env.repo.deactivate_user(ana, "self")
    good = env.auth.login("ana", GOOD)
    assert good.success is False
    assert good.error == MSG_CLOSED
    env.auth._session_service.create_session.assert_not_called()
    bad = env.auth.login("ana", BAD)
    assert bad.success is False
    assert bad.error == env.svc_mod.MSG_INVALID_CREDENTIALS
    assert env.svc_mod.MSG_ACCOUNT_CLOSED == MSG_CLOSED
    assert env.svc_mod.MSG_ACCOUNT_CLOSED_EN == MSG_CLOSED_EN


def test_wrong_passwords_on_a_closed_account_never_block_it(env: _Env) -> None:
    ana = env.create("ana")
    env.repo.deactivate_user(ana, "self")
    for _ in range(7):
        assert env.auth.login("ana", BAD).error == env.svc_mod.MSG_INVALID_CREDENTIALS
    assert env.row(ana)["blocked"] == 0
    # No suman al contador del bloqueo: ``blocked`` de una baja no se toca.
    assert env.repo.count_failed_password_attempts("ana") == 0
    assert env.auth.login("ana", GOOD).error == MSG_CLOSED


def test_lockout_of_active_accounts_still_works(env: _Env) -> None:
    env.create("ana")
    for _ in range(4):
        env.auth.login("ana", BAD)
    fifth = env.auth.login("ana", BAD)
    assert fifth.error == env.svc_mod.MSG_ACCOUNT_LOCKED


def test_closed_and_blocked_account_says_closed_only_with_the_right_password(env: _Env) -> None:
    ana = env.create("ana")
    env.repo.set_user_blocked("ana", True)
    env.repo.deactivate_user(ana, "self")
    assert env.auth.login("ana", GOOD).error == MSG_CLOSED
    assert env.auth.login("ana", BAD).error == env.svc_mod.MSG_INVALID_CREDENTIALS


def test_password_reset_neither_serves_nor_reactivates_a_closed_account(env: _Env) -> None:
    ana = env.create("ana")
    issued = env.auth.request_password_reset("ana@laim.example")
    assert issued["found"] is True
    env.repo.deactivate_user(ana, "self")
    # Un enlace emitido antes de la baja no cambia la clave ni reactiva.
    confirm = env.auth.confirm_password_reset(issued["token"], "NuevaClave9", "NuevaClave9")
    assert confirm["success"] is False
    assert confirm["error"] == MSG_CLOSED
    assert env.crypto.decrypt_password(env.repo.get_user_by_id(ana).user_password) == GOOD
    assert env.row(ana)["active"] == 0
    # Pedirlo después no emite token (respuesta genérica, sin enumeración).
    again = env.auth.request_password_reset("ana@laim.example")
    assert again == {"accepted": True, "found": False}


def test_deactivation_invalidates_pending_reset_links(env: _Env) -> None:
    ana = env.create("ana")
    issued = env.auth.request_password_reset("ana@laim.example")
    env.open_session(ana, "s-own")
    env.as_session_of(ana)
    assert env.auth.deactivate_self("acc", "ses", GOOD)["success"] is True
    assert env.auth.password_reset_status(issued["token"]) == {"valid": False, "reason": "used"}


def test_register_with_the_same_name_or_email_is_still_rejected(env: _Env) -> None:
    ana = env.create("ana")
    env.repo.deactivate_user(ana, "self")
    env.auth._verify_hcaptcha = MagicMock(return_value=True)
    by_name = env.auth.register("ana", GOOD, GOOD, "otra@laim.example", "Ana Otra")
    by_mail = env.auth.register("ana2", GOOD, GOOD, "ana@laim.example", "Ana Otra")
    assert by_name["success"] is False
    assert by_mail["success"] is False
    assert "ya registrados" in by_name["error"]


# --------------------------------------------------------------------------
# Baja por un administrador (canal support_ops)
# --------------------------------------------------------------------------


def test_admin_deactivates_a_user_and_the_listing_hides_it(env: _Env) -> None:
    admin = env.create("root", identity=1)
    ana = env.create("ana")
    env.create("bruno")
    env.open_session(ana, "s-ana")
    result = env.ops.deactivate_user(ana, requested_by_user_id=admin, requested_by="root")
    assert result["success"] is True
    assert result["message"] == "La cuenta «ana» se ha dado de baja."
    assert env.row(ana)["active"] == 0
    assert env.row(ana)["deactivated_by"] == "root"
    assert env.session_status("s-ana") == "revoked"
    names = [r["user_name"] for r in env.ops.list_users("")["items"]]
    assert names == ["root", "bruno"]
    assert env.ops.list_users("ana")["items"] == []
    detail = env.ops.get_user(ana)
    assert detail["success"] is False
    assert detail["error"] == "Usuario no encontrado"
    last = env.logs("ana")[-1]
    assert last["event"] == "account_deactivated"
    details = json.loads(last["details"])
    assert details["action"] == "operator_deactivate"
    assert details["by"] == "root"


def test_admin_cannot_deactivate_own_account(env: _Env) -> None:
    admin = env.create("root", identity=1)
    result = env.ops.deactivate_user(admin, requested_by_user_id=admin, requested_by="root")
    assert result["success"] is False
    assert "propia cuenta" in result["error"]
    assert env.row(admin)["active"] == 1


@pytest.mark.parametrize("identity", [1, 2])
def test_admin_accounts_cannot_be_deactivated_by_operators(env: _Env, identity: int) -> None:
    admin = env.create("root", identity=1)
    other = env.create("otro_admin", identity=identity)
    result = env.ops.deactivate_user(other, requested_by_user_id=admin, requested_by="root")
    assert result["success"] is False
    assert "administrador" in result["error"]
    assert env.row(other)["active"] == 1


def test_already_closed_or_missing_accounts_are_rejected(env: _Env) -> None:
    ana = env.create("ana")
    env.repo.deactivate_user(ana, "self")
    again = env.ops.deactivate_user(ana, requested_by_user_id=None, requested_by="")
    assert again["success"] is False
    assert "ya está dada de baja" in again["error"]
    assert env.row(ana)["deactivated_by"] == "self"
    missing = env.ops.deactivate_user(999, requested_by_user_id=None, requested_by="")
    assert missing == {"success": False, "error": "Usuario no encontrado"}


def test_operator_without_name_is_recorded_as_soporte(env: _Env) -> None:
    ana = env.create("ana")
    assert env.ops.deactivate_user(ana, requested_by_user_id=None, requested_by="")["success"]
    assert env.row(ana)["deactivated_by"] == "soporte"


def test_operator_password_change_and_status_do_not_reopen_a_closed_account(env: _Env) -> None:
    ana = env.create("ana")
    env.repo.deactivate_user(ana, "self")
    pwd = env.ops.update_password(ana, "NuevaClave9", "NuevaClave9")
    assert pwd["success"] is False
    assert "dada de baja" in pwd["error"]
    assert env.crypto.decrypt_password(env.repo.get_user_by_id(ana).user_password) == GOOD
    status = env.ops.set_blocked(ana, False)
    assert status["success"] is False
    assert "dada de baja" in status["error"]
    assert env.row(ana)["active"] == 0
    assert env.auth.login("ana", GOOD).error == MSG_CLOSED


def test_deactivate_user_never_runs_delete(env: _Env) -> None:
    ana = env.create("ana")
    statements: list[str] = []
    from sqlalchemy import event as sa_event

    @sa_event.listens_for(env.engine, "before_cursor_execute")
    def _spy(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        statements.append(statement.lower())

    env.ops.deactivate_user(ana, requested_by_user_id=None, requested_by="root")
    assert statements
    assert not any(s.lstrip().startswith("delete") for s in statements)
    with env.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM laim_users")).scalar() == 1
