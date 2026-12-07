"""Modales CRT de autenticación (login y registro)."""

from __future__ import annotations

import reflex as rx

from laim_web.components.hcaptcha import hcaptcha_widget
from laim_web.laim_state import MSG_CAPTCHA_UNAVAILABLE, LaimWebState

FONT_SIZE_SMALL = "0.85em"


def _modal_close_button(on_close) -> rx.Component:
    """Botón de cierre en la cabecera del modal."""
    return rx.button(
        "✕",
        on_click=on_close,
        class_name="crt-btn crt-btn-icon crt-modal-close",
        aria_label="Cerrar",
    )


def login_modal() -> rx.Component:
    """Ventana modal de inicio de sesión.

    Permanece montada (display) para que un on_change de teclado no
    desmonte el overlay y un clic residual lo cierre — en silicon el
    roundtrip Reflex+Redis es más lento y ese cierre fantasma se veía
    al escribir usuario o contraseña.
    """
    return rx.box(
        rx.box(
            rx.vstack(
                    rx.hstack(
                        rx.text(
                            "LAIM — Inicio de sesión",
                            class_name="crt-title",
                            margin_bottom="0",
                        ),
                        rx.spacer(),
                        _modal_close_button(LaimWebState.close_login_modal),
                        width="100%",
                        align_items="center",
                        class_name="crt-modal-header",
                    ),
                    rx.text(
                        "Acceda al portal con sus credenciales de usuario.",
                        class_name="crt-muted",
                    ),
                    rx.form(
                        rx.vstack(
                            rx.input(
                                placeholder="Usuario",
                                name="username",
                                custom_attrs={"autoComplete": "username"},
                                value=LaimWebState.login_username,
                                on_change=LaimWebState.set_login_username,
                                class_name="crt-input",
                                width="100%",
                            ),
                            rx.input(
                                placeholder="Contraseña",
                                type="password",
                                name="password",
                                custom_attrs={"autoComplete": "current-password"},
                                value=LaimWebState.login_password,
                                on_change=LaimWebState.set_login_password,
                                class_name="crt-input",
                                width="100%",
                            ),
                            rx.cond(
                                LaimWebState.error_message != "",
                                rx.text(
                                    LaimWebState.error_message,
                                    class_name="crt-error",
                                    font_size=FONT_SIZE_SMALL,
                                ),
                            ),
                            rx.cond(
                                LaimWebState.register_message != "",
                                rx.text(
                                    LaimWebState.register_message,
                                    class_name="crt-success",
                                    font_size=FONT_SIZE_SMALL,
                                ),
                            ),
                            rx.button(
                                rx.cond(LaimWebState.loading, "Conectando…", "Iniciar sesión"),
                                type="submit",
                                class_name="crt-btn",
                                width="100%",
                                disabled=LaimWebState.loading,
                            ),
                            spacing="3",
                            width="100%",
                        ),
                        # El envío lee los campos reales (autorrelleno sin
                        # on_change incluido); Enter también envía.
                        on_submit=LaimWebState.handle_login_submit,
                        reset_on_submit=False,
                        width="100%",
                    ),
                    rx.hstack(
                        rx.text("¿Sin cuenta?", class_name="crt-muted", font_size=FONT_SIZE_SMALL),
                        rx.button(
                            "Crear cuenta",
                            on_click=LaimWebState.switch_to_register_modal,
                            class_name="crt-btn crt-btn-link",
                        ),
                        rx.button(
                            "Olvidé contraseña",
                            on_click=LaimWebState.switch_to_forgot_modal,
                            class_name="crt-btn crt-btn-link",
                        ),
                        spacing="2",
                        align_items="center",
                        width="100%",
                        flex_wrap="wrap",
                    ),
                    spacing="3",
                    width="100%",
                ),
                class_name="crt-panel crt-modal-panel crt-modal-panel--auth",
                padding="1.25rem",
                on_click=rx.stop_propagation,
                on_mouse_down=rx.stop_propagation,
            ),
            class_name="crt-modal-overlay",
            on_mouse_down=LaimWebState.close_login_modal,
            display=rx.cond(LaimWebState.login_modal_open, "flex", "none"),
            z_index="10001",
        )


def register_modal() -> rx.Component:
    """Ventana modal de registro público."""
    return rx.box(
        rx.box(
            rx.vstack(
                    rx.hstack(
                        rx.text(
                            "LAIM — Crear cuenta",
                            class_name="crt-title",
                            margin_bottom="0",
                        ),
                        rx.spacer(),
                        _modal_close_button(LaimWebState.close_register_modal),
                        width="100%",
                        align_items="center",
                        class_name="crt-modal-header",
                    ),
                    rx.text(
                        "Registro de usuario para acceder al portal de gestión.",
                        class_name="crt-muted",
                    ),
                    rx.input(
                        placeholder="Usuario",
                        value=LaimWebState.reg_username,
                        on_change=LaimWebState.set_reg_username,
                        class_name="crt-input",
                        width="100%",
                    ),
                    rx.input(
                        placeholder="Nombre completo",
                        value=LaimWebState.reg_full_name,
                        on_change=LaimWebState.set_reg_full_name,
                        class_name="crt-input",
                        width="100%",
                    ),
                    rx.input(
                        placeholder="Email",
                        value=LaimWebState.reg_email,
                        on_change=LaimWebState.set_reg_email,
                        class_name="crt-input",
                        width="100%",
                    ),
                    rx.input(
                        placeholder="Móvil (opcional)",
                        value=LaimWebState.reg_mobile,
                        on_change=LaimWebState.set_reg_mobile,
                        class_name="crt-input",
                        width="100%",
                    ),
                    rx.input(
                        placeholder="Contraseña",
                        type="password",
                        value=LaimWebState.reg_password,
                        on_change=LaimWebState.set_reg_password,
                        class_name="crt-input",
                        width="100%",
                    ),
                    rx.input(
                        placeholder="Confirmar contraseña",
                        type="password",
                        value=LaimWebState.reg_password_confirm,
                        on_change=LaimWebState.set_reg_password_confirm,
                        class_name="crt-input",
                        width="100%",
                    ),
                    rx.cond(
                        LaimWebState.register_modal_open,
                        hcaptcha_widget(),
                        rx.box(width="100%", min_height="78px"),
                    ),
                    rx.cond(
                        LaimWebState.reg_cap_service == "down",
                        rx.hstack(
                            rx.text(
                                MSG_CAPTCHA_UNAVAILABLE,
                                class_name="crt-error",
                                font_size=FONT_SIZE_SMALL,
                            ),
                            rx.button(
                                "Reintentar",
                                on_click=LaimWebState.retry_cap_service,
                                class_name="crt-btn crt-btn-link",
                            ),
                            id="laim-cap-unavailable",
                            spacing="2",
                            align_items="center",
                            width="100%",
                            flex_wrap="wrap",
                        ),
                    ),
                    rx.cond(
                        LaimWebState.error_message != "",
                        rx.text(
                            LaimWebState.error_message,
                            class_name="crt-error",
                            font_size=FONT_SIZE_SMALL,
                        ),
                    ),
                    rx.button(
                        rx.cond(LaimWebState.loading, "Registrando…", "Registrarse"),
                        on_click=LaimWebState.handle_register,
                        class_name="crt-btn",
                        width="100%",
                        disabled=LaimWebState.loading
                        | (LaimWebState.reg_cap_service == "down"),
                    ),
                    rx.hstack(
                        rx.text("¿Ya tiene cuenta?", class_name="crt-muted", font_size=FONT_SIZE_SMALL),
                        rx.button(
                            "Iniciar sesión",
                            on_click=LaimWebState.switch_to_login_modal,
                            class_name="crt-btn crt-btn-link",
                        ),
                        spacing="2",
                        align_items="center",
                        width="100%",
                        flex_wrap="wrap",
                    ),
                    spacing="3",
                    width="100%",
                ),
                class_name="crt-panel crt-modal-panel crt-modal-panel--auth",
                padding="1.25rem",
                on_click=rx.stop_propagation,
                on_mouse_down=rx.stop_propagation,
            ),
            class_name="crt-modal-overlay",
            on_mouse_down=LaimWebState.close_register_modal,
            display=rx.cond(LaimWebState.register_modal_open, "flex", "none"),
            z_index="10001",
        )


def forgot_modal() -> rx.Component:
    """Modal de recuperación: solo email."""
    return rx.box(
        rx.box(
            rx.vstack(
                    rx.hstack(
                        rx.text(
                            "LAIM — Olvidé contraseña",
                            class_name="crt-title",
                            margin_bottom="0",
                        ),
                        rx.spacer(),
                        _modal_close_button(LaimWebState.close_forgot_modal),
                        width="100%",
                        align_items="center",
                        class_name="crt-modal-header",
                    ),
                    rx.text(
                        "Indica el correo de tu cuenta. Si está registrado, "
                        "recibirás instrucciones.",
                        class_name="crt-muted",
                    ),
                    rx.input(
                        placeholder="Email",
                        value=LaimWebState.forgot_email,
                        on_change=LaimWebState.set_forgot_email,
                        class_name="crt-input",
                        width="100%",
                    ),
                    rx.cond(
                        LaimWebState.forgot_message != "",
                        rx.text(
                            LaimWebState.forgot_message,
                            class_name="crt-success",
                            font_size=FONT_SIZE_SMALL,
                        ),
                    ),
                    rx.cond(
                        LaimWebState.error_message != "",
                        rx.text(
                            LaimWebState.error_message,
                            class_name="crt-error",
                            font_size=FONT_SIZE_SMALL,
                        ),
                    ),
                    rx.button(
                        rx.cond(
                            LaimWebState.forgot_submitting,
                            "Enviando…",
                            "Enviar",
                        ),
                        on_click=LaimWebState.handle_forgot_password,
                        class_name="crt-btn",
                        width="100%",
                        disabled=LaimWebState.forgot_submitting,
                    ),
                    spacing="3",
                    width="100%",
                ),
                class_name="crt-panel crt-modal-panel crt-modal-panel--auth",
                padding="1.25rem",
                on_click=rx.stop_propagation,
                on_mouse_down=rx.stop_propagation,
            ),
            class_name="crt-modal-overlay",
            on_mouse_down=LaimWebState.close_forgot_modal,
            display=rx.cond(LaimWebState.forgot_modal_open, "flex", "none"),
            z_index="10001",
        )


def auth_modals() -> rx.Component:
    """Contenedor de modales de autenticación (y de la baja de la cuenta)."""
    from laim_web.components.account_closure import account_closure_modals

    return rx.fragment(
        login_modal(),
        register_modal(),
        forgot_modal(),
        account_closure_modals(),
    )
