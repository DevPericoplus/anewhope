"""Cliente HTTP para LAIM Web → Middleware.

Todas las peticiones se envían al middleware (puerto 8007) siguiendo
el flujo arquitectónico obligatorio:

  LAIM Web (8009) → Middleware (8007) → Broker (8008) → Backend Core (8003)
                                                       → fmanagement (1666)

El único atajo permitido es fmanagement para operaciones de ficheros,
gestionado internamente por el backend core.
"""

from __future__ import annotations

import base64
import random
import time
from pathlib import Path
from typing import Any

import httpx

from laim_web.dynamic_import import load_module_from_path

RENEWAL_THRESHOLD_SECONDS = 300
MSG_INVALID_CREDENTIALS = "Credenciales no válidas"
MSG_LOGIN_UNAVAILABLE = "No se pudo iniciar sesión. Inténtelo más tarde."
MSG_LOGIN_FIELDS_REQUIRED = "Introduzca su usuario y su contraseña."
MSG_LOGIN_USERNAME_REQUIRED = "Introduzca su usuario."
MSG_LOGIN_PASSWORD_REQUIRED = "Introduzca su contraseña."
MSG_SESSION_EXPIRED = "La sesión ha expirado, por favor inicie sesión nuevamente"
MSG_USER_DISABLED ="El usuario no está habilitado. Contacta con soporte."
# Baja lógica: backend_core solo lo dice con la contraseña correcta.
MSG_ACCOUNT_CLOSED = (
    "Esta cuenta está dada de baja. Si quieres recuperarla, contacta con soporte."
)
# Menú público «Contacto» y su botón «Contactar» (components/contact_form.py).
MSG_ACCOUNT_LOCKED = (
    "Su cuenta está bloqueada por seguridad tras demasiados intentos fallidos "
    "de inicio de sesión. Puede pedir el desbloqueo desde el menú «Contacto», "
    "con el botón «Contactar»."
)

# Cargar env_settings para obtener URL del middleware
_env_settings_path = (
    Path(__file__).resolve().parent.parent.parent.parent.parent
    / "2_shared_application"
    / "config"
    / "env_settings.py"
)
_env_settings = load_module_from_path(_env_settings_path, "env_settings_laim_api")


def _get_middleware_base_url() -> str:
    """Obtiene la URL base del middleware.

    Prioridad: MIDDLEWARE_BASE_URL (compose) → middleware_base_url (env.yaml).
    """
    return (
        _env_settings.get_env_value("MIDDLEWARE_BASE_URL", "")
        or _env_settings.get_env_value("middleware_base_url", "http://localhost:8007")
    ).rstrip("/")


def get_laim_site_asset_url(asset_key: str) -> str:
    """Construye URL pública de un asset del sitio.

    En producción usa ``laimweb_api_url`` (HTTPS, mismo dominio) con proxy nginx
    hacia middleware. En desarrollo local usa middleware directo o fallback estático.
    """
    normalized = asset_key.strip().lower()
    fallback = "/presentacion_hero.png" if normalized == "presentacion-hero" else ""

    public_base = _env_settings.get_env_value("laimweb_api_url", "").strip().rstrip("/")
    if public_base.startswith("https://"):
        return f"{public_base}/laim/site/assets/{normalized}"

    base_url = _get_middleware_base_url().strip().rstrip("/")
    if base_url:
        return f"{base_url}/laim/site/assets/{normalized}"
    return fallback


def get_laim_product_list(
    edition: str,
    artifact_type: str,
    platform: str,
    access_token: str,
    session_token: str,
    plugin_name: str = "",
) -> dict[str, Any]:
    """Lista versiones publicadas de un artefacto laim_product (Instaladores)."""
    params = f"?edition={edition}&artifact_type={artifact_type}&platform={platform}"
    if plugin_name:
        params += f"&plugin_name={plugin_name}"
    return _request_middleware(
        "GET", f"/laim/product/list{params}", access_token=access_token, session_token=session_token
    )


def _get_laim_product_public_base_url() -> str:
    """URL pública para enlaces que el propio navegador (o una terminal del
    usuario, para el script de instalación) debe poder alcanzar — nunca el
    hostname interno de docker-compose. Mismo criterio que
    get_laim_site_asset_url: prioriza laimweb_api_url (HTTPS público) sobre
    el middleware_base_url interno."""
    public_base = _env_settings.get_env_value("laimweb_api_url", "").strip().rstrip("/")
    if public_base.startswith("https://") or public_base.startswith("http://"):
        return public_base
    return _get_middleware_base_url()


def get_laim_product_download_url(
    edition: str,
    artifact_type: str,
    platform: str,
    version: str,
    filename: str,
    plugin_name: str = "",
) -> str:
    """URL de descarga de un artefacto laim_product — sirve desde la caché
    en disco de la propia laimweb (`/api/product-cache/download`,
    laim_web.py), no directo a middleware. Ver anewhope/AGENTS.md § 37.3:
    laimweb cachea y verifica por checksum antes de servir; el navegador ya
    no salta laimweb como hacía antes de esa sección.
    """
    base_url = _get_laim_product_public_base_url()
    params = (
        f"edition={edition}&artifact_type={artifact_type}&platform={platform}"
        f"&version={version}&filename={filename}"
    )
    if plugin_name:
        params += f"&plugin_name={plugin_name}"
    return f"{base_url}/api/product-cache/download?{params}"


def get_laim_product_notes_download_url(edition: str, version: str) -> str:
    """URL de descarga de las "Notas del parche" — misma filosofía que
    get_laim_product_download_url: sirve desde la caché en disco de laimweb
    (`/api/product-cache/notes/download`), nunca directo a middleware."""
    base_url = _get_laim_product_public_base_url()
    return f"{base_url}/api/product-cache/notes/download?edition={edition}&version={version}"


class ProductFetchError(Exception):
    """Error al pedir un artefacto laim_product binario a middleware."""


def fetch_laim_product_binary(
    edition: str,
    artifact_type: str,
    platform: str,
    version: str,
    filename: str,
    plugin_name: str = "",
) -> tuple[bytes, str | None]:
    """Pide un artefacto laim_product a middleware server-a-servidor (no
    para el navegador — usado por la caché en disco de laimweb,
    product_cache.py, cuando no tiene una copia cacheada válida). Hostname
    interno de docker-compose correcto aquí: es laimweb quien habla con
    middleware, no el navegador quien necesita alcanzarlo directamente.

    Devuelve (contenido, sha256) — sha256 viene del header X-Content-SHA256
    de middleware si estaba presente (ver apicore.py § LAIM PRODUCT).
    """
    base_url = _get_middleware_base_url()
    params = (
        f"edition={edition}&artifact_type={artifact_type}&platform={platform}"
        f"&version={version}&filename={filename}"
    )
    if plugin_name:
        params += f"&plugin_name={plugin_name}"
    url = f"{base_url}/laim/product/download?{params}"
    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.get(url, headers={"X-Client-App": "laimweb"})
            response.raise_for_status()
            return response.content, response.headers.get("X-Content-SHA256")
    except httpx.HTTPStatusError as exc:
        raise ProductFetchError(f"HTTP {exc.response.status_code}: {exc.response.text}") from exc
    except httpx.HTTPError as exc:
        raise ProductFetchError(str(exc)) from exc


def fetch_laim_product_notes(edition: str, version: str) -> tuple[bytes, str | None]:
    """Pide las "Notas del parche" a middleware server-a-servidor — usado
    por la caché en disco de laimweb (product_cache.py) cuando no tiene una
    copia cacheada válida. Devuelve (contenido, sha256)."""
    base_url = _get_middleware_base_url()
    url = f"{base_url}/laim/product/notes/download?edition={edition}&version={version}"
    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.get(url, headers={"X-Client-App": "laimweb"})
            response.raise_for_status()
            return response.content, response.headers.get("X-Content-SHA256")
    except httpx.HTTPStatusError as exc:
        raise ProductFetchError(f"HTTP {exc.response.status_code}: {exc.response.text}") from exc
    except httpx.HTTPError as exc:
        raise ProductFetchError(str(exc)) from exc


def get_laim_product_script_url(edition: str, platform: str) -> str:
    """URL del script de instalación (`curl -fsSL <url> | bash`), servida
    públicamente (sin sesión) por /laim/product/install-script para
    community_edition en mac/linux — ver esa ruta en apife.py."""
    base_url = _get_laim_product_public_base_url()
    return f"{base_url}/laim/product/install-script?edition={edition}&platform={platform}"


def get_laim_product_script_command(edition: str, platform: str) -> str:
    """Comando que se copia en el terminal. La URL va entre comillas: sin
    ellas el `&` manda curl a segundo plano y la petición sale sin
    `platform` (422; QA 3.2.8, 2026-11-10)."""
    return f'curl -fsSL "{get_laim_product_script_url(edition, platform)}" | bash'


FAILURE_AUTH_REJECTED = "auth_rejected"
FAILURE_TRANSIENT = "transient"
FAILURE_OTHER = "other"

# 3 reintentos tras el primer intento: ~0.5 s, 1 s y 2 s (+ hasta un 25 %
# de jitter). Solo para GET (idempotentes) y para /laim/refresh-token.
RETRY_BASE_DELAYS: tuple[float, ...] = (0.5, 1.0, 2.0)
RETRY_ENDPOINTS: frozenset[str] = frozenset({"/laim/refresh-token"})
_TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})
# El middleware envuelve en 502 el rechazo real del backend core
# («Error del backend core: 401 - …», interfacetocore.py → broker 401 →
# middleware 502). Un 502 sin esa marca es una caída de la cadena.
_CORE_REJECTION_MARKERS = ("backend core: 401", "backend core: 403")

# Inyectables en tests.
_http_transport: httpx.BaseTransport | None = None
_retry_sleep = time.sleep
_retry_jitter = random.uniform


def classify_failure(status_code: int | None, detail: object = "") -> str:
    """Clasifica un fallo del middleware.

    ``auth_rejected``: 401/403 o el 401/403 del backend core envuelto en 502.
    ``transient``: error de red/timeout (sin status), 429 y 5xx.
    ``other``: el resto de 4xx (validación, datos).
    """
    text = str(detail or "").lower()
    if status_code in (401, 403):
        return FAILURE_AUTH_REJECTED
    if status_code is None:
        return FAILURE_TRANSIENT
    if any(marker in text for marker in _CORE_REJECTION_MARKERS):
        return FAILURE_AUTH_REJECTED
    if status_code in _TRANSIENT_STATUS or status_code >= 500:
        return FAILURE_TRANSIENT
    return FAILURE_OTHER


def _backoff_delay(attempt: int) -> float:
    base = RETRY_BASE_DELAYS[min(attempt, len(RETRY_BASE_DELAYS) - 1)]
    return base + _retry_jitter(0.0, base * 0.25)


def _http_client(timeout: float) -> httpx.Client:
    if _http_transport is not None:
        return httpx.Client(timeout=timeout, transport=_http_transport)
    return httpx.Client(timeout=timeout)


def _request_middleware_once(
    method: str,
    url: str,
    payload: dict[str, Any] | None,
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    try:
        with _http_client(timeout) as client:
            response = client.request(
                method=method,
                url=url,
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
            return response.json()
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text
        try:
            body = exc.response.json()
            if isinstance(body, dict):
                detail = body.get("detail", body.get("error", detail))
        except ValueError:
            pass
        try:
            status_code = int(exc.response.status_code)
        except (TypeError, ValueError):
            status_code = 0
        return {
            "success": False,
            "error": str(detail),
            "status_code": status_code,
            "failure_kind": classify_failure(status_code, detail),
        }
    except httpx.RequestError as exc:
        return {
            "success": False,
            "error": f"Error de conexión: {exc}",
            "status_code": None,
            "failure_kind": FAILURE_TRANSIENT,
        }


def _request_middleware(
    method: str,
    endpoint: str,
    payload: dict[str, Any] | None = None,
    access_token: str = "",
    session_token: str = "",
    timeout: float = 30.0,
    retries: int | None = None,
) -> dict[str, Any]:
    """Ejecuta una petición HTTP al middleware.

    Propaga headers de autenticación y trazabilidad. Los GET y la
    renovación de tokens se reintentan ante fallos transitorios (red,
    timeout, 429, 5xx); un rechazo de autenticación nunca se reintenta.
    Un fallo devuelve además ``status_code`` y ``failure_kind``.
    """
    base_url = _get_middleware_base_url()
    url = f"{base_url}{endpoint}"

    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "X-Client-App": "laimweb",
    }
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    if session_token:
        headers["X-Session-Token"] = session_token

    if retries is None:
        path = endpoint.split("?", 1)[0]
        idempotent = method.upper() == "GET" or path in RETRY_ENDPOINTS
        retries = len(RETRY_BASE_DELAYS) if idempotent else 0

    attempt = 0
    while True:
        result = _request_middleware_once(method, url, payload, headers, timeout)
        if (
            not isinstance(result, dict)
            or result.get("success", True) is not False
            or result.get("failure_kind") != FAILURE_TRANSIENT
            or attempt >= retries
        ):
            return result
        _retry_sleep(_backoff_delay(attempt))
        attempt += 1


def _forum_headers(access_token: str, session_token: str) -> dict[str, str]:
    """Headers comunes para peticiones al foro LAIM."""
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "X-Client-App": "laimweb",
    }
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    if session_token:
        headers["X-Session-Token"] = session_token
    return headers


def _get_forum_base_url() -> str:
    """URL base del daemon del foro (independiente del middleware)."""
    explicit = _env_settings.get_env_value("laim_forum_api_base_url", "").strip()
    if explicit:
        return explicit.rstrip("/")
    host = _env_settings.get_env_value("laim_forum_api_host", "127.0.0.1")
    port = _env_settings.get_env_value("laim_forum_api_port", "8766")
    return f"http://{host}:{port}"


def _request_forum(
    method: str,
    endpoint: str,
    *,
    access_token: str = "",
    session_token: str = "",
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Petición HTTP REST al daemon del foro LAIM."""
    base_url = _get_forum_base_url()
    url = f"{base_url}{endpoint}"
    headers = _forum_headers(access_token, session_token)

    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(
                method=method,
                url=url,
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
            if not response.content:
                return {"success": True}
            data = response.json()
            if isinstance(data, dict):
                return data
            return {"success": True, "data": data}
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text
        try:
            body = exc.response.json()
            if isinstance(body, dict):
                detail = body.get("detail", body.get("error", detail))
        except ValueError:
            pass
        return {"success": False, "error": str(detail)}
    except httpx.RequestError as exc:
        return {"success": False, "error": f"Error de conexión: {exc}"}


def laim_forum_get_image_data_url(
    image_id: int,
    access_token: str,
    session_token: str,
) -> str:
    """Obtiene imagen del foro como data URL (para mostrar en UI autenticada)."""
    base_url = _get_forum_base_url()
    url = f"{base_url}/laim/forum/images/{image_id}"
    headers = _forum_headers(access_token, session_token)
    headers.pop("Content-Type", None)

    try:
        with httpx.Client(timeout=30.0) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            mime = response.headers.get("content-type", "image/png")
            encoded = base64.b64encode(response.content).decode("ascii")
            return f"data:{mime};base64,{encoded}"
    except (httpx.HTTPError, ValueError):
        return ""


def laim_forum_health() -> dict[str, Any]:
    """Estado público del subsistema foro."""
    return _request_forum("GET", "/laim/forum/health")


def laim_forum_list_categories(
    access_token: str,
    session_token: str,
    include_inactive: bool = False,
) -> dict[str, Any]:
    """Lista categorías del foro. include_inactive es el listado de administración."""
    endpoint = "/laim/forum/categories"
    if include_inactive:
        endpoint = f"{endpoint}?include_inactive=true"
    return _request_forum(
        "GET",
        endpoint,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_list_subcategories(
    access_token: str,
    session_token: str,
    category_id: str | None = None,
    include_inactive: bool = False,
) -> dict[str, Any]:
    """Lista subcategorías, opcionalmente filtradas por categoría."""
    params: list[str] = []
    if category_id:
        params.append(f"category_id={category_id}")
    if include_inactive:
        params.append("include_inactive=true")
    endpoint = "/laim/forum/subcategories"
    if params:
        endpoint = f"{endpoint}?{'&'.join(params)}"
    return _request_forum(
        "GET",
        endpoint,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_list_prefixes(
    access_token: str,
    session_token: str,
    include_inactive: bool = False,
) -> dict[str, Any]:
    """Lista prefijos de hilo. include_inactive es el listado de administración."""
    endpoint = "/laim/forum/prefixes"
    if include_inactive:
        endpoint = f"{endpoint}?include_inactive=true"
    return _request_forum(
        "GET",
        endpoint,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_list_threads(
    subcategory_id: str,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Lista hilos de una subcategoría."""
    return _request_forum(
        "GET",
        f"/laim/forum/subcategories/{subcategory_id}/threads",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_get_thread(
    thread_id: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Detalle de un hilo."""
    return _request_forum(
        "GET",
        f"/laim/forum/threads/{thread_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_create_thread(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Crea un hilo."""
    return _request_forum(
        "POST",
        "/laim/forum/threads",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_update_thread(
    thread_id: int,
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Actualiza un hilo."""
    return _request_forum(
        "PATCH",
        f"/laim/forum/threads/{thread_id}",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_delete_thread(
    thread_id: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Elimina un hilo."""
    return _request_forum(
        "DELETE",
        f"/laim/forum/threads/{thread_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_list_posts(
    thread_id: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Lista respuestas de un hilo."""
    return _request_forum(
        "GET",
        f"/laim/forum/threads/{thread_id}/posts",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_create_post(
    thread_id: int,
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Crea respuesta en un hilo."""
    return _request_forum(
        "POST",
        f"/laim/forum/threads/{thread_id}/posts",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_update_post(
    post_id: int,
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Actualiza una respuesta (post)."""
    return _request_forum(
        "PATCH",
        f"/laim/forum/posts/{post_id}",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_rate_thread(
    thread_id: int,
    valoracion: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Valora un hilo (1-5, una valoración por usuario)."""
    return _request_forum(
        "POST",
        f"/laim/forum/threads/{thread_id}/rating",
        payload={"valoracion": valoracion},
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_rate_post(
    post_id: int,
    valoracion: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Valora una respuesta (1-5)."""
    return _request_forum(
        "POST",
        f"/laim/forum/posts/{post_id}/rating",
        payload={"valoracion": valoracion},
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_my_threads(
    access_token: str, session_token: str
) -> dict[str, Any]:
    """Hilos del usuario autenticado."""
    return _request_forum(
        "GET",
        "/laim/forum/me/threads",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_my_posts(
    access_token: str, session_token: str
) -> dict[str, Any]:
    """Respuestas del usuario autenticado."""
    return _request_forum(
        "GET",
        "/laim/forum/me/posts",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_upload_image(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Sube imagen (adjunto o avatar)."""
    return _request_forum(
        "POST",
        "/laim/forum/images/upload",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
        timeout=90.0,
    )


def laim_forum_pending_notifications(
    access_token: str, session_token: str
) -> dict[str, Any]:
    """Notificaciones pendientes del foro."""
    return _request_forum(
        "GET",
        "/laim/forum/notifications/pending",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_ack_notifications(
    notification_ids: list[int],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Confirma entrega de notificaciones."""
    return _request_forum(
        "POST",
        "/laim/forum/notifications/ack",
        payload={"notification_ids": notification_ids},
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_stats(
    access_token: str, session_token: str
) -> dict[str, Any]:
    """Estadísticas agregadas del foro (admin)."""
    return _request_forum(
        "GET",
        "/laim/forum/admin/stats",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_settings(
    access_token: str, session_token: str
) -> dict[str, Any]:
    """Configuración de moderación (admin)."""
    return _request_forum(
        "GET",
        "/laim/forum/admin/settings",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_update_settings(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Actualiza configuración de moderación (admin)."""
    return _request_forum(
        "PATCH",
        "/laim/forum/admin/settings",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_upsert_category(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Crea o actualiza categoría (admin)."""
    return _request_forum(
        "PUT",
        "/laim/forum/categories",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_delete_category(
    category_id: str,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Elimina categoría (admin)."""
    return _request_forum(
        "DELETE",
        f"/laim/forum/categories/{category_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_upsert_subcategory(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Crea o actualiza subcategoría (admin)."""
    return _request_forum(
        "PUT",
        "/laim/forum/subcategories",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_delete_subcategory(
    subcategory_id: str,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Elimina subcategoría (admin)."""
    return _request_forum(
        "DELETE",
        f"/laim/forum/subcategories/{subcategory_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_get_profile(
    access_token: str, session_token: str
) -> dict[str, Any]:
    """Obtiene perfil de foro del usuario."""
    return _request_forum(
        "GET",
        "/laim/forum/profile",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_update_profile(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Actualiza perfil de foro."""
    return _request_forum(
        "PATCH",
        "/laim/forum/profile",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_list_avatar_catalog(
    access_token: str,
    session_token: str,
    include_inactive: bool = False,
) -> dict[str, Any]:
    """Lista avatares del catálogo."""
    path = "/laim/forum/avatars/catalog"
    if include_inactive:
        path += "?include_inactive=true"
    return _request_forum(
        "GET",
        path,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_update_avatar_catalog(
    item_id: int,
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Actualiza una fila del catálogo de avatares."""
    return _request_forum(
        "PATCH",
        f"/laim/forum/avatars/catalog/{int(item_id)}",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_delete_avatar_catalog(
    item_id: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Quita un avatar del catálogo."""
    return _request_forum(
        "DELETE",
        f"/laim/forum/avatars/catalog/{int(item_id)}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_add_avatar_catalog(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Añade avatar al catálogo (admin)."""
    return _request_forum(
        "POST",
        "/laim/forum/avatars/catalog",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_update_thread(
    thread_id: int,
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Actualiza hilo (fijar, cerrar, editar)."""
    return _request_forum(
        "PATCH",
        f"/laim/forum/threads/{thread_id}",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_delete_thread(
    thread_id: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Elimina hilo."""
    return _request_forum(
        "DELETE",
        f"/laim/forum/threads/{thread_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_upsert_prefix(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Crea o actualiza prefijo (admin)."""
    return _request_forum(
        "PUT",
        "/laim/forum/prefixes",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_delete_prefix(
    prefix_id: str,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Elimina prefijo (admin)."""
    return _request_forum(
        "DELETE",
        f"/laim/forum/prefixes/{prefix_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_word_rules(
    access_token: str, session_token: str
) -> dict[str, Any]:
    """Lista reglas de palabras (admin)."""
    return _request_forum(
        "GET",
        "/laim/forum/admin/word-rules",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_create_word_rule(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Crea regla de palabra (admin)."""
    return _request_forum(
        "POST",
        "/laim/forum/admin/word-rules",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_update_word_rule(
    rule_id: int,
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Actualiza regla de palabra (admin)."""
    return _request_forum(
        "PATCH",
        f"/laim/forum/admin/word-rules/{rule_id}",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_delete_word_rule(
    rule_id: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Elimina regla de palabra (admin)."""
    return _request_forum(
        "DELETE",
        f"/laim/forum/admin/word-rules/{rule_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_allowed_urls(
    access_token: str, session_token: str
) -> dict[str, Any]:
    """Lista dominios permitidos (admin)."""
    return _request_forum(
        "GET",
        "/laim/forum/admin/allowed-urls",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_create_allowed_url(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Crea dominio permitido (admin)."""
    return _request_forum(
        "POST",
        "/laim/forum/admin/allowed-urls",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_update_allowed_url(
    url_id: int,
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Actualiza la fila de un dominio, también si cambia el nombre."""
    return _request_forum(
        "PATCH",
        f"/laim/forum/admin/allowed-urls/{url_id}",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_delete_allowed_url(
    url_id: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Elimina dominio permitido (admin)."""
    return _request_forum(
        "DELETE",
        f"/laim/forum/admin/allowed-urls/{url_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_moderators(
    access_token: str,
    session_token: str,
    subcategory_id: str | None = None,
) -> dict[str, Any]:
    """Lista moderadores (admin)."""
    endpoint = "/laim/forum/admin/moderators"
    if subcategory_id:
        endpoint = f"{endpoint}?subcategory_id={subcategory_id}"
    return _request_forum(
        "GET",
        endpoint,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_assign_moderator(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Asigna moderador (admin)."""
    return _request_forum(
        "POST",
        "/laim/forum/admin/moderators",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_deactivate_moderator(
    moderator_id: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Desactiva moderador (admin)."""
    return _request_forum(
        "DELETE",
        f"/laim/forum/admin/moderators/{moderator_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_create_ban(
    payload: dict[str, Any],
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Banea usuario en subcategoría."""
    return _request_forum(
        "POST",
        "/laim/forum/moderation/bans",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_revoke_ban(
    ban_id: int,
    access_token: str,
    session_token: str,
    disculpa: bool = False,
) -> dict[str, Any]:
    """Revoca baneo. Con disculpa, el foro deja el texto al usuario."""
    path = f"/laim/forum/moderation/bans/{ban_id}/revoke"
    if disculpa:
        path += "?disculpa=true"
    return _request_forum(
        "POST",
        path,
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_moderation_logs(
    subcategory_id: str,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Logs de moderación de una subcategoría."""
    return _request_forum(
        "GET",
        f"/laim/forum/moderation/logs/{subcategory_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_list_bans(
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Lista baneos activos (admin)."""
    return _request_forum(
        "GET",
        "/laim/forum/admin/bans",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_logs(
    access_token: str,
    session_token: str,
    *,
    subcategory_id: str | None = None,
    category_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Visor global de logs de moderación (admin)."""
    from urllib.parse import urlencode

    query: dict[str, str] = {"limit": str(limit)}
    if category_id and category_id != "ALL":
        query["category_id"] = category_id
    if subcategory_id and subcategory_id != "ALL":
        query["subcategory_id"] = subcategory_id
    if date_from:
        query["date_from"] = date_from
    if date_to:
        query["date_to"] = date_to
    return _request_forum(
        "GET",
        "/laim/forum/admin/logs?" + urlencode(query),
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_activity(
    access_token: str,
    session_token: str,
    *,
    subcategory_id: str | None = None,
    category_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Visor de actividad: usuario y título del hilo."""
    from urllib.parse import urlencode

    query: dict[str, str] = {"limit": str(limit)}
    if category_id and category_id != "ALL":
        query["category_id"] = category_id
    if subcategory_id and subcategory_id != "ALL":
        query["subcategory_id"] = subcategory_id
    if date_from:
        query["date_from"] = date_from
    if date_to:
        query["date_to"] = date_to
    return _request_forum(
        "GET",
        "/laim/forum/admin/activity?" + urlencode(query),
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_admin_reload_config(
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Actualiza estado del servicio de foro (admin)."""
    return _request_forum(
        "POST",
        "/laim/forum/admin/reload-config",
        access_token=access_token,
        session_token=session_token,
    )


def laim_forum_runtime_snapshot() -> dict[str, str]:
    """Host, puerto, poll y strikes que ya declara el entorno. Solo lectura."""
    host = str(_env_settings.get_env_value("laim_forum_api_host", "127.0.0.1") or "127.0.0.1")
    port = str(_env_settings.get_env_value("laim_forum_api_port", "8766") or "8766")
    strikes = str(_env_settings.get_env_value("laim_forum_max_strikes_url", "3") or "3")
    return {
        "host": host,
        "port": port,
        "poll": str(laim_forum_get_poll_interval_seconds()),
        "strikes": strikes,
    }


def laim_forum_get_poll_interval_seconds() -> int:
    """Intervalo de polling del foro desde env.yaml."""
    raw = _env_settings.get_env_value("laim_forum_poll_interval_seconds", "30")
    try:
        return max(3, int(str(raw).strip()))
    except ValueError:
        return 30


def _sanitize_login_error(raw: object) -> str:
    """Oculta la cadena técnica broker/backend/core en fallos de login.

    «Credenciales no válidas» solo cuando backend_core rechazó la clave; red,
    5xx, 422 o cualquier otro fallo es «Inténtelo más tarde». Usuario
    inexistente y clave errónea comparten mensaje (sin enumeración).
    """
    text = str(raw or "").lower()
    if "bloqueada por seguridad" in text:
        return MSG_ACCOUNT_LOCKED
    if "dada de baja" in text:
        return MSG_ACCOUNT_CLOSED
    if "no está habilitado" in text or "no esta habilitado" in text:
        return MSG_USER_DISABLED
    if "credenciales no válidas" in text or "credenciales inválidas" in text:
        return MSG_INVALID_CREDENTIALS
    return MSG_LOGIN_UNAVAILABLE


def login_fields_error(username: str, password: str) -> str:
    """Mensaje si falta usuario o contraseña; "" si están los dos."""
    missing_user = not (username or "").strip()
    missing_password = not (password or "")
    if missing_user and missing_password:
        return MSG_LOGIN_FIELDS_REQUIRED
    if missing_user:
        return MSG_LOGIN_USERNAME_REQUIRED
    if missing_password:
        return MSG_LOGIN_PASSWORD_REQUIRED
    return ""


def laim_login(username: str, password: str) -> dict[str, Any]:
    """Autentica un usuario a través del middleware.

    Flujo: LAIM Web → Middleware /laim/login → Broker → Backend Core.
    Con un campo vacío no se llama al middleware.
    """
    missing = login_fields_error(username, password)
    if missing:
        return {"success": False, "error": missing}
    result = _request_middleware(
        "POST",
        "/laim/login",
        payload={"username": username.strip(), "password": password},
    )
    if result.get("success"):
        return result
    return {
        "success": False,
        "error": _sanitize_login_error(result.get("error")),
    }


def laim_register(
    username: str,
    password: str,
    password_confirm: str,
    email: str,
    full_name: str,
    mobile: str | None = None,
    hcaptcha_token: str = "",
) -> dict[str, Any]:
    """Registro público de usuario LAIM."""
    payload: dict[str, Any] = {
        "username": username,
        "password": password,
        "password_confirm": password_confirm,
        "email": email,
        "full_name": full_name,
        "hcaptcha_token": hcaptcha_token,
    }
    if mobile:
        payload["mobile"] = mobile
    return _request_middleware("POST", "/laim/register", payload=payload)


def laim_mail_send(to: str, subject: str, body: str) -> dict[str, Any]:
    """Envía correo Workspace vía Mail Gateway del middleware."""
    return _request_middleware(
        "POST",
        "/laim/mail/send",
        payload={"to": to, "subject": subject, "body": body},
    )


def laim_password_reset_request(email: str, public_origin: str = "") -> dict[str, Any]:
    """Solicita el token de recuperación. El visitante no ve found/token."""
    return _request_middleware(
        "POST",
        "/laim/password-reset/request",
        payload={"email": email, "public_origin": public_origin},
    )


def laim_password_reset_status(token: str) -> dict[str, Any]:
    """Consulta si el token sigue vivo (15 min, no usado)."""
    from urllib.parse import quote

    return _request_middleware(
        "GET",
        f"/laim/password-reset/status?token={quote(token, safe='')}",
    )


def laim_password_reset_confirm(
    token: str,
    password: str,
    password_confirm: str,
) -> dict[str, Any]:
    """Confirma el cambio de contraseña (Fernet en core)."""
    return _request_middleware(
        "POST",
        "/laim/password-reset/confirm",
        payload={
            "token": token,
            "password": password,
            "password_confirm": password_confirm,
        },
    )


def laim_logout(access_token: str, session_token: str) -> dict[str, Any]:
    """Cierra sesión LAIM."""
    return _request_middleware(
        "POST",
        "/laim/logout",
        access_token=access_token,
        session_token=session_token,
    )


def laim_deactivate_own_account(
    password: str, access_token: str, session_token: str
) -> dict[str, Any]:
    """Baja lógica de la cuenta de la sesión (pide la contraseña actual).

    Flujo: LAIM Web → Middleware /laim/auth/deactivate → Broker → Backend Core.
    """
    return _request_middleware(
        "POST",
        "/laim/auth/deactivate",
        payload={"password": password},
        access_token=access_token,
        session_token=session_token,
    )


def laim_refresh_token(session_token: str) -> dict[str, Any]:
    """Renueva tokens LAIM."""
    return _request_middleware(
        "POST",
        "/laim/refresh-token",
        session_token=session_token,
    )


def _should_renew_token(expires_at: int) -> bool:
    """Indica si un token debe renovarse antes de expirar."""
    if expires_at <= 0:
        return False
    return time.time() > (expires_at - RENEWAL_THRESHOLD_SECONDS)


def ensure_valid_tokens(
    access_token: str,
    session_token: str,
    access_expires_at: int,
    session_expires_at: int,
) -> dict[str, Any]:
    """Garantiza tokens válidos renovándolos si es necesario.

    ``outcome``: ``valid`` (no hacía falta), ``renewed``, ``transient``
    (fallo de red/5xx/429: la sesión sigue y se reintenta en la siguiente
    vuelta), ``auth_rejected`` (401/403 real) o ``expired`` (la sesión
    JWT ya caducó). ``error`` solo se rellena en los dos últimos: son los
    únicos que deben volver a pedir el login.
    """
    result: dict[str, Any] = {
        "renewed": False,
        "access_token": access_token,
        "session_token": session_token,
        "access_expires_at": access_expires_at,
        "session_expires_at": session_expires_at,
        "error": "",
        "outcome": "valid",
    }

    if not _should_renew_token(access_expires_at):
        return result

    if session_expires_at <= 0 or session_expires_at <= time.time():
        result["outcome"] = "expired"
        result["error"] = MSG_SESSION_EXPIRED
        return result

    response = laim_refresh_token(session_token)
    if response.get("success") and response.get("access_token"):
        result["renewed"] = True
        result["outcome"] = "renewed"
        result["access_token"] = response["access_token"]
        result["session_token"] = response.get("session_token", session_token)
        result["access_expires_at"] = int(response.get("access_expires_at", 0))
        result["session_expires_at"] = int(response.get("session_expires_at", 0))
        return result

    if response.get("failure_kind") == FAILURE_AUTH_REJECTED:
        result["outcome"] = "auth_rejected"
        result["error"] = MSG_SESSION_EXPIRED
        return result

    result["outcome"] = "transient"
    return result


def laim_get_session_permissions(
    identity_type_id: int,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Obtiene permisos de bajo nivel para el rol."""
    return _request_middleware(
        "GET",
        f"/laim/session/permissions?identity_type_id={identity_type_id}",
        access_token=access_token,
        session_token=session_token,
    )


CAP_SERVICE_STATUSES = ("ok", "down", "unknown", "off")


def laim_captcha_health() -> str:
    """Estado de Cap para el formulario de alta: ok, down, unknown u off.

    Flujo: LAIM Web → Middleware /laim/captcha/health → Broker → Backend Core,
    que consulta Cap por la ruta interna. Cualquier fallo de esta consulta
    es ``unknown``: el alta no se bloquea por la monitorización.
    """
    try:
        result = _request_middleware("GET", "/laim/captcha/health", timeout=8.0)
    except Exception:  # noqa: BLE001
        return "unknown"
    status_value = str((result or {}).get("status") or "unknown")
    return status_value if status_value in CAP_SERVICE_STATUSES else "unknown"


def laim_get_status(
    access_token: str, session_token: str
) -> dict[str, Any]:
    """Obtiene el estado del sistema LAIM.

    Flujo: LAIM Web → Middleware /laim/status → Broker → Backend Core
    """
    return _request_middleware(
        "GET",
        "/laim/status",
        access_token=access_token,
        session_token=session_token,
    )


def laim_submit_contact_message(
    payload: dict[str, Any],
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Envía un mensaje del formulario de contacto.

    Flujo: LAIM Web → Middleware /laim/contact/messages → Broker → Backend Core
    """
    return _request_middleware(
        "POST",
        "/laim/contact/messages",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
        timeout=90.0,
    )


def laim_support_forward(
    method: str,
    endpoint: str,
    authorization: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Reenvía una operación de soporte al middleware conservando la marca interna.

    No usa X-Client-App=laimweb: el core exige caller=laim_maintenance.
    """
    base_url = _get_middleware_base_url()
    url = f"{base_url}{endpoint}"
    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "X-Client-App": "laim_maintenance",
        "X-Laim-Caller": "laim_maintenance",
        "Authorization": authorization,
    }
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.request(
                method=method,
                url=url,
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict):
                return data
            return {"success": False, "error": "respuesta no JSON"}
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text
        try:
            body = exc.response.json()
            if isinstance(body, dict):
                detail = body.get("detail", body.get("error", detail))
        except ValueError:
            pass
        return {
            "success": False,
            "error": str(detail),
            "http_status": exc.response.status_code,
        }
    except httpx.RequestError as exc:
        return {"success": False, "error": f"Error de conexión: {exc}"}


def laim_auditoria_heartbeat(
    access_token: str,
    session_token: str,
    seccion: str | None = None,
) -> dict[str, Any]:
    """Pulso de visita autenticada."""
    payload: dict[str, Any] = {}
    if seccion:
        payload["seccion"] = seccion
    return _request_middleware(
        "POST",
        "/laim/auditoria/heartbeat",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_auditoria_seccion(
    seccion: str,
    access_token: str,
    session_token: str,
) -> dict[str, Any]:
    """Cierra el tramo anterior y abre uno nuevo."""
    return _request_middleware(
        "POST",
        "/laim/auditoria/seccion",
        payload={"seccion": seccion},
        access_token=access_token,
        session_token=session_token,
    )


def laim_auditoria_instalador(
    accion: str,
    edition: str,
    platform: str,
    version: str = "",
    filename: str = "",
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Copia de script o descarga. Sesión opcional (anónimo sin user_id)."""
    return _request_middleware(
        "POST",
        "/laim/auditoria/instaladores",
        payload={
            "accion": accion,
            "edition": edition,
            "platform": platform,
            "version": version,
            "filename": filename,
        },
        access_token=access_token,
        session_token=session_token,
    )


def laim_create_ticket(
    payload: dict[str, Any],
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Crea un ticket de soporte del usuario autenticado."""
    return _request_middleware(
        "POST",
        "/laim/tickets",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_list_my_tickets(access_token: str = "", session_token: str = "") -> dict[str, Any]:
    """Lista los tickets del usuario autenticado."""
    return _request_middleware(
        "GET",
        "/laim/tickets",
        access_token=access_token,
        session_token=session_token,
    )


def laim_get_my_ticket(
    ticket_id: int,
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Detalle + hilo de un ticket propio."""
    return _request_middleware(
        "GET",
        f"/laim/tickets/{ticket_id}",
        access_token=access_token,
        session_token=session_token,
    )


def laim_ticket_notifications_pending(
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Pendientes del usuario. El poll no hace ack."""
    return _request_middleware(
        "GET",
        "/laim/tickets/notifications/pending",
        access_token=access_token,
        session_token=session_token,
    )


def laim_ack_ticket_notification(
    notif_id: int,
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Ack explícito de un aviso de ticket."""
    return _request_middleware(
        "POST",
        f"/laim/tickets/notifications/{int(notif_id)}/ack",
        access_token=access_token,
        session_token=session_token,
    )


def laim_reply_my_ticket(
    ticket_id: int,
    body: str,
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Respuesta del usuario en su ticket."""
    return _request_middleware(
        "POST",
        f"/laim/tickets/{ticket_id}/messages",
        payload={"body": body},
        access_token=access_token,
        session_token=session_token,
    )


def laim_install_notifications_pending(
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Pendientes de reconocer. El poll no hace ack."""
    return _request_middleware(
        "GET",
        "/laim/installations/notifications/pending",
        access_token=access_token,
        session_token=session_token,
    )


def laim_ack_install_notification(
    notif_id: int,
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    return _request_middleware(
        "POST",
        f"/laim/installations/notifications/{int(notif_id)}/ack",
        access_token=access_token,
        session_token=session_token,
    )


def laim_list_installations(access_token: str = "", session_token: str = "") -> dict[str, Any]:
    """Lista las instalaciones LAIM del usuario."""
    return _request_middleware(
        "GET",
        "/laim/installations",
        access_token=access_token,
        session_token=session_token,
    )


def laim_verify_serial(
    serial_number: str,
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Comprueba el HMAC del serial en backend_core (nunca en el navegador)."""
    return _request_middleware(
        "POST",
        "/laim/installations/verify",
        payload={"serial_number": serial_number},
        access_token=access_token,
        session_token=session_token,
    )


def laim_register_installation(
    payload: dict[str, Any],
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Alta manual de una instalación."""
    return _request_middleware(
        "POST",
        "/laim/installations",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_update_installation(
    installation_id: int,
    payload: dict[str, Any],
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    """Edita SO/edición. Hostname y serial son inmutables en el core."""
    return _request_middleware(
        "PATCH",
        f"/laim/installations/{int(installation_id)}",
        payload=payload,
        access_token=access_token,
        session_token=session_token,
    )


def laim_recognize_installation(
    installation_id: int,
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    return _request_middleware(
        "POST",
        f"/laim/installations/{int(installation_id)}/recognize",
        access_token=access_token,
        session_token=session_token,
    )


def laim_reject_installation(
    installation_id: int,
    access_token: str = "",
    session_token: str = "",
) -> dict[str, Any]:
    return _request_middleware(
        "POST",
        f"/laim/installations/{int(installation_id)}/reject",
        access_token=access_token,
        session_token=session_token,
    )
