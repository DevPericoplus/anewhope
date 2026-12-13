"""Manifiesto de actualización firmado en /check_last_version (LAIM pkg218, C5).

laim_maintenance escribe `<edición>/patches/manifest/<versión>.json` y su
firma Ed25519 `<versión>.json.sig` (fmanagement `POST
/product/manifest/upload`). Si existen para la versión que se ofrece, la
respuesta añade `update_manifest` (el texto exacto del JSON) y
`update_manifest_sig` (base64). El HMAC y `signed_payload` no cambian
(clientes ≤ 3.2.11). Sin manifiesto, o si no se puede leer, la respuesta es
la de siempre y se anota en el log: nunca falla por esto.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

_KEY_A = base64.urlsafe_b64encode(b"A" * 32).decode().rstrip("=")
_SIG = base64.b64encode(b"s" * 64).decode()


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class _Keys:
    def get_current_key(self, major_version: str, key_kind: str = "exchange") -> Any:
        if major_version != "3":
            return None
        return type("K", (), {"key_id": 7, "major_version": major_version, "key_value": _KEY_A})()

    def ensure_exchange_key(self, major_version: str, key_value: str) -> Any:
        raise AssertionError("no debe sembrar: ya hay fila")


def _manifest_text(version: str = "3.2.12", edition: str = "community_edition") -> str:
    # Orden y espacios propios: el texto tiene que llegar tal cual (la firma
    # es de los bytes exactos), nunca re-serializado.
    return (
        '{"format":1, "kind":"release","edition":"%s","version":"%s",'
        '"key_id":"abcd1234","issued_at":"2026-12-13T10:00:00Z","expires_at":"",'
        '"artifacts":[{"platform":"windows","artifact":"patch","file":"laim_patch_%s_windows.tar",'
        '"sha256":"00","size":3}]}\n'
    ) % (edition, version, version)


def _publish_patch(tmp_path: Path, version: str = "3.2.12", platform_dir: str = "windows") -> str:
    filename = f"laim_patch_{version}_windows.tar"
    leaf = tmp_path / "community_edition" / "patches" / platform_dir
    (leaf / version).mkdir(parents=True, exist_ok=True)
    (leaf / version / filename).write_bytes(b"tar")
    latest = leaf / "latest"
    if latest.is_symlink():
        latest.unlink()
    latest.symlink_to(f"{version}/{filename}")
    return filename


def _publish_manifest(tmp_path: Path, version: str = "3.2.12", text: str | None = None, sig: str | None = _SIG + "\n") -> Path:
    leaf = tmp_path / "community_edition" / "patches" / "manifest"
    leaf.mkdir(parents=True, exist_ok=True)
    path = leaf / f"{version}.json"
    path.write_text(_manifest_text(version) if text is None else text, encoding="utf-8")
    if sig is not None:
        (leaf / f"{version}.json.sig").write_text(sig, encoding="utf-8")
    return path


def _client(tmp_path: Path, monkeypatch, name: str) -> TestClient:
    monkeypatch.setenv("LAIM_PRODUCT_STORAGE", str(tmp_path))
    monkeypatch.delenv("LAIM_EXCHANGE_KEY", raising=False)
    apicore = _load(name, Path(__file__).resolve().parents[1] / "apicore.py")
    monkeypatch.setattr(apicore, "_exchange_key_repo", _Keys())
    return TestClient(apicore.app)


def _check(client: TestClient, **extra: str) -> dict[str, Any]:
    params = {"edition": "community_edition", "platform": "windows", "current_version": "3.2.11", **extra}
    response = client.get("/check_last_version", params=params)
    assert response.status_code == 200
    return response.json()


def _hmac_hex(raw: bytes, message: str) -> str:
    return hmac.new(raw, message.encode("utf-8"), hashlib.sha256).hexdigest()


def test_the_manifest_of_the_offered_version_travels_verbatim(tmp_path: Path, monkeypatch) -> None:
    filename = _publish_patch(tmp_path)
    _publish_manifest(tmp_path)
    body = _check(_client(tmp_path, monkeypatch, "apicore_manifest_ok"))
    assert body["has_update"] is True
    assert body["update_manifest"] == _manifest_text()
    assert body["update_manifest_sig"] == _SIG
    # El HMAC de siempre, intacto.
    sha = hashlib.sha256(b"tar").hexdigest()
    payload = f"community_edition|windows|patch|3.2.12|{filename}|sha256={sha}"
    assert body["signed_payload"] == payload
    assert body["signature"] == _hmac_hex(b"A" * 32, payload)


def test_without_a_manifest_the_response_is_the_same_as_before(tmp_path: Path, monkeypatch, caplog) -> None:
    _publish_patch(tmp_path)
    with caplog.at_level("INFO"):
        body = _check(_client(tmp_path, monkeypatch, "apicore_manifest_none"))
    assert body["has_update"] is True
    assert "update_manifest" not in body
    assert "update_manifest_sig" not in body
    assert "sin manifiesto de actualización" in caplog.text


def test_a_manifest_without_its_signature_is_not_sent(tmp_path: Path, monkeypatch, caplog) -> None:
    _publish_patch(tmp_path)
    _publish_manifest(tmp_path, sig=None)
    with caplog.at_level("INFO"):
        body = _check(_client(tmp_path, monkeypatch, "apicore_manifest_nosig"))
    assert body["has_update"] is True
    assert "update_manifest" not in body and "update_manifest_sig" not in body
    assert "sin manifiesto de actualización" in caplog.text


def test_the_manifest_of_another_version_is_never_sent(tmp_path: Path, monkeypatch) -> None:
    _publish_patch(tmp_path, "3.2.12")
    _publish_manifest(tmp_path, "3.2.11")
    body = _check(_client(tmp_path, monkeypatch, "apicore_manifest_otherver"))
    assert body["has_update"] is True
    assert "update_manifest" not in body


@pytest.mark.parametrize(
    "text",
    [
        "no es json",
        json.dumps({"edition": "community_edition", "version": "3.2.13"}),
        json.dumps({"edition": "advance", "version": "3.2.12"}),
        "[1, 2]",
    ],
)
def test_a_manifest_that_does_not_describe_the_offer_is_not_sent(tmp_path: Path, monkeypatch, caplog, text: str) -> None:
    _publish_patch(tmp_path)
    _publish_manifest(tmp_path, text=text)
    with caplog.at_level("WARNING"):
        body = _check(_client(tmp_path, monkeypatch, f"apicore_manifest_bad_{abs(hash(text))}"))
    assert body["has_update"] is True
    assert "update_manifest" not in body
    assert "manifiesto de actualización" in caplog.text


def test_a_bad_signature_file_is_not_sent(tmp_path: Path, monkeypatch, caplog) -> None:
    _publish_patch(tmp_path)
    _publish_manifest(tmp_path, sig="no*es*base64\n")
    with caplog.at_level("WARNING"):
        body = _check(_client(tmp_path, monkeypatch, "apicore_manifest_badsig"))
    assert "update_manifest" not in body


def test_an_unreadable_manifest_never_breaks_the_offer(tmp_path: Path, monkeypatch, caplog) -> None:
    _publish_patch(tmp_path)
    leaf = tmp_path / "community_edition" / "patches" / "manifest"
    (leaf / "3.2.12.json").mkdir(parents=True)  # un directorio no se puede leer como fichero
    (leaf / "3.2.12.json.sig").write_text(_SIG, encoding="utf-8")
    with caplog.at_level("WARNING"):
        body = _check(_client(tmp_path, monkeypatch, "apicore_manifest_unreadable"))
    assert body["has_update"] is True
    assert "update_manifest" not in body


def test_a_manifest_link_out_of_the_storage_is_not_followed(tmp_path: Path, monkeypatch) -> None:
    storage = tmp_path / "storage"
    storage.mkdir()
    _publish_patch(storage)
    outside = tmp_path / "outside.json"
    outside.write_text(_manifest_text(), encoding="utf-8")
    leaf = storage / "community_edition" / "patches" / "manifest"
    leaf.mkdir(parents=True)
    (leaf / "3.2.12.json").symlink_to(outside)
    (leaf / "3.2.12.json.sig").write_text(_SIG, encoding="utf-8")
    body = _check(_client(storage, monkeypatch, "apicore_manifest_symlink"))
    assert "update_manifest" not in body


def test_no_update_no_manifest(tmp_path: Path, monkeypatch) -> None:
    _publish_patch(tmp_path)
    _publish_manifest(tmp_path)
    body = _check(_client(tmp_path, monkeypatch, "apicore_manifest_noupdate"), current_version="3.2.12")
    assert body["has_update"] is False
    assert "update_manifest" not in body


def test_the_package_channel_carries_the_manifest_too(tmp_path: Path, monkeypatch) -> None:
    leaf = tmp_path / "community_edition" / "packages" / "linux" / "deb"
    (leaf / "3.2.12").mkdir(parents=True)
    (leaf / "3.2.12" / "laim_3.2.12_amd64.deb").write_bytes(b"deb")
    (leaf / "latest").symlink_to("3.2.12/laim_3.2.12_amd64.deb")
    _publish_manifest(tmp_path)
    body = _check(_client(tmp_path, monkeypatch, "apicore_manifest_pkg"), platform="linux_deb", artifact="package")
    assert body["artifact_type"] == "package"
    assert body["update_manifest"] == _manifest_text()
    assert body["update_manifest_sig"] == _SIG


def test_a_plugin_offer_never_carries_the_product_manifest(tmp_path: Path, monkeypatch) -> None:
    leaf = tmp_path / "community_edition" / "plugins" / "sentfiletoremote" / "patches" / "windows"
    (leaf / "3.2.12").mkdir(parents=True)
    (leaf / "3.2.12" / "p.tar").write_bytes(b"p")
    (leaf / "latest").symlink_to("3.2.12/p.tar")
    _publish_manifest(tmp_path)
    body = _check(_client(tmp_path, monkeypatch, "apicore_manifest_plugin"), plugin_name="sentfiletoremote")
    assert body["has_update"] is True
    assert "update_manifest" not in body


def test_the_shared_loader_never_raises(tmp_path: Path) -> None:
    mod = _load(
        "laim_update_manifest_t",
        Path(__file__).resolve().parents[3] / "2_shared_application" / "security" / "laim_update_manifest.py",
    )
    assert mod.load_update_manifest(tmp_path / "nada", "community_edition", "3.2.12") is None
    assert mod.load_update_manifest(tmp_path, "community_edition", "../3.2.12") is None
    assert mod.load_update_manifest(tmp_path, "bogus", "3.2.12") is None
