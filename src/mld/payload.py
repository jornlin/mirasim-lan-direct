"""Patch the installed renderer payload.

Since app build 0.0.87x the desktop shell no longer loads the window renderer
from ``app.asar``.  It downloads a payload to ``~/.mirasim/app/<version>/`` and
loads ``renderer/index.html`` from there (see ``payload.json`` and the shell's
``state.json``).  Patching ``app.asar`` alone therefore has no effect on the
visible UI.

A payload ships ``renderer/integrity.json``: a size + SHA-256 manifest of every
file in the renderer directory.  The shell verifies it (``installVerify`` IPC)
and the updater can repair a damaged install, so every file this module
rewrites must also be re-hashed in that manifest.  ``integrity.json`` does not
list itself, which makes that safe.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence

from . import config, patch
from .asar import Asar


class PayloadError(RuntimeError):
    pass


@dataclass(frozen=True)
class Payload:
    dir: Path          # ~/.mirasim/app/<version>
    version: str
    renderer_index: Path
    data: dict

    @property
    def renderer_dir(self) -> Path:
        return self.renderer_index.parent

    @property
    def integrity_path(self) -> Path:
        return self.renderer_dir / "integrity.json"


def root_dir() -> Path:
    """The payload root the shell uses (``MIRASIM_HOME`` or ~/.mirasim)."""
    home = os.environ.get("MIRASIM_HOME", "").strip()
    base = Path(home) if home else Path.home() / ".mirasim"
    return base / "app"


def _read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _version_key(version: str) -> tuple:
    core = version.split("+")[0].lstrip("vV").split("-")[0]
    out = []
    for part in core.split("."):
        try:
            out.append(int(part))
        except ValueError:
            out.append(0)
    return tuple(out)


def _make(dir: Path, data: dict) -> Payload:
    renderer = data.get("renderer") or "renderer/index.html"
    return Payload(dir=dir, version=str(data["version"]),
                   renderer_index=dir / renderer, data=data)


def active(root: Optional[Path] = None) -> Optional[Payload]:
    """The payload the shell would load: pending, then good, then newest.

    Mirrors the shell's ``QG`` selection, without its shell-ABI filter: this
    tool only needs a usable ``payload.json`` and a renderer path.
    """
    root = root or root_dir()
    state = _read_json(root / "state.json") or {}
    quarantined = set(state.get("quarantined") or [])
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return None
    installed = []
    for entry in entries:
        if not entry.is_dir():
            continue
        data = _read_json(entry / "payload.json")
        if not data or not isinstance(data.get("version"), str) or not data["version"].strip():
            continue
        if not (entry / (data.get("renderer") or "renderer/index.html")).is_file():
            continue
        installed.append((entry, data))
    if not installed:
        return None
    by_version = {data["version"]: (entry, data) for entry, data in installed}
    for key in ("pending", "good"):
        version = state.get(key)
        if version in by_version and version not in quarantined:
            entry, data = by_version[version]
            return _make(entry, data)
    entry, data = max(installed, key=lambda pair: _version_key(pair[1]["version"]))
    return _make(entry, data)


def all_installed(root: Optional[Path] = None) -> List[Payload]:
    root = root or root_dir()
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []
    out = []
    for entry in entries:
        if not entry.is_dir():
            continue
        data = _read_json(entry / "payload.json")
        if data and isinstance(data.get("version"), str):
            out.append(_make(entry, data))
    return out


def _load(payload: Payload) -> Asar:
    """Read the renderer as an asar-shaped container.

    Keys mirror ``app.asar`` (``/renderer/...``), so the same patch functions
    match without a second code path.
    """
    inst = Asar({"files": {}}, [], {})
    renderer = payload.renderer_dir
    for path in sorted(renderer.rglob("*")):
        if path.is_file() and path.suffix in (".js", ".mjs", ".html"):
            rel = path.relative_to(renderer).as_posix()
            inst.contents["/renderer/" + rel] = path.read_bytes()
    return inst


def read_marker(payload: Payload) -> str:
    try:
        return patch.read_marker(_load(payload))
    except OSError:
        return ""


def looks_patched(payload: Payload, origins: Sequence[str] = ()) -> bool:
    try:
        return patch.looks_patched(_load(payload), origins)
    except OSError:
        return False


def backup_dir(payload: Payload) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return config.backups_dir() / "payload" / ("%s.%s" % (payload.version, stamp))


def _backup(payload: Payload, paths: Sequence[str]) -> Path:
    """Copy the files about to change (relative to the renderer) plus the manifest."""
    dest = backup_dir(payload)
    dest.mkdir(parents=True, exist_ok=True)
    for rel in paths:
        src = payload.renderer_dir / rel
        if src.is_file():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    shutil.copy2(payload.integrity_path, dest / "integrity.json")
    return dest


def _latest_backup(payload: Payload) -> Optional[Path]:
    base = config.backups_dir() / "payload"
    candidates = sorted(base.glob(payload.version + ".*"), reverse=True) if base.is_dir() else []
    for cand in candidates:
        if (cand / "integrity.json").is_file():
            return cand
    return None


def restore(payload: Payload) -> bool:
    """Put the last backed-up renderer files (and manifest) back."""
    dest = _latest_backup(payload)
    if dest is None:
        return False
    for path in sorted(dest.rglob("*")):
        if path.is_file():
            target = payload.renderer_dir / path.relative_to(dest)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    return True


def _write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".mld-new")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def apply(payload: Payload, targets: Sequence[patch.Target], *,
          app_binary: Optional[str | Path] = None, validate: bool = True,
          dry_run: bool = False) -> List[str]:
    """Rewrite the payload renderer and keep ``integrity.json`` consistent."""
    inst = _load(payload)
    changed = patch.patch_js(inst, targets)
    changed += patch.patch_install_id(inst)
    changed += patch.patch_install_id_route(inst)
    changed += patch.patch_collab_gate(inst)
    changed += patch.patch_hybrid_transport(inst)
    changed += patch.patch_csp(inst, [t.origin for t in targets])
    changed = list(dict.fromkeys(changed))
    if not changed:
        raise PayloadError("no renderer shape matched in payload %s" % payload.version)

    if validate:
        binary = patch._node_binary(app_binary, None)
        if binary is None:
            raise PayloadError("cannot find the app's Electron binary for syntax checking")
        for path in changed:
            if path.endswith((".js", ".mjs")):
                patch.validate_js(binary, inst.contents[path], path)

    if dry_run:
        return changed

    rels = [p.lstrip("/")[len("renderer/"):] if p.lstrip("/").startswith("renderer/")
            else p.lstrip("/") for p in changed]
    _backup(payload, rels)

    manifest = _read_json(payload.integrity_path)
    if manifest is None or manifest.get("version") != 1 or not isinstance(manifest.get("files"), dict):
        raise PayloadError("payload %s has no usable integrity.json" % payload.version)

    for path, rel in zip(changed, rels):
        data = inst.contents[path]
        _write_atomic(payload.renderer_dir / rel, data)
        entry = manifest["files"].setdefault(rel, {})
        entry["size"] = len(data)
        entry["sha256"] = hashlib.sha256(data).hexdigest()

    payload.integrity_path.write_text(
        json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return changed


def verify_integrity(payload: Payload) -> tuple:
    """Return ``(checked, damaged)`` exactly as the shell's installVerify does."""
    manifest = _read_json(payload.integrity_path)
    if not manifest or manifest.get("version") != 1 or not isinstance(manifest.get("files"), dict):
        return 0, []
    damaged = []
    for rel, meta in manifest["files"].items():
        path = payload.renderer_dir / rel
        try:
            data = path.read_bytes()
        except OSError:
            damaged.append({"path": rel, "kind": "missing"})
            continue
        if len(data) != int(meta.get("size", -1)) or \
                hashlib.sha256(data).hexdigest() != meta.get("sha256"):
            damaged.append({"path": rel, "kind": "rewritten"})
    return len(manifest["files"]), damaged
