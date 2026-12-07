"""Aviso de cookies: ids fijos (laim_qa), textos en español y enlace del pie."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

laimweb_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(laimweb_root))


@pytest.fixture(autouse=True)
def _mock_storage_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_MODE", "mock")


def test_banner_ids_are_exact() -> None:
    """laim_qa busca estos ids tal cual: no cambiarlos."""
    from laim_web import cookie_consent

    assert cookie_consent.BANNER_ID == "cookie-consent-banner"
    assert cookie_consent.ACCEPT_ID == "cookie-consent-accept"
    assert cookie_consent.REJECT_ID == "cookie-consent-reject"
    script = cookie_consent.COOKIE_CONSENT_SCRIPT
    assert "el.id = 'cookie-consent-banner'" in script
    assert "accept.id = 'cookie-consent-accept'" in script
    assert "reject.id = 'cookie-consent-reject'" in script


def test_banner_texts_are_spanish() -> None:
    from laim_web import cookie_consent

    script = cookie_consent.COOKIE_CONSENT_SCRIPT
    assert 'accept.textContent = "Aceptar"' in script
    assert 'reject.textContent = "Rechazar"' in script
    assert "Más información" in script
    assert "sesión" in cookie_consent.TEXT_BODY
    assert "nunca tu contraseña" in cookie_consent.TEXT_BODY
    for word in ("HttpOnly", "Secure", "SameSite=Strict", "12 meses", "«Cookies»"):
        assert word in cookie_consent.TEXT_MORE


def test_choice_is_remembered_for_12_months() -> None:
    from laim_web import cookie_consent

    script = cookie_consent.COOKIE_CONSENT_SCRIPT
    assert 'var NAME = "laim_cookie_consent"' in script
    assert f"var MAX_AGE = {365 * 24 * 3600}" in script
    assert "choose('accepted')" in script and "choose('rejected')" in script
    # Solo aparece si todavía no hay elección.
    assert "if (!read()) { show(); }" in script


def test_reject_drops_any_resume_cookie() -> None:
    from laim_web import cookie_consent

    script = cookie_consent.COOKIE_CONSENT_SCRIPT
    reject_branch = script.split("if (value === 'rejected')", 1)[1].split("}", 1)[0]
    assert "fetch(CLEAR_URL" in reject_branch
    assert 'var CLEAR_URL = "/api/laim-session/resume-cookie/clear"' in script


def test_script_is_balanced() -> None:
    """Sin node en el entorno: al menos llaves y paréntesis equilibrados."""
    from laim_web import cookie_consent

    script = re.sub(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"", "''", cookie_consent.COOKIE_CONSENT_SCRIPT)
    assert script.count("{") == script.count("}")
    assert script.count("(") == script.count(")")


def test_banner_is_in_every_page_head_and_footer_link() -> None:
    app_source = (laimweb_root / "laim_web" / "laim_web.py").read_text(encoding="utf-8")
    assert "cookie_consent_head_component()" in app_source
    for rel in ("pages/index.py", "components/portal_shell.py"):
        source = (laimweb_root / "laim_web" / rel).read_text(encoding="utf-8")
        assert "cookie_settings_link(" in source, rel


def test_footer_link_component_has_open_id() -> None:
    from laim_web.cookie_consent import cookie_settings_link

    rendered = str(cookie_settings_link("#fff", "12px").render())
    assert "cookie-consent-open" in rendered
    assert "Cookies" in rendered
