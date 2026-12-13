"""Manifiesto de actualización firmado (LAIM pkg218, C5).

laim_maintenance escribe, tras los parches y paquetes de una versión,
`<LAIM_PRODUCT_STORAGE>/<edición>/patches/manifest/<versión>.json` y su firma
Ed25519 `<versión>.json.sig` (base64, una línea), y los sube por fmanagement
(`POST /product/manifest/upload`). backend_core los lee del mismo almacén en
`/check_last_version` y los devuelve tal cual: la firma es de los bytes
exactos, así que el JSON nunca se re-serializa.

Aquí no se verifica la firma (el servidor no tiene la clave pública: eso lo
hace LAIM). Solo se comprueba que el manifiesto describe la oferta (misma
edición y versión) para no mandar uno que el cliente rechazaría por otra
versión. Cualquier problema devuelve None y un motivo: la oferta sigue con el
HMAC de siempre.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from pathlib import Path

MAX_MANIFEST_BYTES = 1 << 20
MAX_SIGNATURE_BYTES = 4 << 10
_EDITIONS = {"community_edition", "advance"}
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


@dataclass(frozen=True, slots=True)
class UpdateManifest:
    text: str
    signature: str


@dataclass(frozen=True, slots=True)
class ManifestLookup:
    manifest: UpdateManifest | None
    reason: str = ""


def manifest_paths(storage_base: Path, edition: str, version: str) -> tuple[Path, Path, Path] | None:
    """(carpeta, json, sig) dentro de `<edición>/patches/manifest`, o None."""
    if edition not in _EDITIONS or not _VERSION.match(version or ""):
        return None
    leaf = Path(storage_base) / edition / "patches" / "manifest"
    return leaf, leaf / f"{version}.json", leaf / f"{version}.json.sig"


def _inside(path: Path, leaf: Path) -> bool:
    try:
        resolved = path.resolve(strict=True)
        return resolved.parent == leaf.resolve(strict=True)
    except (OSError, RuntimeError):
        return False


def _read_bounded(path: Path, limit: int) -> bytes:
    with path.open("rb") as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise ValueError("demasiado grande")
    return data


def find_update_manifest(storage_base: Path, edition: str, version: str) -> ManifestLookup:
    """Busca el manifiesto de `edition`/`version`. Nunca lanza."""
    paths = manifest_paths(storage_base, edition, version)
    if paths is None:
        return ManifestLookup(None, "edición o versión no válidas")
    leaf, json_path, sig_path = paths
    try:
        if not json_path.exists() and not json_path.is_symlink():
            return ManifestLookup(None, "sin manifiesto")
        if not sig_path.exists() and not sig_path.is_symlink():
            return ManifestLookup(None, "sin manifiesto: falta la firma")
        if not _inside(json_path, leaf) or not _inside(sig_path, leaf):
            return ManifestLookup(None, "ruta fuera de la carpeta del manifiesto")
        raw = _read_bounded(json_path, MAX_MANIFEST_BYTES)
        raw_sig = _read_bounded(sig_path, MAX_SIGNATURE_BYTES)
    except (OSError, ValueError) as exc:
        return ManifestLookup(None, f"no se puede leer: {exc.__class__.__name__}")

    try:
        text = raw.decode("utf-8")
        doc = json.loads(text)
    except (UnicodeDecodeError, ValueError):
        return ManifestLookup(None, "no es JSON UTF-8")
    if not isinstance(doc, dict):
        return ManifestLookup(None, "no es un objeto JSON")
    if doc.get("edition") != edition or doc.get("version") != version:
        return ManifestLookup(None, "describe otra edición o versión")

    try:
        signature = raw_sig.decode("ascii").strip()
        if not signature or any(c.isspace() for c in signature):
            raise ValueError("vacía o de varias líneas")
        base64.b64decode(signature, validate=True)
    except (UnicodeDecodeError, ValueError, binascii.Error):
        return ManifestLookup(None, "la firma no es base64 de una línea")
    return ManifestLookup(UpdateManifest(text=text, signature=signature))


def load_update_manifest(storage_base: Path, edition: str, version: str) -> UpdateManifest | None:
    return find_update_manifest(storage_base, edition, version).manifest
