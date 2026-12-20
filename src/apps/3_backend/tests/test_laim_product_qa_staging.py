"""Árbol de QA de laim_product (`source=qa`, laim_maintenance
internal/docs/Certificacion_real_de_parches.md § 20, opción A; usuario
2026-12-20).

Antes del Upload, laim_maintenance deja el parche y las notas de N en
<storage>/.qa_staging/<edición>/… del backend de silicon o dev (nunca pre).
backend_core los sirve solo a una descarga con `source=qa` y solo si
LAIM_QA_STAGING está activo en ese entorno. Con `source=qa` un parche o unas
notas salen **solo** de ese árbol: nunca del real (la certificación prueba
los bytes que dejó laim_maintenance, y su sha256 es el de laim_maintenance).
Sin la variable, `source=qa` se ignora y todo es como antes. El instalador y
el paquete con `source=qa` siguen saliendo del árbol real (la entrega del
instalador de laim_qa ya lo pide así).
"""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

PATCH = "laim_patch_3.2.12_amd64.tar"


def _load_apicore() -> Any:
    module_path = Path(__file__).resolve().parents[1] / "apicore.py"
    spec = importlib.util.spec_from_file_location("apicore_qa_staging", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _staged_patch(root: Path, data: bytes = b"qa patch") -> Path:
    return _write(root / ".qa_staging" / "community_edition" / "patches" / "linux" / "deb" / "3.2.12" / PATCH, data)


def _real_patch(root: Path, data: bytes = b"real patch") -> Path:
    return _write(root / "community_edition" / "patches" / "linux" / "deb" / "3.2.12" / PATCH, data)


def _staged_notes(root: Path, data: bytes = b"## 3.2.12 qa\n") -> Path:
    return _write(root / ".qa_staging" / "community_edition" / "patches" / "notes" / "3.2.12.md", data)


def _real_notes(root: Path, data: bytes = b"## 3.2.12 real\n") -> Path:
    return _write(root / "community_edition" / "patches" / "notes" / "3.2.12.md", data)


def _patch_params(**extra: str) -> dict[str, str]:
    params = {"edition": "community_edition", "artifact_type": "patch", "platform": "linux_deb",
              "version": "3.2.12", "filename": PATCH}
    params.update(extra)
    return params


@pytest.fixture()
def client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.setenv("LAIM_PRODUCT_STORAGE", str(tmp_path))
    monkeypatch.setenv("LAIM_QA_STAGING", "1")
    apicore = _load_apicore()
    # The checksum repository needs MariaDB; the QA tree never uses it.
    monkeypatch.setattr(apicore, "_get_checksum_repo", lambda: (_ for _ in ()).throw(RuntimeError("sin BBDD")))
    return TestClient(apicore.app)


def test_a_qa_download_of_a_patch_reads_the_qa_tree_with_its_sha256(client: TestClient, tmp_path: Path) -> None:
    _staged_patch(tmp_path, b"qa patch bytes")
    response = client.get("/product/download", params=_patch_params(source="qa"))
    assert response.status_code == 200
    assert response.content == b"qa patch bytes"
    assert response.headers["X-Content-SHA256"] == hashlib.sha256(b"qa patch bytes").hexdigest()


def test_a_qa_download_never_falls_back_to_the_real_tree(client: TestClient, tmp_path: Path) -> None:
    _real_patch(tmp_path)
    _real_notes(tmp_path)
    assert client.get("/product/download", params=_patch_params(source="qa")).status_code == 404
    notes = client.get("/product/notes/download",
                       params={"edition": "community_edition", "version": "3.2.12", "source": "qa"})
    assert notes.status_code == 404


def test_the_qa_tree_wins_over_the_real_one_and_the_normal_download_is_unchanged(client: TestClient,
                                                                                 tmp_path: Path) -> None:
    _real_patch(tmp_path, b"real")
    _staged_patch(tmp_path, b"qa")
    assert client.get("/product/download", params=_patch_params(source="qa")).content == b"qa"
    assert client.get("/product/download", params=_patch_params()).content == b"real"
    # Any other source (the install script's audit mark) is the real tree.
    assert client.get("/product/download", params=_patch_params(source="install-script")).content == b"real"


def test_the_qa_notes_come_from_the_qa_tree(client: TestClient, tmp_path: Path) -> None:
    _real_notes(tmp_path, b"real notes")
    _staged_notes(tmp_path, b"qa notes")
    params = {"edition": "community_edition", "version": "3.2.12"}
    assert client.get("/product/notes/download", params={**params, "source": "qa"}).content == b"qa notes"
    assert client.get("/product/notes/download", params=params).content == b"real notes"


def test_without_the_flag_source_qa_is_ignored(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LAIM_PRODUCT_STORAGE", str(tmp_path))
    monkeypatch.delenv("LAIM_QA_STAGING", raising=False)
    apicore = _load_apicore()
    monkeypatch.setattr(apicore, "_get_checksum_repo", lambda: (_ for _ in ()).throw(RuntimeError("sin BBDD")))
    client = TestClient(apicore.app)
    _real_patch(tmp_path, b"real")
    _staged_patch(tmp_path, b"qa")
    assert client.get("/product/download", params=_patch_params(source="qa")).content == b"real"
    for off in ("0", "false", "", "no"):
        monkeypatch.setenv("LAIM_QA_STAGING", off)
        assert client.get("/product/download", params=_patch_params(source="qa")).content == b"real"


def test_installers_and_packages_with_source_qa_keep_the_real_tree(client: TestClient, tmp_path: Path) -> None:
    name = "laim_3.2.12_amd64.deb"
    _write(tmp_path / "community_edition" / "installers" / "linux" / "deb" / "3.2.12" / name, b"installer")
    _write(tmp_path / ".qa_staging" / "community_edition" / "installers" / "linux" / "deb" / "3.2.12" / name, b"x")
    response = client.get("/product/download", params={"edition": "community_edition", "artifact_type": "installer",
                                                       "platform": "linux_deb", "version": "3.2.12",
                                                       "filename": name, "source": "qa"})
    assert response.content == b"installer"


def test_the_qa_tree_keeps_the_path_guards(client: TestClient, tmp_path: Path) -> None:
    _write(tmp_path / ".qa_staging" / "secret.txt", b"x")
    _write(tmp_path / "community_edition" / "patches" / "linux" / "deb" / "secret.tar", b"x")
    for params in (_patch_params(source="qa", version=".."), _patch_params(source="qa", filename="..")):
        assert client.get("/product/download", params=params).status_code in (400, 403, 404)
    assert client.get("/product/download", params=_patch_params(source="qa", edition="../.qa_staging")).status_code == 400
    assert client.get("/product/notes/download",
                      params={"edition": "community_edition", "version": "../x", "source": "qa"}).status_code == 400


def test_a_symlink_in_the_qa_tree_that_leaves_it_is_refused(client: TestClient, tmp_path: Path) -> None:
    real = _real_patch(tmp_path, b"real")
    leaf = tmp_path / ".qa_staging" / "community_edition" / "patches" / "linux" / "deb"
    leaf.mkdir(parents=True)
    (leaf / "3.2.12").symlink_to(real.parent)
    assert client.get("/product/download", params=_patch_params(source="qa")).status_code in (403, 404)


def test_the_listing_and_the_update_offer_never_see_the_qa_tree(client: TestClient, tmp_path: Path) -> None:
    staged = _staged_patch(tmp_path)
    (staged.parent.parent / "latest").symlink_to(f"3.2.12/{PATCH}")
    listing = client.get("/product/list", params={"edition": "community_edition", "artifact_type": "patch",
                                                  "platform": "linux_deb"})
    assert listing.json() == {"versions": [], "latest": None}
    offer = client.get("/check_last_version", params={"edition": "community_edition", "platform": "linux_deb",
                                                      "current_version": "3.2.11"})
    assert offer.json()["has_update"] is False
