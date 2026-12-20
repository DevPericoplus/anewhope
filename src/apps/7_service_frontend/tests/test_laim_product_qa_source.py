"""`source=qa` de laim_qa llega hasta backend_core (laim_maintenance
internal/docs/Certificacion_real_de_parches.md § 20, opción A; usuario
2026-12-20): middleware y broker solo reenvían la marca «qa» en la descarga
del parche y de las notas; cualquier otro `source` (p. ej. «install-script»,
la auditoría del script de instalación) se queda en el middleware y la
llamada al broker es la de siempre. Qué árbol se lee lo decide backend_core.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

_APPS = Path(__file__).resolve().parents[2]


def _load(module_name: str, path: Path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


middleware_client = _load("broker_backend_client_qa_source_test", _APPS / "7_service_frontend" / "broker_backend_client.py")
broker_client = _load("interfacetocore_qa_source_test", _APPS / "8_service_backend" / "interfacetocore.py")


def _urls(module, cls_name: str, method: str, *args, **kwargs) -> list[str]:
    cls = getattr(module, cls_name)
    client = object.__new__(cls)
    urls: list[str] = []
    client._base_url = "http://next"
    client._client_app = "test"
    client._build_headers = lambda: {}

    def get(url, **kw):
        urls.append(url)
        return SimpleNamespace(content=b"x", headers={}, raise_for_status=lambda: None)

    client._client = SimpleNamespace(get=get)
    getattr(cls, method)(client, *args, **kwargs)
    return urls


PATCH_ARGS = ("community_edition", "patch", "linux_deb", "3.2.12", "laim_patch_3.2.12_amd64.tar")


def test_both_clients_forward_only_the_qa_mark_of_a_patch_download() -> None:
    for module, cls in ((middleware_client, "BrokerBackendClient"), (broker_client, "CoreBackendClient")):
        assert _urls(module, cls, "download_laim_product", *PATCH_ARGS, "", "qa") == [
            "http://next/product/download?edition=community_edition&artifact_type=patch&platform=linux_deb"
            "&version=3.2.12&filename=laim_patch_3.2.12_amd64.tar&source=qa"
        ]
        for other in ("", "install-script", "QA", "qa&x=1"):
            assert _urls(module, cls, "download_laim_product", *PATCH_ARGS, "", other) == [
                "http://next/product/download?edition=community_edition&artifact_type=patch&platform=linux_deb"
                "&version=3.2.12&filename=laim_patch_3.2.12_amd64.tar"
            ]


def test_both_clients_forward_only_the_qa_mark_of_the_notes() -> None:
    for module, cls in ((middleware_client, "BrokerBackendClient"), (broker_client, "CoreBackendClient")):
        assert _urls(module, cls, "download_laim_product_notes", "community_edition", "3.2.12", "qa") == [
            "http://next/product/notes/download?edition=community_edition&version=3.2.12&source=qa"
        ]
        assert _urls(module, cls, "download_laim_product_notes", "community_edition", "3.2.12") == [
            "http://next/product/notes/download?edition=community_edition&version=3.2.12"
        ]


def test_the_endpoints_and_routers_pass_source_on() -> None:
    api = (_APPS / "7_service_frontend" / "apife.py").read_text(encoding="utf-8")
    assert "session, edition, artifact_type, platform, version, filename, plugin_name, source" in api
    assert "router.download_laim_product_notes(session, edition, version, source)" in api
    middleware = (_APPS / "7_service_frontend" / "routermiddleware.py").read_text(encoding="utf-8")
    assert "edition, artifact_type, platform, version, filename, plugin_name, source" in middleware
    assert "self._broker_client.download_laim_product_notes(edition, version, source)" in middleware
    broker_api = (_APPS / "8_service_backend" / "apibe.py").read_text(encoding="utf-8")
    assert "edition, artifact_type, platform, version, filename, plugin_name, source" in broker_api
    assert "router.download_laim_product_notes(edition, version, source)" in broker_api
    broker = (_APPS / "8_service_backend" / "routerbroker.py").read_text(encoding="utf-8")
    assert "edition, artifact_type, platform, version, filename, plugin_name, source" in broker
    assert "self._core_client.download_laim_product_notes(edition, version, source)" in broker
