"""Paso de renovación de tokens de LAIM Web, fuera del lock del estado.

El bucle de fondo (``LaimWebState.auto_renew_tokens_loop``) hace tres
tiempos en cada vuelta:

1. bajo ``async with self`` copia lo que necesita (``RenewalSnapshot``);
2. sin el lock, en un hilo, ejecuta :func:`run_renewal_step` (Redis y
   middleware, con sus reintentos);
3. bajo ``async with self`` aplica la decisión solo si la sesión sigue
   siendo la misma (``LaimWebState._apply_renewal_decision``).

Solo ``auth_rejected`` y ``session_expired`` cierran la sesión. Un fallo
transitorio (red, timeout, 5xx, 429, Redis caído) la conserva y se
reintenta en la siguiente vuelta.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from laim_web.shared_state import laim_shared_module

logger = logging.getLogger("laimweb.session")

OUTCOME_OK = "ok"
OUTCOME_RENEWED = "renewed"
OUTCOME_ADOPTED = "adopted"
OUTCOME_TRANSIENT = "transient"
OUTCOME_AUTH_REJECTED = "auth_rejected"
OUTCOME_SESSION_EXPIRED = "session_expired"

STOPPING_OUTCOMES = frozenset({OUTCOME_AUTH_REJECTED, OUTCOME_SESSION_EXPIRED})


@dataclass(frozen=True)
class RenewalSnapshot:
    """Lo que la renovación necesita del estado, copiado bajo el lock."""

    session_id: str
    access_token: str
    session_token: str
    access_expires_at: int
    session_expires_at: int
    last_activity: str
    user_id: int = 0
    organization_id: int = 0
    resume_hash: str = ""


@dataclass
class RenewalDecision:
    """Resultado de un paso: qué aplicar al estado bajo el lock."""

    outcome: str
    tokens: dict[str, Any] = field(default_factory=dict)
    detail: str = ""


def _newer(record: dict[str, Any] | None, snap: RenewalSnapshot) -> bool:
    if not record:
        return False
    updated = str(record.get("updated_at") or "")
    return bool(updated) and (not snap.last_activity or updated > snap.last_activity)


def _record_tokens(record: dict[str, Any]) -> dict[str, Any] | None:
    try:
        return {
            "access_token": str(record["access_token"]),
            "session_token": str(record["session_token"]),
            "access_expires_at": int(record["access_expires_at"]),
            "session_expires_at": int(record["session_expires_at"]),
            "updated_at": str(record.get("updated_at") or ""),
        }
    except (KeyError, TypeError, ValueError):
        return None


def _read_record(session_id: str) -> tuple[dict[str, Any] | None, bool]:
    """(registro, leído). ``leído`` False si Redis no respondió."""
    try:
        return laim_shared_module.read_session_tokens(session_id), True
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[LAIM SESSION] redis no disponible al leer tokens sid=%s: %s",
            laim_shared_module.mask_token(session_id),
            type(exc).__name__,
        )
        return None, False


def _persist(snap: RenewalSnapshot, tokens: dict[str, Any]) -> dict[str, Any]:
    """Guarda los tokens nuevos en Redis (fuera del lock)."""
    updated_at = datetime.now().isoformat()
    record = {
        "access_token": tokens["access_token"],
        "session_token": tokens["session_token"],
        "access_expires_at": int(tokens["access_expires_at"]),
        "session_expires_at": int(tokens["session_expires_at"]),
        "updated_at": updated_at,
        "user_id": snap.user_id,
        "organization_id": snap.organization_id,
    }
    try:
        laim_shared_module.write_session_tokens(snap.session_id, record)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[LAIM SESSION] no se pudieron guardar los tokens renovados sid=%s: %s",
            laim_shared_module.mask_token(snap.session_id),
            type(exc).__name__,
        )
    return {**tokens, "updated_at": updated_at}


def _refresh_resume(snap: RenewalSnapshot, session_expires_at: int, now: int) -> None:
    if not snap.resume_hash:
        return
    try:
        from laim_web import session_resume

        session_resume.refresh_resume_ttl(snap.resume_hash, session_expires_at, now=now)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[LAIM SESSION] resume ttl no renovado: %s", type(exc).__name__)


def run_renewal_step(snap: RenewalSnapshot, *, now: int) -> RenewalDecision:
    """Una vuelta de renovación. Hace red y Redis: nunca bajo el lock."""
    from laim_web.adapters.laim_api_client import RENEWAL_THRESHOLD_SECONDS, ensure_valid_tokens

    current = snap
    adopted: dict[str, Any] | None = None
    record, _read_ok = _read_record(snap.session_id)
    if _newer(record, snap):
        adopted = _record_tokens(record or {})
        if adopted:
            current = RenewalSnapshot(
                session_id=snap.session_id,
                access_token=adopted["access_token"],
                session_token=adopted["session_token"],
                access_expires_at=adopted["access_expires_at"],
                session_expires_at=adopted["session_expires_at"],
                last_activity=adopted["updated_at"],
                user_id=snap.user_id,
                organization_id=snap.organization_id,
                resume_hash=snap.resume_hash,
            )

    if current.session_expires_at <= now:
        return RenewalDecision(OUTCOME_SESSION_EXPIRED, detail="session_expired")

    if current.access_expires_at - now >= RENEWAL_THRESHOLD_SECONDS:
        if adopted:
            return RenewalDecision(OUTCOME_ADOPTED, tokens=adopted)
        return RenewalDecision(OUTCOME_OK)

    result = ensure_valid_tokens(
        access_token=current.access_token,
        session_token=current.session_token,
        access_expires_at=current.access_expires_at,
        session_expires_at=current.session_expires_at,
    )
    outcome = result.get("outcome")
    if outcome == "renewed":
        tokens = _persist(current, result)
        _refresh_resume(current, int(result["session_expires_at"]), now)
        return RenewalDecision(OUTCOME_RENEWED, tokens=tokens)
    if outcome == "valid":
        return RenewalDecision(OUTCOME_ADOPTED, tokens=adopted) if adopted else RenewalDecision(OUTCOME_OK)
    if outcome == "expired":
        return RenewalDecision(OUTCOME_SESSION_EXPIRED, detail="session_expired")
    if outcome == "auth_rejected":
        # Otra pestaña pudo rotar el session_token: se relee antes de rendirse.
        again, read_ok = _read_record(snap.session_id)
        if not read_ok:
            return RenewalDecision(OUTCOME_TRANSIENT, detail="redis_unavailable_after_401")
        fresh = _record_tokens(again) if again else None
        if fresh and fresh["session_token"] != current.session_token and fresh["session_expires_at"] > now:
            return RenewalDecision(OUTCOME_ADOPTED, tokens=fresh, detail="rotated_elsewhere")
        return RenewalDecision(OUTCOME_AUTH_REJECTED, detail=str(result.get("error") or ""))
    return RenewalDecision(OUTCOME_TRANSIENT, detail="transient")
