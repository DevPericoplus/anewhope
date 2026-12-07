"""Aviso de cookies de LAIM Web (consentimiento para la cookie de sesión).

Decisión del usuario (2026-12-07): «en el acceso a la página poner el
formulario clásico para solicitar al usuario el almacenamiento de las
cookies y disponer de su permiso».

* El aviso sale en la primera visita a cualquier página de laimweb. Lo
  pinta un script del ``<head>`` (como la pantalla de arranque), así que
  aparece en todas las rutas sin depender de cada página.
* Ids fijos: las pruebas de laim_qa dependen de ellos **exactamente**:
  ``#cookie-consent-banner``, ``#cookie-consent-accept`` («Aceptar»),
  ``#cookie-consent-reject`` («Rechazar»). El enlace «Cookies» del pie
  (``#cookie-consent-open``) vuelve a abrirlo.
* La elección se guarda 12 meses en ``laim_cookie_consent=accepted|rejected``
  (no contiene datos personales). Rechazar = sin cookie de reanudación;
  la web funciona igual que antes (y se pide al servidor que caduque una
  cookie de reanudación previa).
"""

from __future__ import annotations

import json

import reflex as rx

from laim_web.session_resume import CONSENT_COOKIE_NAME, ROUTE_CLEAR_COOKIE

BANNER_ID = "cookie-consent-banner"
ACCEPT_ID = "cookie-consent-accept"
REJECT_ID = "cookie-consent-reject"
OPEN_ID = "cookie-consent-open"
CONSENT_MAX_AGE_SECONDS = 365 * 24 * 60 * 60  # 12 meses

TEXT_TITLE = "Cookies en LAIM"
TEXT_BODY = (
    "Usamos una única cookie técnica para que no pierdas la sesión si la "
    "conexión con el servidor se corta un momento. Solo guarda un "
    "identificador aleatorio, nunca tu contraseña ni tus credenciales, y no "
    "se usa para publicidad ni analítica. ¿Nos das permiso para guardarla?"
)
TEXT_MORE = (
    "La cookie «__Host-laim_resume» solo la puede leer el servidor de LAIM "
    "(HttpOnly), viaja únicamente por HTTPS (Secure) y nunca en peticiones "
    "de otros sitios (SameSite=Strict). Está ligada a este navegador, cambia "
    "cada vez que se usa y se borra al cerrar sesión o cuando caduca tu "
    "sesión. Tu elección se recuerda 12 meses en la cookie "
    "«laim_cookie_consent». Si rechazas, la web funciona igual, pero un corte "
    "de conexión puede pedirte que vuelvas a iniciar sesión. Puedes cambiar "
    "tu elección cuando quieras desde «Cookies», al pie de la página."
)
TEXT_ACCEPT = "Aceptar"
TEXT_REJECT = "Rechazar"
TEXT_READ_MORE = "Más información"


def _js(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


COOKIE_CONSENT_SCRIPT = (
    r"""
(function () {
  if (window.laimCookieConsent) { return; }
  var NAME = """
    + _js(CONSENT_COOKIE_NAME)
    + r""";
  var MAX_AGE = """
    + str(CONSENT_MAX_AGE_SECONDS)
    + r""";
  var CLEAR_URL = """
    + _js(ROUTE_CLEAR_COOKIE)
    + r""";
  function read() {
    var m = document.cookie.match(new RegExp('(?:^|;\\s*)' + NAME + '=([^;]+)'));
    var v = m ? decodeURIComponent(m[1]) : '';
    return (v === 'accepted' || v === 'rejected') ? v : '';
  }
  function write(value) {
    document.cookie = NAME + '=' + value + '; Max-Age=' + MAX_AGE + '; Path=/; SameSite=Lax'
      + (location.protocol === 'https:' ? '; Secure' : '');
  }
  function style() {
    if (document.getElementById('cookie-consent-style')) { return; }
    var s = document.createElement('style');
    s.id = 'cookie-consent-style';
    s.textContent = ''
      + '#""" + BANNER_ID + r"""{position:fixed;left:0;right:0;bottom:0;z-index:99999;display:none;'
      + 'flex-direction:column;gap:10px;padding:16px 20px;background:#031207;color:#d8ffd8;'
      + 'border-top:1px solid #3dff7a;font:15px/1.5 Inconsolata,ui-monospace,monospace;'
      + 'box-shadow:0 -4px 18px rgba(0,0,0,.6);}'
      + '#""" + BANNER_ID + r""" h2{margin:0;font-size:16px;color:#9dff9d;}'
      + '#""" + BANNER_ID + r""" p{margin:0;max-width:72rem;}'
      + '#""" + BANNER_ID + r""" details{max-width:72rem;color:#7dcc7d;}'
      + '#""" + BANNER_ID + r""" summary{cursor:pointer;color:#9dff9d;}'
      + '#""" + BANNER_ID + r""" .cc-actions{display:flex;gap:10px;flex-wrap:wrap;}'
      + '#""" + BANNER_ID + r""" button{font:inherit;padding:6px 18px;cursor:pointer;'
      + 'border:1px solid #3dff7a;border-radius:4px;background:transparent;color:#d8ffd8;}'
      + '#""" + ACCEPT_ID + r"""{background:#3dff7a!important;color:#031207!important;}';
    (document.head || document.documentElement).appendChild(s);
  }
  function build() {
    var el = document.getElementById('""" + BANNER_ID + r"""');
    if (el) { return el; }
    style();
    el = document.createElement('div');
    el.id = '""" + BANNER_ID + r"""';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-live', 'polite');
    el.setAttribute('aria-label', """ + _js(TEXT_TITLE) + r""");
    var h = document.createElement('h2');
    h.textContent = """ + _js(TEXT_TITLE) + r""";
    var p = document.createElement('p');
    p.textContent = """ + _js(TEXT_BODY) + r""";
    var d = document.createElement('details');
    var sm = document.createElement('summary');
    sm.textContent = """ + _js(TEXT_READ_MORE) + r""";
    var more = document.createElement('p');
    more.textContent = """ + _js(TEXT_MORE) + r""";
    d.appendChild(sm); d.appendChild(more);
    var actions = document.createElement('div');
    actions.className = 'cc-actions';
    var reject = document.createElement('button');
    reject.type = 'button'; reject.id = '""" + REJECT_ID + r"""';
    reject.textContent = """ + _js(TEXT_REJECT) + r""";
    var accept = document.createElement('button');
    accept.type = 'button'; accept.id = '""" + ACCEPT_ID + r"""';
    accept.textContent = """ + _js(TEXT_ACCEPT) + r""";
    actions.appendChild(reject); actions.appendChild(accept);
    el.appendChild(h); el.appendChild(p); el.appendChild(d); el.appendChild(actions);
    // Como #laim-boot: fuera del árbol que React hidrata.
    document.documentElement.appendChild(el);
    return el;
  }
  function show() { build().style.display = 'flex'; }
  function hide() {
    var el = document.getElementById('""" + BANNER_ID + r"""');
    if (el) { el.style.display = 'none'; }
  }
  function choose(value) {
    write(value);
    hide();
    if (value === 'rejected') {
      fetch(CLEAR_URL, {method: 'POST', credentials: 'same-origin', cache: 'no-store'})
        .catch(function () {});
    }
  }
  document.addEventListener('click', function (ev) {
    var t = ev.target;
    if (!t || !t.closest) { return; }
    if (t.closest('#""" + ACCEPT_ID + r"""')) { choose('accepted'); }
    else if (t.closest('#""" + REJECT_ID + r"""')) { choose('rejected'); }
    else if (t.closest('#""" + OPEN_ID + r"""')) { ev.preventDefault(); show(); }
  }, true);
  window.laimCookieConsent = {open: show, value: read};
  function init() { if (!read()) { show(); } }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
"""
)


def cookie_consent_head_component() -> rx.Component:
    """Script del aviso en el ``<head>`` real (todas las páginas)."""
    return rx.el.script(COOKIE_CONSENT_SCRIPT)


def cookie_settings_link(color: str, font_size: str) -> rx.Component:
    """Enlace «Cookies» del pie: vuelve a abrir el aviso."""
    return rx.el.button(
        "Cookies",
        id=OPEN_ID,
        type="button",
        style={
            "background": "none",
            "border": "none",
            "padding": "0 0.75em",
            "cursor": "pointer",
            "textDecoration": "underline",
            "color": color,
            "fontSize": font_size,
            "fontFamily": "inherit",
        },
    )
