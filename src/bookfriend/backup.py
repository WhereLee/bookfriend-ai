from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Sequence

SCHEMA_VERSION = 1
MANIFEST_NAME = "manifest.json"
_MEMORY_ENTRY = "memory/memory-snapshot.json"
_EXPORT_DIRS = ("sessions", "session-index", "novel/library")
_EXPORT_FILES = ("novel/rules.json", "model-selection.json")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _collect_files(data_dir: Path, *, include_artifacts: bool) -> list[Path]:
    files: list[Path] = []
    for directory in _EXPORT_DIRS:
        root = data_dir / directory
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    files.append(path)
    for relative in _EXPORT_FILES:
        path = data_dir / relative
        if path.is_file() and not path.is_symlink():
            files.append(path)
    if include_artifacts:
        root = data_dir / "artifacts"
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    files.append(path)
    return files


def export_data(
    data_dir: str | Path,
    output: str | Path,
    *,
    include_artifacts: bool = True,
    memory_dsn: str | None = None,
) -> dict[str, Any]:
    root = Path(data_dir).resolve()
    if not root.is_dir():
        raise ValueError(f"data dir not found: {data_dir}")
    target = Path(output).resolve()
    if target == root or root in target.parents:
        raise ValueError("backup output must be outside the data dir")
    files = _collect_files(root, include_artifacts=include_artifacts)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    entries: list[dict[str, Any]] = []
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in files:
                relative = path.relative_to(root).as_posix()
                if relative == MANIFEST_NAME:
                    raise ValueError("data file conflicts with manifest name")
                archive.write(path, relative)
                entries.append(
                    {
                        "path": relative,
                        "size": path.stat().st_size,
                        "sha256": _sha256_file(path),
                    }
                )
            memory_included = False
            if memory_dsn:
                from .novel_app.memory.backup import export_memory_snapshot

                snapshot = export_memory_snapshot(memory_dsn)
                payload = (
                    json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
                ).encode("utf-8")
                archive.writestr(_MEMORY_ENTRY, payload)
                entries.append(
                    {
                        "path": _MEMORY_ENTRY,
                        "size": len(payload),
                        "sha256": hashlib.sha256(payload).hexdigest(),
                    }
                )
                memory_included = True
            manifest = {
                "schemaVersion": SCHEMA_VERSION,
                "createdAt": _utc_now(),
                "includeArtifacts": include_artifacts,
                "files": entries,
            }
            archive.writestr(
                MANIFEST_NAME,
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            )
        os.replace(temp, target)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    return {
        "archive": str(target),
        "files": len(entries),
        "totalBytes": sum(item["size"] for item in entries),
        "includeArtifacts": include_artifacts,
        "memory": memory_included,
        "createdAt": manifest["createdAt"],
    }


def _safe_archive_path(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("manifest contains an invalid file path")
    if "\\" in value or value.startswith("/"):
        raise ValueError(f"unsafe archive path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"unsafe archive path: {value!r}")
    if path.parts[0] == MANIFEST_NAME:
        raise ValueError(f"unsafe archive path: {value!r}")
    return value


def restore_data(
    archive_path: str | Path,
    target: str | Path,
    *,
    force: bool = False,
    memory_dsn: str | None = None,
) -> dict[str, Any]:
    archive_file = Path(archive_path)
    if not archive_file.is_file():
        raise ValueError(f"archive not found: {archive_path}")
    target_dir = Path(target)
    backup_dir: Path | None = None
    if target_dir.exists():
        if not target_dir.is_dir():
            raise ValueError(f"restore target is not a directory: {target}")
        if any(target_dir.iterdir()):
            if not force:
                raise ValueError(
                    "restore target is not empty; pass --force to replace it"
                )
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
            backup_dir = target_dir.with_name(
                f"{target_dir.name}.pre-restore-{stamp}"
            )
            counter = 1
            while backup_dir.exists():
                backup_dir = target_dir.with_name(
                    f"{target_dir.name}.pre-restore-{stamp}-{counter}"
                )
                counter += 1
            target_dir.rename(backup_dir)
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(prefix=".restore-", dir=str(target_dir.parent))
    )
    restored: list[str] = []
    memory_snapshot: dict[str, Any] | None = None
    try:
        with zipfile.ZipFile(archive_file, "r") as archive:
            try:
                manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
            except KeyError as exc:
                raise ValueError("archive is missing manifest.json") from exc
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("archive manifest is corrupt") from exc
            if not isinstance(manifest, dict) or manifest.get("schemaVersion") != SCHEMA_VERSION:
                raise ValueError("unsupported archive schema")
            records = manifest.get("files")
            if not isinstance(records, list):
                raise ValueError("archive manifest files must be a list")
            expected: dict[str, tuple[int, str]] = {}
            for record in records:
                if not isinstance(record, dict):
                    raise ValueError("archive manifest file entry is invalid")
                relative = _safe_archive_path(record.get("path"))
                size = record.get("size")
                digest = record.get("sha256")
                if (
                    isinstance(size, bool)
                    or not isinstance(size, int)
                    or size < 0
                    or not isinstance(digest, str)
                    or len(digest) != 64
                ):
                    raise ValueError(f"invalid manifest metadata for {relative!r}")
                if relative in expected:
                    raise ValueError(f"duplicate manifest path: {relative!r}")
                expected[relative] = (size, digest)
            infos = archive.infolist()
            names: set[str] = set()
            for info in infos:
                if info.is_dir():
                    continue
                name = info.filename
                if name == MANIFEST_NAME:
                    continue
                _safe_archive_path(name)
                if name not in expected:
                    raise ValueError(f"archive contains unlisted file: {name!r}")
                if stat.S_ISLNK((info.external_attr >> 16) & 0xFFFF):
                    raise ValueError(f"archive contains symlink: {name!r}")
                if name in names:
                    raise ValueError(f"duplicate archive entry: {name!r}")
                names.add(name)
            if _MEMORY_ENTRY in expected and not memory_dsn:
                raise ValueError(
                    "archive contains a memory snapshot; pass --memory-dsn to restore it"
                )
            missing = set(expected) - names
            if missing:
                raise ValueError(
                    "archive is missing files listed in manifest: "
                    + ", ".join(sorted(missing))
                )
            for relative in sorted(expected):
                size, expected_digest = expected[relative]
                data = archive.read(relative)
                digest = hashlib.sha256(data).hexdigest()
                if len(data) != size or digest != expected_digest:
                    raise ValueError(f"checksum mismatch for {relative!r}")
                if relative == _MEMORY_ENTRY:
                    try:
                        parsed = json.loads(data.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise ValueError("memory snapshot is corrupt") from exc
                    if not isinstance(parsed, dict):
                        raise ValueError("memory snapshot must be an object")
                    memory_snapshot = parsed
                    continue
                destination = staging / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
                restored.append(relative)
        if target_dir.exists():
            for child in target_dir.iterdir():
                if child.is_file() or child.is_symlink():
                    child.unlink()
                else:
                    shutil.rmtree(child)
            target_dir.rmdir()
        staging.rename(target_dir)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        if backup_dir is not None and not target_dir.exists():
            try:
                backup_dir.rename(target_dir)
            except OSError:
                pass
        raise
    memory_restored: dict[str, int] | None = None
    if memory_snapshot is not None:
        from .novel_app.memory.backup import restore_memory_snapshot

        memory_restored = restore_memory_snapshot(memory_dsn or "", memory_snapshot)
    return {
        "target": str(target_dir),
        "files": len(restored),
        "backup": str(backup_dir) if backup_dir is not None else None,
        "memory": memory_restored,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m bookfriend.backup",
        description="Export or restore local sessions, novels, rules and artifacts.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    export_parser = subparsers.add_parser("export")
    export_parser.add_argument("--data-dir", required=True)
    export_parser.add_argument("--output", required=True)
    export_parser.add_argument("--no-artifacts", action="store_true")
    export_parser.add_argument(
        "--memory-dsn",
        default=os.environ.get("HARNESS_MEMORY_PG_DSN", ""),
        help="optional PostgreSQL DSN to include the memory database snapshot",
    )
    restore_parser = subparsers.add_parser("restore")
    restore_parser.add_argument("archive")
    restore_parser.add_argument("--target", required=True)
    restore_parser.add_argument("--force", action="store_true")
    restore_parser.add_argument(
        "--memory-dsn",
        default=os.environ.get("HARNESS_MEMORY_PG_DSN", ""),
        help="optional PostgreSQL DSN to restore the memory database snapshot",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        if args.command == "export":
            result = export_data(
                args.data_dir,
                args.output,
                include_artifacts=not args.no_artifacts,
                memory_dsn=args.memory_dsn or None,
            )
        else:
            result = restore_data(
                args.archive,
                args.target,
                force=args.force,
                memory_dsn=args.memory_dsn or None,
            )
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        print(f"backup error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["SCHEMA_VERSION", "export_data", "main", "restore_data"]
