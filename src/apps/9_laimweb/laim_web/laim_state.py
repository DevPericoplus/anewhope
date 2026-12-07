"""Estado global de la aplicación LAIM Web.

Hereda de LaimSharedSessionState para sincronizar sesión vía Redis
con prefijo ``laim:``.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
import uuid
from typing import Any

import reflex as rx
from reflex.event import event

from laim_web import session_loops, session_resume
from laim_web.display_format import DEFAULT_EDITION, edition_label, format_display_datetime
from laim_web.laim_config_mixin import LaimConfigMixin
from laim_web.laim_forum_mixin import LaimForumMixin
from laim_web.session_loops import (
    STOP_AUTH_REJECTED,
    STOP_CLIENT_GONE,
    STOP_LOGGED_OUT,
    STOP_SESSION_CHANGED,
    STOP_SESSION_EXPIRED,
    STOP_SUPERSEDED,
    ClientPresenceTracker,
    loop_heartbeat_is_stale,
)
from laim_web.session_renewal import (
    OUTCOME_ADOPTED,
    OUTCOME_AUTH_REJECTED,
    OUTCOME_RENEWED,
    OUTCOME_SESSION_EXPIRED,
    OUTCOME_TRANSIENT,
    RenewalDecision,
    RenewalSnapshot,
    run_renewal_step,
)
from laim_web.shared_state import LaimSharedSessionState, laim_shared_module

EventHandlerReturn = Any

_session_logger = logging.getLogger("laimweb.session")

# Bucles de fondo: intervalo entre vueltas (s). on_page_load relanza un
# bucle cuyo latido tiene más de dos intervalos.
RENEWAL_LOOP_INTERVAL = 60
AUDITORIA_LOOP_INTERVAL = 30

# Inyectables en tests (reloj, espera y sonda de presencia del socket).
_wall_clock = time.time
_mono_clock = time.monotonic
_loop_sleep = asyncio.sleep
_presence_probe = session_loops.client_socket_present


def _mask(value: str) -> str:
    return laim_shared_module.mask_token(value)


def _plain(value: Any) -> Any:
    """Copia profunda de un valor de estado (sin MutableProxy)."""
    wrapped = getattr(value, "__wrapped__", None)
    return copy.deepcopy(wrapped if wrapped is not None else value)


def _cleanup_remote_session(session_id: str, resume_hash: str) -> None:
    """Borra en Redis los tokens y el resume de una sesión (fuera del lock)."""
    if session_id:
        try:
            laim_shared_module.delete_session_tokens(session_id)
        except Exception as exc:  # noqa: BLE001
            _session_logger.warning(
                "[LAIM SESSION] no se borraron los tokens sid=%s: %s",
                _mask(session_id),
                type(exc).__name__,
            )
    if resume_hash:
        session_resume.revoke_resume_hash(resume_hash)

PUBLIC_TICKET_OPERATOR = "Soporte LAIM"


def public_ticket_actor(name: str) -> str:
    """Nombre visible del hilo. laim_maintenance no sale al usuario."""
    raw = str(name or "").strip()
    if raw.lower() == "laim_maintenance":
        return PUBLIC_TICKET_OPERATOR
    return raw

RESET_LAIM_HCAPTCHA_SCRIPT = (
    "if (typeof window.resetLaimHcaptcha === 'function') { window.resetLaimHcaptcha(); }"
)

MSG_CAPTCHA_UNAVAILABLE = (
    "La verificación anti-bot no está disponible en este momento. "
    "Inténtalo de nuevo en unos minutos."
)
MSG_CAPTCHA_REPEAT = "Vuelve a pulsar «Verifica que eres humano» y después «Registrarse»."
MSG_CAPTCHA_REQUIRED = "Debe completar la verificación anti-bot antes de registrarse."
MSG_CAPTCHA_REJECTED = (
    "No se ha podido comprobar que eres una persona. " + MSG_CAPTCHA_REPEAT
)

# Cada token de Cap vale para un solo envío: tras un alta fallida el widget
# se reinicia y el aviso pide repetir la verificación.
RETRY_LAIM_HCAPTCHA_SCRIPT = (
    "if (typeof window.resetLaimHcaptcha === 'function') { window.resetLaimHcaptcha("
    + json.dumps(MSG_CAPTCHA_REPEAT, ensure_ascii=False)
    + "); }"
)

SCHEDULE_LAIM_HCAPTCHA_RENDER_SCRIPT = """
(function() {
  var attempts = 0;
  function tryRender() {
    if (typeof window.renderLaimHcaptchaWidget === 'function') {
      window.renderLaimHcaptchaWidget();
    }
    if (++attempts < 20) {
      setTimeout(tryRender, 200);
    }
  }
  tryRender();
})();
"""

_cap_logger = logging.getLogger("laimweb.cap")


def register_failure_message(detail: object, captcha_on: bool) -> str:
    """Texto del alta fallida.

    Con Cap activo cualquier fallo después de enviar gasta el token, así
    que el texto siempre pide repetir la verificación.
    """
    text = str(detail or "Error en registro").strip()
    if "captcha" in text.lower():
        return MSG_CAPTCHA_REJECTED
    if "HTTP 400" in text:
        text = "Datos de registro inválidos o usuario ya existente"
    if captcha_on:
        return f"{text.rstrip('.')}. {MSG_CAPTCHA_REPEAT}"
    return text


READ_LAIM_HCAPTCHA_TOKEN_SCRIPT = """
(function() {
  var cap = window.__LAIM_CAP__;
  var token = cap && typeof cap.token === 'function' ? cap.token() : '';
  return String(token || '').trim();
})();
"""


class LaimWebState(LaimSharedSessionState, LaimForumMixin, LaimConfigMixin):
    """Estado de LAIM Web con autenticación y UI."""

    @rx.var
    def is_laim_admin(self) -> bool:
        """True si el usuario tiene rol administrador (SuperAdmin o Admin org)."""
        if not self.is_logged_in or self.identity_type_id <= 0:
            return False
        from laim_web.static_pages_loader import LAIM_ADMIN_IDENTITY_TYPE_IDS

        return self.identity_type_id in LAIM_ADMIN_IDENTITY_TYPE_IDS

    # UI / Navegación
    loading: bool = False
    error_message: str = ""
    login_error: str = ""
    active_menu: str = "inicio"
    sidebar_menu_open: bool = False
    sidebar_forum_open: bool = False
    # Latidos (epoch s) e id del bucle vivo. Sustituyen a los booleanos
    # *_running, que sobrevivían en Redis a un reinicio del worker.
    _auditoria_heartbeat_at: float = 0.0
    _auditoria_loop_id: str = ""
    _token_renewal_heartbeat: float = 0.0
    _token_renewal_loop_id: str = ""
    # sha256 del id de reanudación de esta sesión (nunca el id en claro).
    _resume_id_hash: str = ""
    static_page_content: str = ""
    inicio_page_title: str = ""
    inicio_sections: list[dict[str, str]] = []
    inicio_open_titles: list[str] = []
    inicio_view: str = "graphic"
    inicio_modal_open: bool = False
    inicio_modal_title: str = ""
    inicio_modal_body: str = ""
    inicio_modal_glyph: str = ""
    inicio_modal_ctas: list[dict[str, str]] = []

    # Instaladores: modalidad (community_edition/advance) + plataforma elegidas
    installers_edition: str = "community_edition"
    installers_platform: str = ""
    installers_latest: str = ""  # "<version>/<filename>" tal y como lo devuelve el backend
    installers_error: str = ""
    installers_loading: bool = False
    show_advance_construction_modal: bool = False
    base_models_catalog_open: bool = False
    recommended_model_open: bool = False
    compare_requirements_open: bool = False

    # Tickets de soporte (usuario autenticado)
    ticket_create_open: bool = False
    ticket_status_open: bool = False
    ticket_subject: str = ""
    ticket_body: str = ""
    ticket_form_error: str = ""
    ticket_form_success: str = ""
    ticket_submitting: bool = False
    ticket_items: list[dict[str, str | int | bool]] = []
    ticket_list_error: str = ""
    ticket_detail_id: int = 0
    ticket_detail_subject: str = ""
    ticket_detail_estado: str = ""
    ticket_detail_edition: str = ""
    ticket_detail_readonly: bool = False
    ticket_messages: list[dict[str, str]] = []
    ticket_reply_body: str = ""
    ticket_replying: bool = False
    ticket_notif_open: bool = False
    ticket_notif_id: int = 0

    # Registro de instalaciones LAIM
    install_items: list[dict[str, str]] = []
    install_list_error: str = ""
    install_form_open: bool = False
    install_editing: bool = False
    install_edit_id: str = ""
    install_serial: str = ""
    install_serial_valid: bool = False
    install_serial_error: str = ""
    install_hostname: str = ""
    install_display_name: str = ""
    install_os: str = "mac"
    install_edition: str = "community_edition"
    install_notif_open: bool = False
    install_notif_id: int = 0
    install_notif_label: str = ""
    install_form_error: str = ""
    install_form_success: str = ""
    install_saving: bool = False
    install_instructions_open: bool = False
    ticket_notif_ticket_id: int = 0
    ticket_notif_subject: str = ""
    ticket_notif_tipo: str = ""

    # Guía gráfica de escenarios (página pública)
    escenario_id: str = "share_multi"
    escenario_step: int = 0
    escenario_playing: bool = False
    escenario_play_generation: int = 0

    @rx.var
    def escenario_cards(self) -> list[dict[str, Any]]:
        """Tarjetas del selector de escenarios."""
        from laim_web.escenarios_data import list_escenario_cards

        return list_escenario_cards()

    @rx.var
    def escenario_title(self) -> str:
        """Título del escenario activo."""
        from laim_web.escenarios_data import get_escenario

        return str(get_escenario(self.escenario_id)["title"])

    @rx.var
    def escenario_summary(self) -> str:
        """Resumen del escenario activo."""
        from laim_web.escenarios_data import get_escenario

        return str(get_escenario(self.escenario_id)["summary"])

    @rx.var
    def escenario_command(self) -> str:
        """Comandos asociados al escenario activo."""
        from laim_web.escenarios_data import get_escenario

        return str(get_escenario(self.escenario_id)["command"])

    @rx.var
    def escenario_step_label(self) -> str:
        """Indicador de fase actual."""
        from laim_web.escenarios_data import build_escenario_view

        return str(build_escenario_view(self.escenario_id, self.escenario_step)["step_label"])

    @rx.var
    def escenario_caption(self) -> str:
        """Texto de la fase en reproducción."""
        from laim_web.escenarios_data import build_escenario_view

        return str(build_escenario_view(self.escenario_id, self.escenario_step)["caption"])

    @rx.var
    def escenario_gpu(self) -> str:
        """Nivel de carga GPU de la fase (idle/infer/queue/hot)."""
        from laim_web.escenarios_data import build_escenario_view

        return str(build_escenario_view(self.escenario_id, self.escenario_step)["gpu"])

    @rx.var
    def escenario_lit_csv(self) -> str:
        """Nodos iluminados en la fase, delimitados por |."""
        from laim_web.escenarios_data import build_escenario_view

        return str(build_escenario_view(self.escenario_id, self.escenario_step)["lit_csv"])

    @rx.var
    def escenario_active_csv(self) -> str:
        """Cables activos en la fase, delimitados por |."""
        from laim_web.escenarios_data import build_escenario_view

        return str(build_escenario_view(self.escenario_id, self.escenario_step)["active_csv"])

    @rx.var
    def escenario_packet_visible(self) -> bool:
        """Si hay paquete de tráfico en esta fase."""
        from laim_web.escenarios_data import build_escenario_view

        return bool(build_escenario_view(self.escenario_id, self.escenario_step)["packet_visible"])

    @rx.var
    def escenario_packet_x(self) -> str:
        """Posición horizontal del paquete."""
        from laim_web.escenarios_data import build_escenario_view

        return str(build_escenario_view(self.escenario_id, self.escenario_step)["packet_x"])

    @rx.var
    def escenario_packet_y(self) -> str:
        """Posición vertical del paquete."""
        from laim_web.escenarios_data import build_escenario_view

        return str(build_escenario_view(self.escenario_id, self.escenario_step)["packet_y"])

    @rx.var
    def escenario_packet_label(self) -> str:
        """Etiqueta del paquete (SUBMIT, CLAIM, TOKENS, SSH…)."""
        from laim_web.escenarios_data import build_escenario_view

        return str(build_escenario_view(self.escenario_id, self.escenario_step)["packet_label"])

    @rx.var
    def escenario_traffic_payload(self) -> str:
        """JSON de paquetes para el motor SVG (mismo patrón que el Network Monitor)."""
        import json

        from laim_web.escenarios_data import build_escenario_view, caption_step_seconds

        view = build_escenario_view(self.escenario_id, self.escenario_step)
        return json.dumps(
            {
                "gen": (
                    f"{view['id']}:{self.escenario_step}:{self.escenario_play_generation}:"
                    f"{view['packet_edge']}:{view['packet_label']}"
                ),
                "step_s": round(caption_step_seconds(str(view["caption"])), 2),
                "packets": view["traffic"],
            },
            separators=(",", ":"),
        )

    @rx.var
    def escenario_caption_dur(self) -> str:
        """Duración CSS del fundido del pie de fase."""
        from laim_web.escenarios_data import build_escenario_view, caption_step_seconds

        caption = str(build_escenario_view(self.escenario_id, self.escenario_step)["caption"])
        return f"{caption_step_seconds(caption):.2f}s"

    @rx.var
    def escenario_caption_live(self) -> bool:
        """True mientras la reproducción automática está activa."""
        return bool(self.escenario_playing)

    @rx.var
    def escenario_caption_tick(self) -> bool:
        """Alterna la clase CSS para reiniciar el fundido en cada fase."""
        return ((self.escenario_step + self.escenario_play_generation) % 2) == 0

    @rx.var
    def escenario_show_queue(self) -> bool:
        """Si el escenario usa el gestor de colas GPU del Share."""
        from laim_web.escenarios_data import build_escenario_view

        return bool(build_escenario_view(self.escenario_id, self.escenario_step)["show_queue"])

    @rx.var
    def escenario_queue_slots(self) -> str:
        """Slots Ollama ocupados / totales en esta fase."""
        from laim_web.escenarios_data import build_escenario_view

        return str(build_escenario_view(self.escenario_id, self.escenario_step)["queue_slots"])

    @rx.var
    def escenario_queue_note(self) -> str:
        """Nota del claim / prioridad de la fase."""
        from laim_web.escenarios_data import build_escenario_view

        return str(build_escenario_view(self.escenario_id, self.escenario_step)["queue_note"])

    @rx.var
    def escenario_queue_jobs(self) -> list[dict[str, str]]:
        """Jobs de la cola GPU visibles en el panel."""
        from laim_web.escenarios_data import build_escenario_view

        jobs = build_escenario_view(self.escenario_id, self.escenario_step)["queue_jobs"]
        return [dict(job) for job in jobs] if isinstance(jobs, list) else []

    @rx.var
    def escenario_queue_empty(self) -> bool:
        """Si la cola GPU de esta fase no tiene jobs."""
        from laim_web.escenarios_data import build_escenario_view

        jobs = build_escenario_view(self.escenario_id, self.escenario_step)["queue_jobs"]
        return not isinstance(jobs, list) or len(jobs) == 0

    @rx.var
    def presentacion_hero_url(self) -> str:
        """URL del asset hero de Presentación (backend con fallback local)."""
        from laim_web.adapters.laim_api_client import get_laim_site_asset_url

        return get_laim_site_asset_url("presentacion-hero")

    # Login / modales de autenticación
    login_username: str = ""
    login_password: str = ""
    login_modal_open: bool = False
    login_preserve_place: bool = False
    register_modal_open: bool = False
    register_message: str = ""

    # Registro
    reg_username: str = ""
    reg_password: str = ""
    reg_password_confirm: str = ""
    reg_email: str = ""
    reg_full_name: str = ""
    reg_mobile: str = ""
    reg_hcaptcha_token: str = ""
    # Estado de Cap que da backend_core: ok, down, unknown u off. Solo
    # «down» bloquea el alta; un fallo de la consulta es «unknown».
    reg_cap_service: str = "unknown"

    # Recuperación de contraseña
    forgot_modal_open: bool = False
    forgot_email: str = ""
    forgot_message: str = ""
    forgot_submitting: bool = False
    forgot_public_origin: str = ""
    reset_page_status: str = "loading"
    reset_token: str = ""
    reset_password: str = ""
    reset_password_confirm: str = ""
    reset_error: str = ""
    reset_submitting: bool = False

    # Formulario de contacto
    contact_usage_mode: str = "local"
    contact_affected_user: str = ""
    contact_message_body: str = ""
    contact_reply_email: str = ""
    contact_form_error: str = ""
    contact_form_success: bool = False
    contact_success_message: str = ""
    contact_case_number: int = 0
    contact_submitting: bool = False
    contact_screenshot_preview_url: str = ""
    contact_screenshot_name: str = ""
    contact_preview_open: bool = False
    contact_modal_open: bool = False
    contact_thanks_open: bool = False
    _pending_contact_screenshot: dict[str, str] | None = None

    @event
    def set_reg_username(self, value: str) -> None:
        self.reg_username = value

    @event
    def set_reg_password(self, value: str) -> None:
        self.reg_password = value

    @event
    def set_reg_password_confirm(self, value: str) -> None:
        self.reg_password_confirm = value

    @event
    def set_reg_email(self, value: str) -> None:
        self.reg_email = value

    @event
    def set_reg_full_name(self, value: str) -> None:
        self.reg_full_name = value

    @event
    def set_reg_mobile(self, value: str) -> None:
        self.reg_mobile = value

    @event
    def handle_register(self) -> EventHandlerReturn:
        """Inicia registro; usa hCaptcha solo si está configurado en el entorno."""
        from laim_web.components.hcaptcha import is_hcaptcha_configured

        validation_error = self._validate_register_form()
        if validation_error:
            self.error_message = validation_error
            return None

        self.error_message = ""

        if self.reg_cap_service == "down":
            self.error_message = MSG_CAPTCHA_UNAVAILABLE
            return None

        if not is_hcaptcha_configured():
            return LaimWebState.complete_register_background

        # El token se lee del widget en cada envío: nunca se reenvía uno
        # guardado de un intento anterior (Cap los gasta al verificarlos).
        self.reg_hcaptcha_token = ""
        return rx.call_script(
            READ_LAIM_HCAPTCHA_TOKEN_SCRIPT,
            callback=LaimWebState.set_reg_hcaptcha_token,
        )

    def _validate_register_form(self) -> str:
        """Valida campos obligatorios del formulario de registro."""
        if not self.reg_username.strip():
            return "El usuario es obligatorio."
        if not self.reg_full_name.strip():
            return "El nombre completo es obligatorio."
        if not self.reg_email.strip():
            return "El email es obligatorio."
        if not self.reg_password:
            return "La contraseña es obligatoria."
        if self.reg_password != self.reg_password_confirm:
            return "Las contraseñas no coinciden."
        if len(self.reg_password) < 8:
            return "La contraseña debe tener al menos 8 caracteres."
        return ""

    @event
    def set_reg_hcaptcha_token(self, token: str | None) -> EventHandlerReturn:
        """Recibe token hCaptcha desde JavaScript y continúa el registro."""
        from laim_web.components.hcaptcha import is_hcaptcha_configured

        resolved_token = (token or "").strip()
        if is_hcaptcha_configured() and not resolved_token:
            self.error_message = MSG_CAPTCHA_REQUIRED
            return None

        self.reg_hcaptcha_token = resolved_token
        return LaimWebState.complete_register_background

    @rx.event(background=True)
    async def complete_register_background(self) -> EventHandlerReturn:
        """Ejecuta el registro en segundo plano para no bloquear la UI."""
        from laim_web.adapters.laim_api_client import laim_login, laim_register
        from laim_web.components.hcaptcha import is_hcaptcha_configured

        async with self:
            validation_error = self._validate_register_form()
            if validation_error:
                self.error_message = validation_error
                return

            if is_hcaptcha_configured() and not self.reg_hcaptcha_token.strip():
                self.error_message = MSG_CAPTCHA_REQUIRED
                return

            self.loading = True
            self.error_message = ""
            self.register_message = ""

            username = self.reg_username
            password = self.reg_password
            password_confirm = self.reg_password_confirm
            email = self.reg_email
            full_name = self.reg_full_name
            mobile = self.reg_mobile.strip() or None
            hcaptcha_token = self.reg_hcaptcha_token
            # Enviado: ya no se puede volver a usar.
            self.reg_hcaptcha_token = ""

        try:
            result = laim_register(
                username=username,
                password=password,
                password_confirm=password_confirm,
                email=email,
                full_name=full_name,
                mobile=mobile,
                hcaptcha_token=hcaptcha_token,
            )
        except Exception as exc:
            result = {"success": False, "error": f"Error inesperado: {exc}"}

        auto_login_started = False
        reset_captcha = False
        recheck_cap = False
        post_login: list[Any] = []
        # El login es red: fuera del lock del estado.
        login_result: dict[str, Any] = {}
        if result.get("success"):
            login_result = await asyncio.to_thread(laim_login, username, password)
        async with self:
            try:
                if result.get("success"):
                    if self._apply_laim_login_success(
                        login_result,
                        user_email_fallback=email,
                    ):
                        self.reg_username = ""
                        self.reg_password = ""
                        self.reg_password_confirm = ""
                        self.reg_email = ""
                        self.reg_full_name = ""
                        self.reg_mobile = ""
                        self.reg_hcaptcha_token = ""
                        auto_login_started = True
                        post_login = self._post_login_events()
                    else:
                        self.register_message = result.get(
                            "message",
                            "Registro completado. Ya puede iniciar sesión.",
                        )
                        self.register_modal_open = False
                        self.login_modal_open = True
                        self.login_username = username
                        self.login_password = password
                        self.reg_username = ""
                        self.reg_password = ""
                        self.reg_password_confirm = ""
                        self.reg_email = ""
                        self.reg_full_name = ""
                        self.reg_mobile = ""
                        self.reg_hcaptcha_token = ""
                else:
                    captcha_on = is_hcaptcha_configured()
                    self.error_message = register_failure_message(
                        result.get("error", "Error en registro"), captcha_on
                    )
                    reset_captcha = captcha_on
                    recheck_cap = captcha_on and "captcha" in str(
                        result.get("error", "")
                    ).lower()
            finally:
                self.loading = False

        if reset_captcha:
            yield rx.call_script(RETRY_LAIM_HCAPTCHA_SCRIPT)
        if recheck_cap:
            # Si Cap está caído, el aviso de servicio sustituye al de repetir.
            yield LaimWebState.check_cap_service
        if auto_login_started:
            for item in post_login:
                yield item

    @event
    def open_login_modal(self) -> None:
        """Abre el modal de inicio de sesión."""
        self.login_modal_open = True
        self.register_modal_open = False
        self.error_message = ""

    @event
    def close_login_modal(self) -> None:
        """Cierra el modal de inicio de sesión."""
        self.login_modal_open = False
        self.error_message = ""

    @event
    def open_register_modal(self) -> EventHandlerReturn:
        """Abre el modal de registro."""
        self.register_modal_open = True
        self.login_modal_open = False
        self.error_message = ""
        self.register_message = ""
        self.reg_hcaptcha_token = ""
        return [
            rx.call_script(SCHEDULE_LAIM_HCAPTCHA_RENDER_SCRIPT),
            LaimWebState.check_cap_service,
        ]

    @rx.event(background=True)
    async def check_cap_service(self) -> None:
        """Pregunta a backend_core (middleware → broker) si Cap responde."""
        from laim_web.adapters.laim_api_client import laim_captcha_health
        from laim_web.components.hcaptcha import is_hcaptcha_configured

        if not is_hcaptcha_configured():
            async with self:
                self.reg_cap_service = "off"
            return
        try:
            status_value = await asyncio.to_thread(laim_captcha_health)
        except Exception:  # noqa: BLE001 - nunca bloquea el alta
            status_value = "unknown"
        if status_value == "down":
            _cap_logger.error("Cap no disponible para el alta (backend_core: down)")
        async with self:
            self.reg_cap_service = status_value
            if status_value == "down" and self.error_message.startswith(
                "No se ha podido comprobar que eres una persona"
            ):
                self.error_message = ""

    @event
    def retry_cap_service(self) -> EventHandlerReturn:
        """Botón «Reintentar» del aviso de verificación no disponible."""
        self.error_message = ""
        return [
            LaimWebState.check_cap_service,
            rx.call_script(RESET_LAIM_HCAPTCHA_SCRIPT),
        ]

    @event
    def close_register_modal(self) -> EventHandlerReturn:
        """Cierra el modal de registro."""
        self.register_modal_open = False
        self.error_message = ""
        self.loading = False
        return rx.call_script(RESET_LAIM_HCAPTCHA_SCRIPT)

    @event
    def switch_to_register_modal(self) -> EventHandlerReturn:
        """Cierra login y abre registro."""
        self.login_modal_open = False
        self.register_modal_open = True
        self.error_message = ""
        self.register_message = ""
        self.reg_hcaptcha_token = ""
        return [
            rx.call_script(SCHEDULE_LAIM_HCAPTCHA_RENDER_SCRIPT),
            LaimWebState.check_cap_service,
        ]

    @event
    def switch_to_login_modal(self) -> None:
        """Cierra registro y abre login."""
        self.register_modal_open = False
        self.login_modal_open = True
        self.error_message = ""

    @event
    def open_forgot_modal(self) -> None:
        """Abre el modal de recuperación."""
        self.forgot_modal_open = True
        self.login_modal_open = False
        self.register_modal_open = False
        self.error_message = ""
        self.forgot_message = ""

    @event
    def close_forgot_modal(self) -> None:
        """Cierra el modal de recuperación."""
        self.forgot_modal_open = False
        self.error_message = ""
        self.forgot_submitting = False

    @event
    def switch_to_forgot_modal(self) -> None:
        """Cierra login y abre recuperación."""
        self.login_modal_open = False
        self.register_modal_open = False
        self.forgot_modal_open = True
        self.error_message = ""
        self.forgot_message = ""

    @event
    def set_forgot_email(self, value: str) -> None:
        self.forgot_email = value

    @event
    def handle_forgot_password(self) -> EventHandlerReturn:
        """Lee el origen público y envía la solicitud."""
        if not self.forgot_email.strip() or "@" not in self.forgot_email:
            self.error_message = "El email es obligatorio."
            return None
        self.error_message = ""
        return rx.call_script(
            "window.location.origin",
            callback=LaimWebState.forgot_with_origin,
        )

    @event
    def forgot_with_origin(self, origin: str | None) -> EventHandlerReturn:
        """Continúa el envío con la URL absoluta del entorno."""
        self.forgot_public_origin = (origin or "").strip().rstrip("/")
        return LaimWebState.complete_forgot_background

    def apply_forgot_prepare_and_send(
        self,
        prepare: dict[str, Any],
        public_origin: str,
        *,
        send_mail,
        build_email,
        build_url,
    ) -> None:
        """Anti-enumeración: mensaje genérico; el correo solo si hay token."""
        from laim_web.password_reset_mail import RESET_ACCEPTED_MSG

        self.forgot_message = RESET_ACCEPTED_MSG
        self.error_message = ""
        if not prepare.get("found") or not prepare.get("token"):
            return
        reset_url = build_url(public_origin, str(prepare["token"]))
        subject, body = build_email(str(prepare.get("user_name") or ""), reset_url)
        try:
            send_mail(self.forgot_email.strip(), subject, body)
        except Exception:
            return

    @rx.event(background=True)
    async def complete_forgot_background(self) -> None:
        """Solicita token y, si existe usuario, envía el correo Workspace."""
        from laim_web.adapters.laim_api_client import (
            laim_mail_send,
            laim_password_reset_request,
        )
        from laim_web.password_reset_mail import (
            RESET_ACCEPTED_MSG,
            build_reset_email,
            build_reset_url,
        )

        async with self:
            email = self.forgot_email.strip()
            origin = self.forgot_public_origin
            self.forgot_submitting = True
            self.error_message = ""
            self.forgot_message = ""

        try:
            prepare = laim_password_reset_request(email, origin)
        except Exception:
            prepare = {"accepted": True, "found": False}

        async with self:
            self.forgot_email = email
            self.apply_forgot_prepare_and_send(
                prepare,
                origin,
                send_mail=laim_mail_send,
                build_email=build_reset_email,
                build_url=build_reset_url,
            )
            if not self.forgot_message:
                self.forgot_message = RESET_ACCEPTED_MSG
            self.forgot_submitting = False

    @event
    def set_reset_password(self, value: str) -> None:
        self.reset_password = value

    @event
    def set_reset_password_confirm(self, value: str) -> None:
        self.reset_password_confirm = value

    def apply_reset_status(self, token: str, status: dict[str, Any]) -> None:
        """Página muerta si falta, caducó o ya se usó el token."""
        self.reset_token = (token or "").strip()
        self.reset_password = ""
        self.reset_password_confirm = ""
        self.reset_error = ""
        if self.reset_token and status.get("valid"):
            self.reset_page_status = "form"
            return
        self.reset_page_status = "dead"

    @event
    def load_password_reset_page(self) -> None:
        """GET del token: formulario o página muerta (410 semántico)."""
        from laim_web.adapters.laim_api_client import laim_password_reset_status

        token = ""
        try:
            token = str(self.router.page.params.get("token") or "").strip()
        except Exception:
            token = ""
        if not token:
            self.apply_reset_status("", {"valid": False, "reason": "missing"})
            return
        self.apply_reset_status(token, laim_password_reset_status(token))

    @event
    def handle_reset_confirm(self) -> EventHandlerReturn:
        """Valida las dos claves y actualiza."""
        if not self.reset_password or self.reset_password != self.reset_password_confirm:
            self.reset_error = "Las contraseñas no coinciden."
            return None
        if len(self.reset_password) < 8:
            self.reset_error = "La contraseña debe tener al menos 8 caracteres."
            return None
        self.reset_error = ""
        return LaimWebState.complete_reset_confirm_background

    @rx.event(background=True)
    async def complete_reset_confirm_background(self) -> None:
        """Confirma en core y deja el token inválido."""
        from laim_web.adapters.laim_api_client import laim_password_reset_confirm
        from laim_web.password_reset_mail import RESET_DEAD_MSG

        async with self:
            token = self.reset_token
            password = self.reset_password
            confirm = self.reset_password_confirm
            self.reset_submitting = True
            self.reset_error = ""

        try:
            result = laim_password_reset_confirm(token, password, confirm)
        except Exception as exc:
            result = {"success": False, "error": str(exc)}

        async with self:
            if result.get("success"):
                self.reset_page_status = "done"
                self.reset_error = ""
                self.reset_password = ""
                self.reset_password_confirm = ""
            else:
                detail = str(result.get("error") or RESET_DEAD_MSG)
                if "caduc" in detail.lower() or "válido" in detail.lower():
                    self.reset_page_status = "dead"
                else:
                    self.reset_error = detail
            self.reset_submitting = False

    @event
    def set_login_username(self, value: str) -> None:
        self.login_username = value

    @event
    def set_login_password(self, value: str) -> None:
        self.login_password = value

    def _sync_menu_for_session(self) -> None:
        """Alinea menú y contenido con el estado de sesión actual."""
        from laim_web.help_manuals import HELP_MANUAL_PAGE_MENUS
        from laim_web.static_pages_loader import (
            AUTHENTICATED_PAGE_MENUS,
            PUBLIC_MENU_FILES,
            can_access_admin_config_menu,
            is_admin_config_menu,
        )

        if self.is_logged_in:
            if is_admin_config_menu(self.active_menu):
                if not can_access_admin_config_menu(
                    self.active_menu, self.identity_type_id
                ):
                    self.active_menu = "instaladores"
            elif (
                self.active_menu not in AUTHENTICATED_PAGE_MENUS
                and self.active_menu not in HELP_MANUAL_PAGE_MENUS
            ):
                if self.active_menu not in PUBLIC_MENU_FILES:
                    self.active_menu = "instaladores"
        elif self.active_menu not in PUBLIC_MENU_FILES:
            self.active_menu = "inicio"

        self._load_static_page(self.active_menu)

    def _loop_start_events(self, now: float) -> list[Any]:
        """Bucles que hay que (re)lanzar: sin latido reciente o nunca lanzados.

        Reclama cada bucle escribiendo ya su latido, para que dos cargas
        seguidas no lancen dos copias. Si un bucle viejo seguía vivo, el
        nuevo cambia el id y el viejo sale en su siguiente vuelta.
        """
        events: list[Any] = []
        if not self.is_logged_in:
            return events
        if self.session_token and loop_heartbeat_is_stale(
            self._token_renewal_heartbeat, RENEWAL_LOOP_INTERVAL, now
        ):
            self._token_renewal_heartbeat = now
            events.append(LaimWebState.auto_renew_tokens_loop)
        if loop_heartbeat_is_stale(
            self._auditoria_heartbeat_at, AUDITORIA_LOOP_INTERVAL, now
        ):
            self._auditoria_heartbeat_at = now
            events.append(LaimWebState.auditoria_heartbeat_loop)
        return events

    @rx.event
    def on_page_load(self) -> EventHandlerReturn:
        """Carga inicial de la página."""
        self._sync_menu_for_session()
        # La portada no es el foro: no se sondea el foro desde aquí.
        self.forum_poll_enabled = False
        events: list[Any] = []
        client_token = self.router.session.client_token
        resume_cookie = ""
        if self.is_logged_in:
            events.append(LaimWebState.record_auditoria_seccion_bg(self.active_menu))
            events.extend(self._loop_start_events(_wall_clock()))
        else:
            resume_cookie = session_resume.resume_id_from_cookie_header(
                self.router.headers.cookie
            )
            if resume_cookie:
                events.append(LaimWebState.resume_session_bg)
        _session_logger.info(
            "[LAIM SESSION] hydrate token=%s logged_in=%s resumed=%s",
            _mask(client_token),
            self.is_logged_in,
            "pending" if resume_cookie else "no",
        )
        if not events:
            return None
        if len(events) == 1:
            return events[0]
        return events

    def _hydrate_inicio_sections(self) -> None:
        """Parte Inicio en secciones ## contraídas por defecto."""
        from laim_web.static_pages_loader import split_markdown_h2_sections

        page_title, _preamble, sections = split_markdown_h2_sections(
            self.static_page_content
        )
        self.inicio_page_title = page_title
        self.inicio_sections = sections
        self.inicio_open_titles = []

    @rx.var
    def inicio_bento_tiles(self) -> list[dict[str, str]]:
        """Secciones de Inicio con span, glifo y clase Bento."""
        from laim_web.components.bento.catalog import decorate_sections

        return decorate_sections(self.inicio_sections)

    @rx.var
    def inicio_grid_paused(self) -> str:
        """Pausa el pulso neuronal mientras el modal está abierto."""
        return "true" if self.inicio_modal_open else "false"

    @event
    def set_inicio_view(self, view: str) -> None:
        """Cambia gráfico/clásico solo durante la sesión."""
        if view not in {"graphic", "classic"}:
            return
        self.inicio_view = view
        if view == "classic":
            self.inicio_modal_open = False

    @event
    def open_inicio_section_modal(self, title: str) -> None:
        """Abre el markdown de una sección en overlay."""
        from laim_web.components.bento.catalog import glyph_for, modal_cta_items

        for section in self.inicio_sections:
            if section.get("title") == title:
                self.inicio_modal_title = title
                self.inicio_modal_body = section.get("body", "")
                self.inicio_modal_glyph = glyph_for(title)
                self.inicio_modal_ctas = modal_cta_items(self.inicio_modal_body)
                self.inicio_modal_open = True
                return

    @event
    def close_inicio_section_modal(self) -> None:
        """Cierra el modal y reanuda el pulso neuronal."""
        self.inicio_modal_open = False

    @event
    def inicio_modal_go_menu(self, item: str) -> None:
        """Desde el modal, salta a otra página del portal."""
        self.inicio_modal_open = False
        self.set_menu(item)

    def _load_static_page(self, menu: str) -> None:
        """Carga markdown de static_pages/ para menús públicos."""
        from laim_web.help_manuals import HELP_MANUAL_PAGE_MENUS
        from laim_web.static_pages_loader import STATIC_PAGE_MENUS, load_static_page_for_render

        if menu in HELP_MANUAL_PAGE_MENUS:
            # El visor lee el fichero al montar; no meter 300 KB en Redis.
            self.static_page_content = ""
            return
        if menu in STATIC_PAGE_MENUS:
            self.static_page_content = load_static_page_for_render(menu)
            if menu == "inicio":
                self._hydrate_inicio_sections()

    @event
    def toggle_inicio_section(self, title: str) -> None:
        """Abre o cierra una sección de Inicio."""
        if title in self.inicio_open_titles:
            self.inicio_open_titles = [
                item for item in self.inicio_open_titles if item != title
            ]
            return
        self.inicio_open_titles = [*self.inicio_open_titles, title]

    @event
    def expand_inicio_sections(self) -> None:
        """Abre todas las secciones de Inicio."""
        self.inicio_open_titles = [section["title"] for section in self.inicio_sections]

    @event
    def collapse_inicio_sections(self) -> None:
        """Cierra todas las secciones de Inicio."""
        self.inicio_open_titles = []

    @rx.var
    def sidebar_active_menu(self) -> str:
        """Los documentos de Ayuda resaltan la entrada Manuales del menú."""
        from laim_web.help_manuals import is_help_manual_menu

        if is_help_manual_menu(self.active_menu):
            return "manuales"
        return self.active_menu

    @event
    def toggle_sidebar_menu(self) -> None:
        """Expande o contrae el bloque Menú del sidebar."""
        self.sidebar_menu_open = not self.sidebar_menu_open

    @event
    def toggle_sidebar_forum(self) -> None:
        """Expande o contrae el bloque Foro del sidebar."""
        self.sidebar_forum_open = not self.sidebar_forum_open

    @event
    def set_menu(self, item: str) -> EventHandlerReturn:
        from laim_web.static_pages_loader import can_access_admin_config_menu

        if not can_access_admin_config_menu(item, self.identity_type_id):
            return

        previous = self.active_menu
        self.active_menu = item
        self._load_static_page(item)
        # set_menu solo navega dentro de la portada: el foro deja de sondearse.
        self.forum_poll_enabled = False
        # Sin red bajo el lock: auditoría y cargas del foro van en segundo plano.
        events: list[Any] = []
        if self.is_logged_in:
            events.append(LaimWebState.record_auditoria_seccion_bg(item))
        if previous == "config_foro" and item != "config_foro":
            events.append(LaimWebState.forum_load_catalog_bg)
        if item == "config_foro":
            self.forum_admin_view = "hub"
            events.append(LaimWebState.load_config_foro_bg)
        if item == "contacto":
            self._prepare_contact_form()
        else:
            self.contact_modal_open = False
            self.contact_preview_open = False
            self.contact_thanks_open = False
        if item == "escenarios":
            events.append(self._start_escenario_playback())
        if item == "registro":
            events.append(LaimWebState.load_installations)
        return events or None

    # ------------------------------------------------------------------
    # Trabajo de red fuera del lock del estado
    # ------------------------------------------------------------------

    @classmethod
    def _detachable_var_names(cls) -> list[str]:
        """Campos que se copian a una instancia desconectada (sin computadas)."""
        from reflex.vars.base import ComputedVar

        names = set(cls.base_vars) | set(cls.backend_vars)
        names |= {
            name
            for name, var in cls.inherited_vars.items()
            if not isinstance(var, ComputedVar)
        }
        names |= set(cls.inherited_backend_vars)
        skip = {"router", "router_data", "is_hydrated", "_reflex_internal_links"}
        return sorted(n for n in names if n not in skip and n not in cls.computed_vars)

    def _detached_snapshot(self) -> dict[str, Any]:
        """Copia de los campos del estado (se toma bajo el lock)."""
        return {name: _plain(getattr(self, name)) for name in self._detachable_var_names()}

    @classmethod
    def _run_detached_sync(
        cls, before: dict[str, Any], method_name: str, args: tuple[Any, ...]
    ) -> dict[str, Any]:
        """Ejecuta ``method_name`` sobre una copia del estado (en un hilo).

        Devuelve solo los campos que el método cambió.
        """
        root = cls.get_root_state()(_reflex_internal_init=True)
        shadow = root.get_substate(cls.get_full_name().split("."))
        for name, value in before.items():
            try:
                setattr(shadow, name, copy.deepcopy(value))
            except Exception:  # noqa: BLE001
                continue
        getattr(shadow, method_name)(*args)
        changed: dict[str, Any] = {}
        for name, old in before.items():
            new = _plain(getattr(shadow, name))
            if new != old:
                changed[name] = new
        return changed

    async def _run_detached(self, method_name: str, *args: Any) -> None:
        """Lee bajo el lock, llama a la red sin él y escribe bajo el lock.

        Solo escribe si la sesión no cambió y si nadie tocó el campo entre
        medias (la escritura concurrente gana).
        """
        async with self:
            if not self.is_logged_in:
                return
            session_id = self.session_id
            before = self._detached_snapshot()
        try:
            # En un evento en segundo plano ``self`` es el StateProxy de
            # Reflex: ``type(self)`` es StateProxy y no tiene este método
            # (laimweb 0.13.1: el foro nunca cargaba). El classmethod leído
            # a través del proxy queda ligado a la clase real del estado.
            changed = await asyncio.to_thread(
                self._run_detached_sync, before, method_name, args
            )
        except Exception as exc:  # noqa: BLE001
            _session_logger.warning(
                "[LAIM SESSION] %s falló fuera del lock: %s",
                method_name,
                type(exc).__name__,
                exc_info=True,
            )
            return
        async with self:
            if self.session_id != session_id or not self.is_logged_in:
                return
            for name, value in changed.items():
                if _plain(getattr(self, name)) == before.get(name):
                    setattr(self, name, value)

    @rx.event(background=True)
    async def forum_load_catalog_bg(self) -> None:
        """Recarga el catálogo del foro al salir de Configuración › Foro."""
        await self._run_detached("forum_load_catalog")

    @rx.event(background=True)
    async def load_config_foro_bg(self) -> None:
        """Carga Configuración › Foro LAIM sin bloquear el estado."""
        await self._run_detached("forum_service_refresh_health")
        await self._run_detached("forum_load_admin_panel")
        await self._run_detached("forum_load_admin_extended")

    @rx.event(background=True)
    async def forum_page_extras_bg(self) -> None:
        """Avatar propio y avisos del foro al entrar en /foro."""
        await self._run_detached("_forum_sync_my_avatar_preview")
        await self._run_detached("forum_poll_notifications")

    @rx.event(background=True)
    async def forum_poll_tick_bg(self) -> None:
        """Una vuelta de sondeo del foro (notificaciones e hilo activo)."""
        async with self:
            enabled = bool(self.forum_poll_enabled)
        if enabled:
            await self._run_detached("forum_poll_tick")

    def _auditoria_seccion_name(self, item: str) -> str:
        from laim_web.dynamic_import import load_module_from_path
        from pathlib import Path

        domain = load_module_from_path(
            Path(__file__).resolve().parents[3]
            / "2_shared_application"
            / "domain"
            / "laim_auditoria.py",
            "laim_auditoria_domain_web",
        )
        return domain.seccion_from_menu(item)

    @rx.event(background=True)
    async def record_auditoria_seccion_bg(self, item: str) -> None:
        """Anota la sección visitada: tokens bajo el lock, red fuera."""
        from laim_web.adapters.laim_api_client import laim_auditoria_seccion

        async with self:
            if not self.is_logged_in or not self.access_token or not self.session_token:
                return
            seccion = self._auditoria_seccion_name(item)
            access_token, session_token = self.access_token, self.session_token
        try:
            await asyncio.to_thread(
                laim_auditoria_seccion, seccion, access_token, session_token
            )
        except Exception:  # noqa: BLE001
            pass

    @event
    def auditoria_heartbeat_tick(self) -> EventHandlerReturn:
        if not self.is_logged_in:
            return None
        return rx.call_script(
            "document.visibilityState || 'visible'",
            callback=LaimWebState.auditoria_heartbeat_visible,
        )

    @rx.event(background=True)
    async def auditoria_heartbeat_visible(self, state: str) -> None:
        """Latido de auditoría si la pestaña está visible (red fuera del lock)."""
        from laim_web.adapters.laim_api_client import laim_auditoria_heartbeat

        if str(state) != "visible":
            return
        async with self:
            if not self.is_logged_in:
                return
            access_token, session_token = self.access_token, self.session_token
            seccion = self._auditoria_seccion_name(self.active_menu)
        try:
            await asyncio.to_thread(
                laim_auditoria_heartbeat, access_token, session_token, seccion
            )
        except Exception:  # noqa: BLE001
            pass

    @rx.event(background=True)
    async def auditoria_heartbeat_loop(self) -> EventHandlerReturn:
        """Latido de auditoría cada 30 s mientras haya sesión y cliente."""
        loop_id = uuid.uuid4().hex
        async with self:
            if not self.is_logged_in:
                return
            self._auditoria_loop_id = loop_id
            self._auditoria_heartbeat_at = _wall_clock()
            client_token = self.router.session.client_token
        _session_logger.info(
            "[LAIM SESSION] loop start name=auditoria token=%s pid=%s",
            _mask(client_token),
            session_loops.worker_pid(),
        )
        tracker = ClientPresenceTracker()
        reason = ""
        while True:
            await _loop_sleep(AUDITORIA_LOOP_INTERVAL)
            async with self:
                if self._auditoria_loop_id != loop_id:
                    reason = STOP_SUPERSEDED
                    break
                if not self.is_logged_in:
                    reason = STOP_LOGGED_OUT
                    break
                self._auditoria_heartbeat_at = _wall_clock()
            present = await _presence_probe(client_token)
            if tracker.should_stop(present, _mono_clock()):
                reason = STOP_CLIENT_GONE
                break
            if present is not False:
                yield LaimWebState.auditoria_heartbeat_tick
        async with self:
            if self._auditoria_loop_id == loop_id:
                self._auditoria_loop_id = ""
                self._auditoria_heartbeat_at = 0.0
        _session_logger.info(
            "[LAIM SESSION] loop stop name=auditoria reason=%s token=%s",
            reason,
            _mask(client_token),
        )

    def _escenario_clamp_step(self) -> None:
        """Mantiene el índice de fase dentro del escenario activo."""
        from laim_web.escenarios_data import escenario_step_count

        last_index = escenario_step_count(self.escenario_id) - 1
        if self.escenario_step < 0:
            self.escenario_step = 0
        elif self.escenario_step > last_index:
            self.escenario_step = last_index

    @event
    def escenario_select(self, escenario_id: str) -> EventHandlerReturn:
        """Elegir un caso reproduce el flujo entero y se detiene en la fase 1."""
        self.escenario_id = escenario_id
        self.escenario_step = 0
        return self._start_escenario_playback()

    @event
    def escenario_pause(self) -> None:
        """Detiene la reproducción automática."""
        self.escenario_playing = False
        self.escenario_play_generation += 1

    def _start_escenario_playback(self) -> EventHandlerReturn:
        """Arranca (o reinicia) el bucle de fases."""
        self.escenario_playing = True
        self.escenario_play_generation += 1
        return LaimWebState.escenario_play_loop

    @event
    def escenario_restart(self) -> EventHandlerReturn:
        """Vuelve a la fase 1 y vuelve a reproducir el flujo entero."""
        self.escenario_step = 0
        return self._start_escenario_playback()

    @event
    def escenario_prev_step(self) -> None:
        """Retrocede una fase (modo manual)."""
        self.escenario_playing = False
        self.escenario_play_generation += 1
        self.escenario_step -= 1
        self._escenario_clamp_step()

    @event
    def escenario_next_step(self) -> None:
        """Avanza una fase (modo manual)."""
        self.escenario_playing = False
        self.escenario_play_generation += 1
        self.escenario_step += 1
        self._escenario_clamp_step()

    @event
    def escenario_play(self) -> EventHandlerReturn:
        """Continúa desde la siguiente fase y recorre el ciclo hasta la fase 1."""
        from laim_web.escenarios_data import escenario_step_count

        last_index = escenario_step_count(self.escenario_id) - 1
        if last_index <= 0:
            return self._start_escenario_playback()
        if self.escenario_step == 0:
            self.escenario_step = 1
        elif self.escenario_step >= last_index:
            self.escenario_step = 0
        return self._start_escenario_playback()

    @rx.event(background=True)
    async def escenario_play_loop(self) -> None:
        """Avanza fases con tiempo de lectura; al terminar vuelve a la fase 1."""
        from laim_web.escenarios_data import (
            build_escenario_view,
            caption_step_seconds,
            escenario_step_count,
        )

        async with self:
            generation = self.escenario_play_generation
            escenario_id = self.escenario_id

        while True:
            async with self:
                caption = str(
                    build_escenario_view(self.escenario_id, self.escenario_step)["caption"]
                )
                delay = caption_step_seconds(caption)
            await asyncio.sleep(delay)
            stop = False
            async with self:
                if not self.escenario_playing or self.escenario_play_generation != generation:
                    return
                if self.escenario_id != escenario_id:
                    return
                last_index = escenario_step_count(self.escenario_id) - 1
                if self.escenario_step >= last_index:
                    self.escenario_step = 0
                    self.escenario_playing = False
                    stop = True
                else:
                    self.escenario_step += 1
            yield
            if stop:
                return

    def _prepare_contact_form(self) -> None:
        """Pre-rellena el formulario de contacto al abrir la página."""
        if self.is_logged_in and self.user_email.strip() and not self.contact_reply_email.strip():
            self.contact_reply_email = self.user_email.strip()
        if self.is_logged_in and self.user_name.strip() and not self.contact_affected_user.strip():
            self.contact_affected_user = self.user_name.strip()
        self.contact_form_error = ""
        self.contact_form_success = False
        self.contact_success_message = ""
        self.contact_case_number = 0
        self.contact_preview_open = False
        self.contact_thanks_open = False

    @event
    def open_contact_modal(self) -> None:
        """Abre el modal de contacto con el formulario pre-rellenado."""
        self._prepare_contact_form()
        self.contact_thanks_open = False
        self.contact_modal_open = True

    @event
    def close_contact_modal(self) -> None:
        """Cierra el modal de contacto y el visor de captura."""
        self.contact_modal_open = False
        self.contact_preview_open = False

    @event
    def contact_thanks_back(self) -> None:
        """Cierra el aviso de envío y deja visible la página de Contacto."""
        self.contact_thanks_open = False
        self.contact_modal_open = False
        self.contact_preview_open = False
        self.contact_form_success = False
        self.contact_success_message = ""
        self.active_menu = "contacto"
        self._load_static_page("contacto")

    @event
    def set_contact_usage_mode(self, value: str) -> None:
        self.contact_usage_mode = value

    @event
    def set_contact_affected_user(self, value: str) -> None:
        self.contact_affected_user = value

    @event
    def set_contact_message_body(self, value: str) -> None:
        self.contact_message_body = value

    @event
    def set_contact_reply_email(self, value: str) -> None:
        self.contact_reply_email = value

    _CONTACT_PREVIEW_SCRIPT = """
(() => {
  const input = document.getElementById('laim_contact_screenshot');
  if (!input || !input.files || input.files.length === 0) {
    return { data_url: '', file_name: '', mime_type: '' };
  }
  const file = input.files[0];
  const mime = (file.type || '').toLowerCase();
  const name = file.name || '';
  const ok = mime === 'image/jpeg' || mime === 'image/jpg' || mime === 'image/png'
    || /\\.(jpe?g|png)$/i.test(name);
  if (!ok) {
    return { data_url: '', file_name: '', mime_type: '', error: 'Solo PNG o JPG.' };
  }
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => {
      resolve({
        data_url: typeof reader.result === 'string' ? reader.result : '',
        file_name: name,
        mime_type: mime || (name.toLowerCase().endsWith('.png') ? 'image/png' : 'image/jpeg'),
      });
    };
    reader.onerror = () => resolve({ data_url: '', file_name: '', mime_type: '' });
    reader.readAsDataURL(file);
  });
})()
"""

    @event
    def contact_read_screenshot_preview(self, _value: str = "") -> EventHandlerReturn:
        """Lee la captura elegida y alimenta el visor JPG/PNG."""
        return rx.call_script(
            self._CONTACT_PREVIEW_SCRIPT,
            callback=LaimWebState.contact_set_screenshot_preview,
        )

    @event
    def contact_set_screenshot_preview(self, payload: dict[str, object] | None) -> None:
        """Guarda la data URL del visor o lo vacía si no hay imagen válida."""
        if not isinstance(payload, dict):
            self.contact_screenshot_preview_url = ""
            self.contact_screenshot_name = ""
            self.contact_preview_open = False
            return
        error = str(payload.get("error") or "").strip()
        data_url = str(payload.get("data_url") or "").strip()
        if error:
            self.contact_form_error = error
        if not data_url.startswith("data:image/"):
            self.contact_screenshot_preview_url = ""
            self.contact_screenshot_name = ""
            self.contact_preview_open = False
            return
        self.contact_screenshot_preview_url = data_url
        self.contact_screenshot_name = str(payload.get("file_name") or "").strip()
        if self.contact_form_error == "Solo PNG o JPG.":
            self.contact_form_error = ""

    @event
    def contact_open_preview(self) -> None:
        if self.contact_screenshot_preview_url:
            self.contact_preview_open = True

    @event
    def contact_close_preview(self) -> None:
        self.contact_preview_open = False

    def _validate_contact_form(self) -> str:
        """Valida campos del formulario de contacto."""
        if self.contact_usage_mode not in {
            "local",
            "share",
            "connect",
            "remote",
            "other",
        }:
            return "Seleccione un modo de uso válido."
        if not self.contact_reply_email.strip():
            return "Indique un e-mail de respuesta."
        if "@" not in self.contact_reply_email or "." not in self.contact_reply_email:
            return "El e-mail de respuesta no es válido."
        if len(self.contact_message_body.strip()) < 10:
            return "La descripción debe tener al menos 10 caracteres."
        return ""

    _CONTACT_SCREENSHOT_SCRIPT = """
(() => {
  const input = document.getElementById('laim_contact_screenshot');
  if (!input || !input.files || input.files.length === 0) {
    return { screenshot: null };
  }
  const file = input.files[0];
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = reader.result || '';
      const base64 = typeof result === 'string' && result.includes(',')
        ? result.split(',')[1]
        : '';
      resolve({
        screenshot: {
          file_name: file.name,
          mime_type: file.type || 'application/octet-stream',
          data_base64: base64,
        },
      });
    };
    reader.onerror = () => resolve({ screenshot: null });
    reader.readAsDataURL(file);
  });
})()
"""

    @event
    def submit_contact_form(self) -> EventHandlerReturn:
        """Inicia envío del formulario (lee captura en el cliente)."""
        validation_error = self._validate_contact_form()
        if validation_error:
            self.contact_form_error = validation_error
            self.contact_form_success = False
            return None

        self.contact_form_error = ""
        self.contact_form_success = False
        self.contact_success_message = ""
        return rx.call_script(
            self._CONTACT_SCREENSHOT_SCRIPT,
            callback=LaimWebState.contact_submit_with_screenshot,
        )

    @event
    def contact_submit_with_screenshot(
        self, payload: dict[str, object] | None
    ) -> EventHandlerReturn:
        """Recibe captura opcional y lanza envío en background."""
        validation_error = self._validate_contact_form()
        if validation_error:
            self.contact_form_error = validation_error
            return None

        screenshot_data: dict[str, str] | None = None
        if isinstance(payload, dict):
            raw_screenshot = payload.get("screenshot")
            if isinstance(raw_screenshot, dict):
                file_name = str(raw_screenshot.get("file_name", "")).strip()
                mime_type = str(raw_screenshot.get("mime_type", "")).strip()
                data_base64 = str(raw_screenshot.get("data_base64", "")).strip()
                if file_name and mime_type and data_base64:
                    screenshot_data = {
                        "file_name": file_name,
                        "mime_type": mime_type,
                        "data_base64": data_base64,
                    }

        self._pending_contact_screenshot = screenshot_data
        return LaimWebState.submit_contact_form_background

    @rx.event(background=True)
    async def submit_contact_form_background(self) -> None:
        """Envía el mensaje de contacto al middleware."""
        from laim_web.adapters.laim_api_client import laim_submit_contact_message

        async with self:
            validation_error = self._validate_contact_form()
            if validation_error:
                self.contact_form_error = validation_error
                return

            self.contact_submitting = True
            self.contact_form_error = ""
            self.contact_form_success = False
            screenshot = self._pending_contact_screenshot
            self._pending_contact_screenshot = None

            payload: dict[str, object] = {
                "usage_mode": self.contact_usage_mode,
                "affected_user_info": self.contact_affected_user.strip(),
                "message_body": self.contact_message_body.strip(),
                "reply_email": self.contact_reply_email.strip(),
            }
            if screenshot:
                payload["screenshot"] = screenshot

            access_token = self.access_token if self.is_logged_in else ""
            session_token = self.session_token if self.is_logged_in else ""

        result = laim_submit_contact_message(
            payload=payload,
            access_token=access_token,
            session_token=session_token,
        )

        async with self:
            self.contact_submitting = False
            if result.get("success"):
                numero_caso = int(result.get("numero_caso") or result.get("message_id") or 0)
                self.contact_form_success = True
                self.contact_case_number = numero_caso
                self.contact_success_message = ""
                self.contact_modal_open = False
                self.contact_thanks_open = True
                self.contact_affected_user = (
                    self.user_name.strip() if self.is_logged_in else ""
                )
                self.contact_message_body = ""
                self.contact_screenshot_preview_url = ""
                self.contact_screenshot_name = ""
                self.contact_preview_open = False
                if not self.is_logged_in:
                    self.contact_reply_email = ""
                return

            self.contact_form_error = result.get(
                "error", "No se pudo enviar el mensaje. Inténtelo más tarde."
            )


    @rx.var
    def ticket_edition_label(self) -> str:
        """Edición mostrada en el alta (snapshot community_edition en v1).

        Misma etiqueta que el detalle del ticket (display_format.edition_label).
        """
        return edition_label(DEFAULT_EDITION)

    @event
    def set_ticket_subject(self, value: str) -> None:
        self.ticket_subject = value

    @event
    def set_ticket_body(self, value: str) -> None:
        self.ticket_body = value

    @event
    def set_ticket_reply_body(self, value: str) -> None:
        self.ticket_reply_body = value

    @event
    def close_ticket_create(self) -> None:
        self.ticket_create_open = False

    @event
    def close_ticket_status(self) -> None:
        self.ticket_status_open = False

    @event
    def open_ticket_create(self) -> None:
        self.ticket_create_open = True
        self.ticket_form_error = ""
        self.ticket_form_success = ""
        self.ticket_subject = ""
        self.ticket_body = ""

    @rx.event(background=True)
    async def open_ticket_status(self) -> None:
        from laim_web.adapters.laim_api_client import laim_list_my_tickets

        async with self:
            self.ticket_status_open = True
            self.ticket_list_error = ""
            self.ticket_detail_id = 0
            access_token = self.access_token
            session_token = self.session_token
        result = laim_list_my_tickets(access_token=access_token, session_token=session_token)
        async with self:
            if not result.get("success"):
                self.ticket_list_error = result.get("error", "No se pudieron cargar los tickets.")
                self.ticket_items = []
                return
            items = []
            for raw in result.get("items") or []:
                items.append(
                    {
                        "id": int(raw.get("id") or 0),
                        "subject": str(raw.get("subject") or ""),
                        "estado_nombre": str(raw.get("estado_nombre") or raw.get("estado_clave") or ""),
                        "opened_at": format_display_datetime(raw.get("opened_at")),
                    }
                )
            self.ticket_items = items

    @rx.event(background=True)
    async def submit_ticket(self) -> None:
        from laim_web.adapters.laim_api_client import laim_create_ticket

        async with self:
            subject = self.ticket_subject.strip()
            body = self.ticket_body.strip()
            if len(subject) < 5 or len(body) < 10:
                self.ticket_form_error = "Escriba un asunto (5+) y una descripción (10+)."
                return
            self.ticket_submitting = True
            self.ticket_form_error = ""
            access_token = self.access_token
            session_token = self.session_token
        result = laim_create_ticket(
            {"subject": subject, "body": body},
            access_token=access_token,
            session_token=session_token,
        )
        async with self:
            self.ticket_submitting = False
            if result.get("success"):
                ticket = result.get("ticket") or {}
                numero = int(ticket.get("id") or 0)
                self.ticket_form_success = f"Ticket #{numero} creado." if numero else "Ticket creado."
                self.ticket_subject = ""
                self.ticket_body = ""
                return
            self.ticket_form_error = result.get("error", "No se pudo crear el ticket.")

    @rx.event(background=True)
    async def open_ticket_detail(self, ticket_id: int) -> None:
        from laim_web.adapters.laim_api_client import laim_get_my_ticket

        async with self:
            access_token = self.access_token
            session_token = self.session_token
        result = laim_get_my_ticket(int(ticket_id), access_token=access_token, session_token=session_token)
        async with self:
            if not result.get("success"):
                self.ticket_list_error = result.get("error", "No se pudo abrir el ticket.")
                return
            ticket = result.get("ticket") or {}
            self.ticket_detail_id = int(ticket.get("id") or 0)
            self.ticket_detail_subject = str(ticket.get("subject") or "")
            self.ticket_detail_estado = str(ticket.get("estado_nombre") or ticket.get("estado_clave") or "")
            self.ticket_detail_edition = edition_label(ticket.get("edition"))
            self.ticket_detail_readonly = bool(ticket.get("readonly"))
            self.ticket_reply_body = ""
            if self.ticket_notif_ticket_id == int(ticket.get("id") or 0):
                self.ticket_notif_open = False
                self.ticket_notif_id = 0
            messages = []
            for raw in result.get("messages") or []:
                messages.append(
                    {
                        "actor_name": public_ticket_actor(
                            str(raw.get("actor_name") or raw.get("autor") or "")
                        ),
                        "created_at": format_display_datetime(raw.get("created_at")),
                        "cuerpo": str(raw.get("cuerpo") or ""),
                    }
                )
            self.ticket_messages = messages

    @rx.event(background=True)
    async def submit_ticket_reply(self) -> None:
        from laim_web.adapters.laim_api_client import laim_reply_my_ticket

        async with self:
            ticket_id = self.ticket_detail_id
            body = self.ticket_reply_body.strip()
            if ticket_id <= 0 or not body:
                return
            self.ticket_replying = True
            access_token = self.access_token
            session_token = self.session_token
        result = laim_reply_my_ticket(
            ticket_id, body, access_token=access_token, session_token=session_token
        )
        async with self:
            self.ticket_replying = False
            if not result.get("success"):
                self.ticket_list_error = result.get("error", "No se pudo responder.")
                return
            self.ticket_reply_body = ""
        yield LaimWebState.open_ticket_detail(ticket_id)

    @rx.event(background=True)
    async def poll_ticket_notifications(self) -> None:
        """Carga pendientes. No hace ack: el poll no marca leída."""
        from laim_web.adapters.laim_api_client import laim_ticket_notifications_pending

        async with self:
            if not self.is_logged_in or self.ticket_notif_open:
                return
            access_token = self.access_token
            session_token = self.session_token
            session_id = self.session_id
        result = await asyncio.to_thread(
            laim_ticket_notifications_pending,
            access_token=access_token,
            session_token=session_token,
        )
        async with self:
            if self.session_id != session_id or not result.get("success"):
                return
            items = result.get("items") or []
            if not items:
                return
            first = items[0]
            self.ticket_notif_id = int(first.get("id") or 0)
            self.ticket_notif_ticket_id = int(first.get("ticket_id") or 0)
            self.ticket_notif_subject = str(first.get("subject") or "")
            self.ticket_notif_tipo = str(first.get("tipo") or "")
            self.ticket_notif_open = True

    @rx.event(background=True)
    async def ack_ticket_notification(self, open_ticket: bool = False) -> None:
        """Ack explícito al cerrar o al abrir el ticket avisado."""
        from laim_web.adapters.laim_api_client import laim_ack_ticket_notification

        async with self:
            notif_id = self.ticket_notif_id
            ticket_id = self.ticket_notif_ticket_id
            access_token = self.access_token
            session_token = self.session_token
            self.ticket_notif_open = False
            self.ticket_notif_id = 0
        if notif_id > 0:
            laim_ack_ticket_notification(
                notif_id, access_token=access_token, session_token=session_token
            )
        if open_ticket and ticket_id > 0:
            async with self:
                self.active_menu = "soporte"
                self._load_static_page("soporte")
                self.ticket_status_open = True
            yield LaimWebState.open_ticket_detail(ticket_id)

    @rx.event(background=True)
    async def poll_install_notifications(self) -> None:
        """Carga propuestas pendientes. El poll no hace ack."""
        from laim_web.adapters.laim_api_client import laim_install_notifications_pending

        async with self:
            if not self.is_logged_in or self.install_notif_open:
                return
            access_token = self.access_token
            session_token = self.session_token
            session_id = self.session_id
        result = await asyncio.to_thread(
            laim_install_notifications_pending,
            access_token=access_token,
            session_token=session_token,
        )
        async with self:
            if self.session_id != session_id or not result.get("success"):
                return
            items = result.get("items") or []
            if not items:
                return
            first = items[0]
            alias = str(first.get("display_name") or "").strip()
            host = str(first.get("hostname") or "")
            self.install_notif_id = int(first.get("id") or 0)
            self.install_notif_label = alias or host
            self.install_notif_open = True

    @rx.event(background=True)
    async def ack_install_notification(self, open_registro: bool = False) -> None:
        """Ack explícito al cerrar o al ir a Registro."""
        from laim_web.adapters.laim_api_client import laim_ack_install_notification

        async with self:
            notif_id = self.install_notif_id
            access_token = self.access_token
            session_token = self.session_token
            self.install_notif_open = False
            self.install_notif_id = 0
            self.install_notif_label = ""
        if notif_id > 0:
            laim_ack_install_notification(
                notif_id, access_token=access_token, session_token=session_token
            )
        if open_registro:
            async with self:
                self.active_menu = "registro"
                self._load_static_page("registro")
            yield LaimWebState.load_installations


    @event
    def handle_page_action(self, action_key: str) -> EventHandlerReturn:
        """Ejecuta acciones de botones bajo el contenido markdown."""
        if action_key == "support_ticket":
            return LaimWebState.open_ticket_create
        if action_key == "support_status":
            return LaimWebState.open_ticket_status
        if action_key == "support_email":
            self.active_menu = "contacto"
            self._load_static_page("contacto")
            return None
        if action_key == "go_installers":
            if self.is_logged_in:
                self.active_menu = "instaladores"
                self._load_static_page("instaladores")
                return None
            self.login_modal_open = True
            return None

        from laim_web.help_manuals import BACK_TO_MANUALES_ACTION, menu_for_action

        if action_key == BACK_TO_MANUALES_ACTION:
            self.active_menu = "manuales"
            self._load_static_page("manuales")
            return None

        help_menu = menu_for_action(action_key)
        if help_menu is not None:
            self.active_menu = help_menu
            self._load_static_page(help_menu)
            return None

        navigate_to_menu = {
            "faq_to_support": "soporte",
            "faq_privacy": "faq",
            "faq_security": "manuales",
            "go_documentacion": "documentacion",
            "manual_user": "manuales",
            "custom_howto": "modelos_personalizados",
        }
        if action_key in navigate_to_menu:
            target = navigate_to_menu[action_key]
            self.active_menu = target
            self._load_static_page(target)
            return None

        if action_key == "catalog_base_models":
            self.base_models_catalog_open = True
            return None

        if action_key == "recommended_model":
            self.recommended_model_open = True
            return None

        if action_key == "compare_requirements":
            self.compare_requirements_open = True
            return None

        pending_messages = {
            "view_requirements": (
                "Consulte Manuales → Configuración segura para requisitos detallados."
            ),
            "catalog_specialized": (
                "Los modelos especializados se listarán aquí cuando estén asignados a su cuenta."
            ),
            "agents_catalog": (
                "En el cliente: Config › Agentes o el comando laim agents. "
                "Skills y tools se asignan ahí; usted confirma lo delicado."
            ),
            "addons_catalog": (
                "El catálogo de complementos se ampliará en próximas versiones."
            ),
            "addons_integrations": (
                "Las integraciones recomendadas se anunciarán en las notas de versión."
            ),
            "addons_changelog": (
                "Las notas de versión se publicarán en esta misma sección."
            ),
        }
        message = pending_messages.get(
            action_key,
            "Funcionalidad en preparación. Consulte Soporte si lo necesita con urgencia.",
        )
        return rx.toast.info(message)

    # ------------------------------------------------------------------
    # Instaladores
    # ------------------------------------------------------------------

    @event
    def select_installers_edition(self, edition: str) -> None:
        """Elige community_edition o advance. Advance solo muestra el modal
        "En construcción / Under construction" — de pago, sin flujo real todavía."""
        if edition == "advance":
            self.show_advance_construction_modal = True
            return
        self.installers_edition = edition
        self.installers_platform = ""
        self.installers_latest = ""
        self.installers_error = ""

    @event
    def close_advance_construction_modal(self) -> None:
        self.show_advance_construction_modal = False

    @event
    def close_base_models_catalog(self) -> None:
        """Cierra el modal de referencia blue/green."""
        self.base_models_catalog_open = False

    @event
    def close_recommended_model(self) -> None:
        """Cierra la mini-guía de recomendación por hardware."""
        self.recommended_model_open = False

    @event
    def close_compare_requirements(self) -> None:
        """Cierra la comparativa monopuesto / Share."""
        self.compare_requirements_open = False

    @rx.event(background=True)
    async def select_installers_platform(self, platform: str) -> None:
        """Consulta el último instalador publicado para edition/platform.
        Los parches no se listan aquí: los detecta el cliente LAIM."""
        async with self:
            self.installers_platform = platform
            self.installers_loading = True
            self.installers_error = ""
            self.installers_latest = ""
            edition = self.installers_edition
            access_token = self.access_token
            session_token = self.session_token

        from laim_web.adapters.laim_api_client import get_laim_product_list

        data = get_laim_product_list(edition, "installer", platform, access_token, session_token)
        async with self:
            if data.get("success") is False:
                self.installers_error = data.get("error") or "Error obteniendo versiones disponibles."
            else:
                latest = data.get("latest") or ""
                if not latest:
                    self.installers_error = "Todavía no hay ninguna versión publicada para esta plataforma."
                self.installers_latest = latest

            self.installers_loading = False

    @rx.var
    def installers_download_url(self) -> str:
        if not self.installers_latest or not self.installers_platform:
            return ""
        version, _, filename = self.installers_latest.partition("/")
        if not filename:
            return ""
        from laim_web.adapters.laim_api_client import get_laim_product_download_url

        return get_laim_product_download_url(
            self.installers_edition, "installer", self.installers_platform, version, filename
        )

    @rx.var
    def installers_version(self) -> str:
        version, _, _ = self.installers_latest.partition("/")
        return version

    @rx.var
    def installers_filename(self) -> str:
        _, _, filename = self.installers_latest.partition("/")
        return filename

    @rx.var
    def installers_script_command(self) -> str:
        """Comando de terminal: curl|bash (mac/linux) o curl.exe -o (Windows)."""
        if self.installers_platform in ("mac_intel", "mac_silicon", "linux_deb", "linux_rpm"):
            from laim_web.adapters.laim_api_client import get_laim_product_script_command

            return get_laim_product_script_command(self.installers_edition, self.installers_platform)
        if self.installers_platform == "windows":
            url = self.installers_download_url
            filename = self.installers_filename
            if not url or not filename:
                return ""
            return f'curl.exe -fsSL "{url}" -o "{filename}"'
        return ""

    @event
    def copy_installers_script(self) -> EventHandlerReturn:
        """Copia el comando y registra el uso (sesión opcional)."""
        command = self.installers_script_command
        if not command:
            return None
        try:
            from laim_web.adapters.laim_api_client import laim_auditoria_instalador

            laim_auditoria_instalador(
                "copia_script",
                self.installers_edition,
                self.installers_platform,
                version=self.installers_version,
                filename=self.installers_filename,
                access_token=self.access_token,
                session_token=self.session_token,
            )
        except Exception:
            pass
        return rx.set_clipboard(command)

    @event
    def record_installers_download(self) -> None:
        """Clic en Descargar del navegador."""
        if not self.installers_platform:
            return
        try:
            from laim_web.adapters.laim_api_client import laim_auditoria_instalador

            laim_auditoria_instalador(
                "descarga",
                self.installers_edition,
                self.installers_platform,
                version=self.installers_version,
                filename=self.installers_filename,
                access_token=self.access_token,
                session_token=self.session_token,
            )
        except Exception:
            pass

    def _load_permissions_after_login(
        self, identity_type_id: int, access_token: str, session_token: str
    ) -> dict[str, Any]:
        """Obtiene permisos de bajo nivel desde el middleware."""
        from laim_web.adapters.laim_api_client import laim_get_session_permissions

        response = laim_get_session_permissions(
            identity_type_id=identity_type_id,
            access_token=access_token,
            session_token=session_token,
        )
        if response.get("success"):
            return response.get("permissions", {})
        return {}

    def _apply_laim_login_success(
        self,
        result: dict[str, Any],
        *,
        user_email_fallback: str = "",
    ) -> bool:
        """Aplica tokens y permisos tras un login API exitoso."""
        if not result.get("success"):
            self.error_message = result.get("error", "Error de autenticación")
            return False

        permissions = self._load_permissions_after_login(
            identity_type_id=int(result.get("identity_type_id", 0)),
            access_token=result.get("access_token", ""),
            session_token=result.get("session_token", ""),
        )
        self.load_user_data(
            user_id=int(result.get("user_id", 0)),
            organization_id=int(result.get("organization_id", 0)),
            identity_type_id=int(result.get("identity_type_id", 0)),
            user_name=result.get("user_name", ""),
            user_email=str(result.get("user_email", "") or user_email_fallback),
            user_mobile=result.get("user_mobile", ""),
            access_token=result.get("access_token", ""),
            session_token=result.get("session_token", ""),
            permissions=permissions,
            access_expires_at=int(result.get("access_expires_at", 0)),
            session_expires_at=int(result.get("session_expires_at", 0)),
            session_id=result.get("session_id", ""),
        )
        preserve = bool(self.login_preserve_place)
        self.login_preserve_place = False
        self.login_modal_open = False
        self.register_modal_open = False
        self.register_message = ""
        self.login_password = ""
        self.error_message = ""
        self.login_error = ""
        if not preserve:
            self.active_menu = "instaladores"
            self._load_static_page("instaladores")
        else:
            self._load_static_page(self.active_menu)
            if self.active_menu == "config_foro" and self.forum_admin_view != "hub":
                self.forum_admin_open_view(self.forum_admin_view)
        # Reclama el bucle de renovación: lo lanza quien llama.
        self._token_renewal_heartbeat = _wall_clock()
        return True

    def _post_login_events(self) -> list[Any]:
        """Bucles, auditoría y (con permiso de cookies) la cookie de reanudación."""
        now = _wall_clock()
        events: list[Any] = [LaimWebState.auto_renew_tokens_loop]
        self._token_renewal_heartbeat = now
        if loop_heartbeat_is_stale(self._auditoria_heartbeat_at, AUDITORIA_LOOP_INTERVAL, now):
            self._auditoria_heartbeat_at = now
            events.append(LaimWebState.auditoria_heartbeat_loop)
        events.append(LaimWebState.record_auditoria_seccion_bg(self.active_menu))
        events.append(
            rx.call_script(
                session_resume.READ_CONSENT_SCRIPT,
                callback=LaimWebState.resume_consent_checked,
            )
        )
        return events

    @event
    def handle_login(self) -> EventHandlerReturn:
        """Procesa login contra middleware LAIM con los valores del estado."""
        return self._perform_login(self.login_username, self.login_password)

    @event
    def handle_login_submit(self, form_data: dict[str, Any]) -> EventHandlerReturn:
        """Envío del formulario de login (botón o Enter).

        Usa los valores reales de los campos: el autorrelleno del navegador
        puede no disparar on_change y dejar el estado vacío.
        """
        username = str(form_data.get("username", self.login_username) or "").strip()
        password = str(form_data.get("password", self.login_password) or "")
        self.login_username = username
        self.login_password = password
        return self._perform_login(username, password)

    def _perform_login(self, username: str, password: str) -> EventHandlerReturn:
        from laim_web.adapters.laim_api_client import laim_login

        self.loading = True
        self.error_message = ""
        self.login_error = ""

        result = laim_login(username, password)

        if self._apply_laim_login_success(result):
            self.loading = False
            return self._post_login_events()

        self.loading = False

    @event
    def handle_logout(self) -> EventHandlerReturn:
        """Cierra sesión LAIM y vuelve al área pública."""
        from laim_web.adapters.laim_api_client import laim_logout

        access_token = self.access_token
        session_token = self.session_token

        # Los bucles ven el id vacío y terminan en su siguiente vuelta.
        self._token_renewal_loop_id = ""
        self._token_renewal_heartbeat = 0.0
        self._auditoria_loop_id = ""
        self._auditoria_heartbeat_at = 0.0
        self.forum_poll_enabled = False

        if access_token and session_token:
            laim_logout(access_token, session_token)

        self.login_preserve_place = False
        self.clear_session()
        self.is_logged_in = False
        self.active_menu = "inicio"
        self._load_static_page("inicio")
        self.login_username = ""
        self.login_password = ""
        self.error_message = ""
        self.login_error = ""
        self.login_modal_open = False
        self.register_modal_open = False
        self.register_message = ""

        # La cookie HttpOnly solo la puede caducar el servidor.
        return [rx.call_script(session_resume.clear_cookie_script()), rx.redirect("/")]

    def check_token_expiration(self) -> dict[str, Any]:
        """Evalúa expiración de tokens JWT."""
        from laim_web.adapters.laim_api_client import RENEWAL_THRESHOLD_SECONDS

        now = int(time.time())
        seconds_until_access = self.access_token_expires_at - now
        seconds_until_session = self.session_token_expires_at - now
        session_expired = seconds_until_session <= 0
        needs_renewal = seconds_until_access < RENEWAL_THRESHOLD_SECONDS
        return {
            "needs_renewal": needs_renewal,
            "session_expired": session_expired,
            "seconds_until_access_expires": seconds_until_access,
            "seconds_until_session_expires": seconds_until_session,
        }

    def ensure_tokens_valid(self) -> bool:
        """Renueva tokens si el access token está próximo a expirar."""
        from laim_web.adapters.laim_api_client import ensure_valid_tokens

        if not self.access_token or not self.session_token:
            return False

        result = ensure_valid_tokens(
            access_token=self.access_token,
            session_token=self.session_token,
            access_expires_at=self.access_token_expires_at,
            session_expires_at=self.session_token_expires_at,
        )

        outcome = result.get("outcome")
        if outcome in ("auth_rejected", "expired"):
            self._open_relogin_in_place(str(result.get("error") or ""))
            return False

        if result.get("renewed"):
            self.update_tokens(
                access_token=result["access_token"],
                session_token=result["session_token"],
                access_expires_at=result["access_expires_at"],
                session_expires_at=result["session_expires_at"],
            )

        # «transient»: la sesión sigue; el bucle vuelve a intentarlo.
        return True

    def _clear_session_local(self) -> None:
        """Limpia la sesión del estado sin tocar Redis (para usar bajo el lock)."""
        laim_shared_module.unwrap_handler(
            laim_shared_module.SharedSessionState.clear_session
        )(self)
        self.current_app = "laimweb"
        self._resume_id_hash = ""
        self.forum_poll_enabled = False

    def clear_session(self) -> None:
        """Logout: borra tokens y el id de reanudación en Redis."""
        resume_hash = self._resume_id_hash
        laim_shared_module.unwrap_handler(LaimSharedSessionState.clear_session)(self)
        self._resume_id_hash = ""
        self.forum_poll_enabled = False
        if resume_hash:
            session_resume.revoke_resume_hash(resume_hash)

    def _open_relogin_in_place(self, message: str = "", *, remote_cleanup: bool = True) -> None:
        """Pide de nuevo el login sin sacar al usuario de la página actual.

        Con ``remote_cleanup=False`` no toca Redis: el bucle de fondo lo
        borra después, fuera del lock.
        """
        menu = self.active_menu
        forum_view = self.forum_admin_view
        self.login_preserve_place = True
        self.login_error = message or "Su sesión ha expirado. Inicie sesión para continuar."
        self.error_message = self.login_error
        if remote_cleanup:
            self.clear_session()
        else:
            self._clear_session_local()
        self.is_logged_in = False
        self.active_menu = menu
        self.forum_admin_view = forum_view
        self.login_modal_open = True
        self._token_renewal_loop_id = ""
        self._token_renewal_heartbeat = 0.0

    def _handle_renewal_session_expired(self, *, remote_cleanup: bool = True) -> None:
        """La sesión JWT terminó: el modal de login queda sobre la página actual."""
        self._open_relogin_in_place(
            "Su sesión ha expirado. Inicie sesión para continuar.",
            remote_cleanup=remote_cleanup,
        )

    def _renewal_snapshot(self) -> RenewalSnapshot:
        """Copia (bajo el lock) de lo que necesita un paso de renovación."""
        return RenewalSnapshot(
            session_id=self.session_id,
            access_token=self.access_token,
            session_token=self.session_token,
            access_expires_at=int(self.access_token_expires_at or 0),
            session_expires_at=int(self.session_token_expires_at or 0),
            last_activity=self.last_activity,
            user_id=int(self.user_id or 0),
            organization_id=int(self.organization_id or 0),
            resume_hash=self._resume_id_hash,
        )

    def _apply_renewal_decision(
        self, decision: RenewalDecision, snap: RenewalSnapshot
    ) -> str:
        """Aplica (bajo el lock) el resultado de un paso de renovación.

        Returns:
            El motivo para parar el bucle, o "" si sigue.
        """
        if not self.is_logged_in or self.session_id != snap.session_id:
            return STOP_SESSION_CHANGED
        if decision.outcome in (OUTCOME_RENEWED, OUTCOME_ADOPTED) and decision.tokens:
            if self.session_token != snap.session_token:
                # Alguien ya actualizó los tokens mientras tanto: ganan los suyos.
                return ""
            tokens = decision.tokens
            self.access_token = tokens["access_token"]
            self.session_token = tokens["session_token"]
            self.access_token_expires_at = int(tokens["access_expires_at"])
            self.session_token_expires_at = int(tokens["session_expires_at"])
            self.last_activity = str(tokens.get("updated_at") or self.last_activity)
            return ""
        if decision.outcome == OUTCOME_TRANSIENT:
            _session_logger.warning(
                "[LAIM SESSION] renovación aplazada (fallo transitorio %s) sid=%s",
                decision.detail,
                _mask(snap.session_id),
            )
            return ""
        if decision.outcome == OUTCOME_AUTH_REJECTED:
            from laim_web.adapters.laim_api_client import MSG_SESSION_EXPIRED

            self._open_relogin_in_place(MSG_SESSION_EXPIRED, remote_cleanup=False)
            return STOP_AUTH_REJECTED
        if decision.outcome == OUTCOME_SESSION_EXPIRED:
            self._handle_renewal_session_expired(remote_cleanup=False)
            return STOP_SESSION_EXPIRED
        return ""

    @rx.event(background=True)
    async def auto_renew_tokens_loop(self) -> EventHandlerReturn:
        """Renueva tokens y sondea foro/avisos mientras el cliente siga ahí.

        Cada vuelta: lee bajo el lock, llama a Redis y al middleware sin
        él (en un hilo) y escribe bajo el lock si la sesión no cambió.
        Para si el cliente lleva 120 s sin socket, si la sesión caducó o
        fue rechazada, o si otro bucle tomó el relevo.
        """
        from laim_web.adapters.laim_api_client import laim_forum_get_poll_interval_seconds

        loop_id = uuid.uuid4().hex
        async with self:
            if not self.is_logged_in or not self.session_token:
                return
            self._token_renewal_loop_id = loop_id
            self._token_renewal_heartbeat = _wall_clock()
            client_token = self.router.session.client_token
        _session_logger.info(
            "[LAIM SESSION] loop start name=renewal token=%s pid=%s",
            _mask(client_token),
            session_loops.worker_pid(),
        )
        tracker = ClientPresenceTracker()
        reason = ""
        cleanup: tuple[str, str] | None = None
        while True:
            async with self:
                if self._token_renewal_loop_id != loop_id:
                    reason = STOP_SUPERSEDED
                    break
                if not self.is_logged_in or not self.session_token:
                    reason = STOP_LOGGED_OUT
                    break
                self._token_renewal_heartbeat = _wall_clock()
                snap = self._renewal_snapshot()
                poll_forum = bool(self.forum_poll_enabled)
            present = await _presence_probe(client_token)
            if tracker.should_stop(present, _mono_clock()):
                reason = STOP_CLIENT_GONE
                break
            decision = await asyncio.to_thread(
                run_renewal_step, snap, now=int(_wall_clock())
            )
            async with self:
                stop = self._apply_renewal_decision(decision, snap)
            if stop:
                reason = stop
                if stop in (STOP_AUTH_REJECTED, STOP_SESSION_EXPIRED):
                    cleanup = (snap.session_id, snap.resume_hash)
                break
            if present is not False:
                if poll_forum:
                    yield LaimWebState.forum_poll_tick_bg
                yield LaimWebState.poll_ticket_notifications
                yield LaimWebState.poll_install_notifications
            interval = (
                laim_forum_get_poll_interval_seconds() if poll_forum else RENEWAL_LOOP_INTERVAL
            )
            await _loop_sleep(interval)
        if cleanup:
            await asyncio.to_thread(_cleanup_remote_session, *cleanup)
        async with self:
            if self._token_renewal_loop_id == loop_id:
                self._token_renewal_loop_id = ""
                self._token_renewal_heartbeat = 0.0
        _session_logger.info(
            "[LAIM SESSION] loop stop name=renewal reason=%s token=%s",
            reason,
            _mask(client_token),
        )

    # ------------------------------------------------------------------
    # Reanudación de sesión (cookie __Host-laim_resume, con consentimiento)
    # ------------------------------------------------------------------

    def _resume_profile(self) -> dict[str, Any]:
        return {
            "user_id": int(self.user_id or 0),
            "organization_id": int(self.organization_id or 0),
            "identity_type_id": int(self.identity_type_id or 0),
            "user_name": self.user_name,
            "user_email": self.user_email,
            "user_mobile": self.user_mobile,
        }

    @rx.event(background=True)
    async def resume_consent_checked(self, consent: str) -> EventHandlerReturn:
        """Tras el login: solo con «accepted» se crea el id y se pide la cookie."""
        if str(consent or "") != session_resume.CONSENT_ACCEPTED:
            return
        async with self:
            if not self.is_logged_in or not self.session_id:
                return
            session_id = self.session_id
            old_hash = self._resume_id_hash
            profile = self._resume_profile()
            expires_at = int(self.session_token_expires_at or 0)
            user_agent = self.router.headers.user_agent
        if old_hash:
            await asyncio.to_thread(session_resume.revoke_resume_hash, old_hash)
        try:
            _rid, new_hash, nonce = await asyncio.to_thread(
                session_resume.store_resume,
                session_id,
                user_agent,
                profile,
                expires_at,
                _wall_clock(),
            )
        except Exception as exc:  # noqa: BLE001
            _session_logger.warning(
                "[LAIM SESSION] resume no creado: %s", type(exc).__name__
            )
            return
        async with self:
            still_same = self.session_id == session_id and self.is_logged_in
            if still_same:
                self._resume_id_hash = new_hash
        if not still_same:
            await asyncio.to_thread(session_resume.revoke_resume_hash, new_hash)
            return
        yield rx.call_script(session_resume.set_cookie_script(nonce))

    @rx.event(background=True)
    async def resume_session_bg(self) -> EventHandlerReturn:
        """Recupera la sesión desde la cookie de reanudación (token nuevo de Reflex)."""
        async with self:
            if self.is_logged_in:
                return
            resume_id = session_resume.resume_id_from_cookie_header(
                self.router.headers.cookie
            )
            user_agent = self.router.headers.user_agent
            client_token = self.router.session.client_token
        if not resume_id:
            return
        result = await asyncio.to_thread(
            session_resume.attempt_resume, resume_id, user_agent, _wall_clock()
        )
        if not result.ok:
            _session_logger.info(
                "[LAIM SESSION] resume rejected reason=%s token=%s",
                result.reason,
                _mask(client_token),
            )
            if not result.transient:
                # Cookie inválida: que el servidor la caduque.
                yield rx.call_script(session_resume.clear_cookie_script())
            return
        events: list[Any] = []
        raced = False
        async with self:
            raced = bool(self.is_logged_in)
        if raced:
            # Otra vía ya inició sesión en esta pestaña: el id nuevo sobra.
            await asyncio.to_thread(session_resume.revoke_resume_hash, result.new_hash)
            return
        async with self:
            if self.is_logged_in:
                return
            profile = result.profile
            tokens = result.tokens
            self.load_user_data(
                user_id=int(profile.get("user_id") or 0),
                organization_id=int(profile.get("organization_id") or 0),
                identity_type_id=int(profile.get("identity_type_id") or 0),
                user_name=str(profile.get("user_name") or ""),
                user_email=str(profile.get("user_email") or ""),
                user_mobile=str(profile.get("user_mobile") or ""),
                access_token=tokens["access_token"],
                session_token=tokens["session_token"],
                permissions=result.permissions,
                access_expires_at=int(tokens["access_expires_at"]),
                session_expires_at=int(tokens["session_expires_at"]),
                session_id=result.session_id,
                persist=False,
            )
            self.last_activity = str(tokens.get("updated_at") or self.last_activity)
            self._resume_id_hash = result.new_hash
            self.login_modal_open = False
            self.login_preserve_place = False
            self._sync_menu_for_session()
            events.extend(self._loop_start_events(_wall_clock()))
            events.append(LaimWebState.record_auditoria_seccion_bg(self.active_menu))
        _session_logger.info(
            "[LAIM SESSION] resume ok token=%s sid=%s",
            _mask(client_token),
            _mask(result.session_id),
        )
        if result.nonce:
            events.append(rx.call_script(session_resume.set_cookie_script(result.nonce)))
        for item in events:
            yield item

    def _mask_serial(self, serial: str) -> str:
        parts = [p for p in str(serial or "").split("-") if p]
        if len(parts) < 2:
            return "••••"
        hidden = [parts[0]] + ["••••"] * (len(parts) - 2) + [parts[-1]]
        return "-".join(hidden)

    def _public_install_row(self, row: dict[str, Any]) -> dict[str, str]:
        serial = str(row.get("serial_number") or "")
        return {
            "installation_id": str(row.get("installation_id") or ""),
            "serial_number": serial,
            "serial_masked": self._mask_serial(serial),
            "hostname": str(row.get("hostname") or ""),
            "display_name": str(row.get("display_name") or ""),
            "operating_system": str(row.get("operating_system") or ""),
            "edition": str(row.get("edition") or "community_edition"),
            "origin": str(row.get("origin") or ""),
            "status": str(row.get("status") or ""),
            "proposed_at": str(row.get("proposed_at") or ""),
            "registered_at": str(row.get("registered_at") or ""),
        }

    def set_install_serial(self, value: str) -> None:
        self.install_serial = value
        self.install_serial_valid = False
        self.install_serial_error = ""

    def set_install_hostname(self, value: str) -> None:
        self.install_hostname = value

    def set_install_display_name(self, value: str) -> None:
        self.install_display_name = value

    def set_install_os(self, value: str) -> None:
        self.install_os = value

    def set_install_edition(self, value: str) -> None:
        self.install_edition = value


    def open_install_instructions(self) -> None:
        self.install_instructions_open = True

    def close_install_instructions(self) -> None:
        self.install_instructions_open = False

    def open_manual_register(self) -> None:
        self.install_form_open = True
        self.install_editing = False
        self.install_edit_id = ""
        self.install_serial = ""
        self.install_serial_valid = False
        self.install_serial_error = ""
        self.install_hostname = ""
        self.install_display_name = ""
        self.install_os = "mac"
        self.install_edition = "community_edition"
        self.install_form_error = ""
        self.install_form_success = ""

    def close_install_form(self) -> None:
        self.install_form_open = False
        self.install_editing = False
        self.install_edit_id = ""
        self.install_form_error = ""
        self.install_form_success = ""

    def open_installation(self, installation_id: str) -> None:
        iid = str(installation_id)
        row = next((r for r in self.install_items if r.get("installation_id") == iid), None)
        if row is None:
            return
        self.install_form_open = True
        self.install_editing = True
        self.install_edit_id = iid
        self.install_serial = row.get("serial_number") or ""
        self.install_serial_valid = True
        self.install_serial_error = ""
        self.install_hostname = row.get("hostname") or ""
        self.install_display_name = row.get("display_name") or ""
        self.install_os = row.get("operating_system") or "mac"
        self.install_edition = "community_edition"
        self.install_form_error = ""
        self.install_form_success = ""

    @event
    def load_installations(self) -> None:
        from laim_web.adapters.laim_api_client import laim_list_installations

        result = laim_list_installations(self.access_token, self.session_token)
        if not result.get("success"):
            self.install_list_error = str(result.get("error") or "No se pudieron cargar las instalaciones")
            self.install_items = []
            return
        self.install_list_error = ""
        self.install_items = [self._public_install_row(r) for r in result.get("items") or []]
        blob = str(self.install_items)
        if "master_key" in blob:
            self.install_items = []
            self.install_list_error = "Respuesta inválida"

    @event
    def verify_install_serial(self) -> None:
        from laim_web.adapters.laim_api_client import laim_verify_serial

        serial = (self.install_serial or "").strip()
        if self.install_editing:
            return
        if not serial:
            self.install_serial_valid = False
            self.install_serial_error = ""
            return
        result = laim_verify_serial(serial, self.access_token, self.session_token)
        if result.get("valid"):
            self.install_serial_valid = True
            self.install_serial_error = ""
            return
        self.install_serial_valid = False
        self.install_serial_error = str(
            result.get("error") or "El número de serie no es válido"
        )

    @event
    def save_installation(self) -> None:
        from laim_web.adapters.laim_api_client import (
            laim_register_installation,
            laim_update_installation,
        )

        self.install_saving = True
        self.install_form_error = ""
        self.install_form_success = ""
        try:
            if self.install_editing:
                result = laim_update_installation(
                    int(self.install_edit_id),
                    {
                        "operating_system": self.install_os,
                        "edition": "community_edition",
                        "display_name": self.install_display_name.strip(),
                    },
                    self.access_token,
                    self.session_token,
                )
            else:
                if not self.install_serial_valid:
                    self.install_form_error = "Valide el número de serie antes de guardar"
                    return
                result = laim_register_installation(
                    {
                        "serial_number": self.install_serial.strip(),
                        "hostname": self.install_hostname.strip(),
                        "operating_system": self.install_os,
                        "edition": "community_edition",
                        "display_name": self.install_display_name.strip(),
                    },
                    self.access_token,
                    self.session_token,
                )
            if not result.get("success"):
                self.install_form_error = str(result.get("error") or "No se pudo guardar")
                return
            self.install_form_success = "Instalación guardada"
            self.load_installations()
            if not self.install_editing:
                self.install_form_open = False
        finally:
            self.install_saving = False

    @event
    def recognize_installation(self, installation_id: str) -> None:
        from laim_web.adapters.laim_api_client import laim_recognize_installation

        result = laim_recognize_installation(
            int(installation_id), self.access_token, self.session_token
        )
        if not result.get("success"):
            self.install_list_error = str(result.get("error") or "No se pudo reconocer")
            return
        self.load_installations()

    @event
    def reject_installation(self, installation_id: str) -> None:
        from laim_web.adapters.laim_api_client import laim_reject_installation

        result = laim_reject_installation(
            int(installation_id), self.access_token, self.session_token
        )
        if not result.get("success"):
            self.install_list_error = str(result.get("error") or "No se pudo rechazar")
            return
        self.load_installations()


def _register_laim_forum_event_handlers() -> None:
    """Registra handlers del foro si Reflex no los enlazó desde el mixin."""
    from reflex.event import EventHandler

    from laim_web.laim_forum_mixin import FORUM_EVENT_HANDLER_NAMES, LaimForumMixin

    for name in FORUM_EVENT_HANDLER_NAMES:
        if isinstance(getattr(LaimWebState, name, None), EventHandler):
            continue
        handler_fn = getattr(LaimForumMixin, name, None)
        if handler_fn is None:
            continue
        LaimWebState._add_event_handler(name, handler_fn)


_register_laim_forum_event_handlers()


def _register_laim_config_event_handlers() -> None:
    """Registra los modales de General si Reflex no los enlazó desde el mixin."""
    from reflex.event import EventHandler

    from laim_web.laim_config_mixin import CONFIG_EVENT_HANDLER_NAMES, LaimConfigMixin

    for name in CONFIG_EVENT_HANDLER_NAMES:
        if isinstance(getattr(LaimWebState, name, None), EventHandler):
            continue
        handler_fn = getattr(LaimConfigMixin, name, None)
        if handler_fn is None:
            continue
        LaimWebState._add_event_handler(name, handler_fn)


_register_laim_config_event_handlers()
