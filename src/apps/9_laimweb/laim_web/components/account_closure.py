"""«Darme de baja»: botón del panel de sesión, modal con contraseña y aviso final.

Baja lógica (``active = 0`` en backend_core): no se borra ningún dato. Los
textos salen de ``laim_web.account_closure.account_text``.
"""

from __future__ import annotations

import reflex as rx

from laim_web.account_closure import account_text
from laim_web.laim_state import LaimWebState


def close_my_account_button() -> rx.Component:
    """Botón del panel «Sesión activa». Solo con sesión iniciada."""
    return rx.cond(
        LaimWebState.is_logged_in,
        rx.button(
            account_text("self_button"),
            on_click=LaimWebState.open_self_close,
            class_name="crt-btn crt-btn-danger",
            id="self-close-account-btn",
            width="100%",
            margin_top="0.5em",
        ),
        rx.fragment(),
    )


def _self_close_modal() -> rx.Component:
    return rx.box(
        rx.box(
            rx.form(
                rx.vstack(
                    rx.heading(account_text("self_title"), size="4"),
                    rx.text(account_text("self_hint"), font_size="0.9rem"),
                    rx.el.label(account_text("self_password"), html_for="self-close-password"),
                    rx.input(
                        id="self-close-password",
                        name="password",
                        type="password",
                        placeholder=account_text("self_password"),
                        value=LaimWebState.self_close_password,
                        on_change=LaimWebState.set_self_close_password,
                        class_name="crt-input",
                        width="100%",
                    ),
                    rx.cond(
                        LaimWebState.self_close_error != "",
                        rx.text(
                            LaimWebState.self_close_error,
                            class_name="crt-error",
                            id="self-close-error",
                        ),
                        rx.fragment(),
                    ),
                    rx.hstack(
                        rx.button(
                            account_text("self_confirm"),
                            type="submit",
                            class_name="crt-btn crt-btn-danger",
                            id="self-close-confirm",
                            disabled=LaimWebState.self_close_loading,
                        ),
                        rx.button(
                            account_text("cancel"),
                            type="button",
                            on_click=LaimWebState.cancel_self_close,
                            class_name="crt-btn",
                            id="self-close-cancel",
                        ),
                        spacing="2",
                    ),
                    spacing="3",
                    width="100%",
                ),
                on_submit=LaimWebState.submit_self_close,
                reset_on_submit=False,
                width="100%",
            ),
            class_name="crt-panel crt-modal-panel crt-modal-panel--auth",
            padding="1.25rem",
            on_click=rx.stop_propagation,
            on_mouse_down=rx.stop_propagation,
        ),
        class_name="crt-modal-overlay",
        id="self-close-modal",
        on_mouse_down=LaimWebState.cancel_self_close,
        display=rx.cond(LaimWebState.self_close_open, "flex", "none"),
        z_index="10001",
    )


def _account_closed_notice() -> rx.Component:
    return rx.cond(
        LaimWebState.account_closed_notice != "",
        rx.box(
            rx.box(
                rx.vstack(
                    rx.text(LaimWebState.account_closed_notice, class_name="crt-success"),
                    rx.button(
                        account_text("close"),
                        on_click=LaimWebState.dismiss_account_closed_notice,
                        class_name="crt-btn",
                        id="account-closed-notice-close",
                    ),
                    spacing="3",
                ),
                class_name="crt-panel crt-modal-panel crt-modal-panel--auth",
                padding="1.25rem",
            ),
            class_name="crt-modal-overlay",
            id="account-closed-notice",
            z_index="10001",
        ),
        rx.fragment(),
    )


def account_closure_modals() -> rx.Component:
    """Modal «Darme de baja» y aviso «Tu cuenta se ha dado de baja.»."""
    return rx.fragment(_self_close_modal(), _account_closed_notice())
