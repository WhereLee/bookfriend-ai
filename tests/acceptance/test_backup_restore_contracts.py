"""鐙珛楠屾敹锛氬浠芥仮澶嶇殑鎹熷潖 manifest / 缂洪」 / 娓呭崟涓嶄竴鑷?/ symlink 鍒嗘敮锛坱ask-12 缂哄彛 3锛夈€?
濂戠害閿氱偣锛?- docs/architecture.md 搂2锛歚python -m bookfriend.backup export|restore`锛?  `backup` 褰掓。 `schemaVersion=1`锛屼笉瀵煎嚭 `.env`/鏃犲叧鏂囦欢銆?- docs/novel.md 搂5 涓庢牴 AGENTS.md 娴嬭瘯绾緥锛氭仮澶嶅け璐ヨ繑鍥?ValueError/CLI exit 2锛?  涓嶇暀涓嬪崐鎭㈠鏂囦欢锛沗restore_data` 鍏紑琛屼负銆?
鏃㈡湁 `tests/test_backup.py` 宸茶鐩栵細璺緞绌胯秺銆佸綊妗ｅ浣欐枃浠躲€佹牎楠屽拰涓嶇銆侀潪绌虹洰鏍?锛堟棤 force锛夈€乫orce 鎴愬姛淇濈暀 backup銆丆LI 鍩烘湰璺緞锛涙湰鏂囦欢鍙ˉ鍏舵湭瑕嗙洊鐨勫紓甯稿垎鏀€?"""

from __future__ import annotations

import hashlib
import json
import stat
import warnings
import zipfile
from pathlib import Path
from typing import Any

import pytest

from bookfriend.backup import MANIFEST_NAME, main, restore_data

ABSENT = object()


def _record(path: str, data: bytes) -> dict[str, Any]:
    return {
        "path": path,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def _manifest(
    files: dict[str, bytes],
    *,
    schema_version: Any = 1,
    files_override: Any = None,
) -> dict[str, Any]:
    return {
        "schemaVersion": schema_version,
        "createdAt": "2026-01-01T00:00:00Z",
        "includeArtifacts": False,
        "files": (
            [_record(name, data) for name, data in files.items()]
            if files_override is None
            else files_override
        ),
    }


def _write_archive(
    archive_path: Path,
    *,
    files: dict[str, bytes] | None = None,
    manifest: Any = ABSENT,
    raw_manifest: bytes | None = None,
    symlink_entries: tuple[str, ...] = (),
    duplicate_entries: tuple[str, ...] = (),
    directory_entries: tuple[str, ...] = (),
) -> Path:
    files = {} if files is None else files
    with zipfile.ZipFile(archive_path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        for name in directory_entries:
            archive.writestr(name.rstrip("/") + "/", b"")
        for name in duplicate_entries:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                archive.writestr(name, b"ok")
                archive.writestr(name, b"ok")
        for name in symlink_entries:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, b"outside-target")
        if raw_manifest is not None:
            archive.writestr(MANIFEST_NAME, raw_manifest)
        elif manifest is not ABSENT:
            archive.writestr(MANIFEST_NAME, json.dumps(manifest))
    return archive_path


def _build_missing_manifest(path: Path) -> None:
    return _write_archive(path, files={"sessions/a.jsonl": b"ok"})


def _build_corrupt_manifest(path: Path) -> None:
    return _write_archive(
        path,
        files={"sessions/a.jsonl": b"ok"},
        raw_manifest=b"{this is not json",
    )


def _build_unsupported_schema(path: Path) -> None:
    files = {"sessions/a.jsonl": b"ok"}
    return _write_archive(
        path,
        files=files,
        manifest=_manifest(files, schema_version=2),
    )


def _build_files_not_list(path: Path) -> None:
    files = {"sessions/a.jsonl": b"ok"}
    return _write_archive(
        path,
        files=files,
        manifest=_manifest(files, files_override={"sessions/a.jsonl": _record("sessions/a.jsonl", b"ok")}),
    )


def _build_entry_not_object(path: Path) -> None:
    files = {"sessions/a.jsonl": b"ok"}
    return _write_archive(
        path,
        files=files,
        manifest=_manifest(files, files_override=[1]),
    )


def _build_bad_size_metadata(path: Path) -> None:
    files = {"sessions/a.jsonl": b"ok"}
    record = _record("sessions/a.jsonl", b"ok")
    record["size"] = True
    return _write_archive(
        path,
        files=files,
        manifest=_manifest(files, files_override=[record]),
    )


def _build_bad_digest_metadata(path: Path) -> None:
    files = {"sessions/a.jsonl": b"ok"}
    record = _record("sessions/a.jsonl", b"ok")
    record["sha256"] = "abc123"
    return _write_archive(
        path,
        files=files,
        manifest=_manifest(files, files_override=[record]),
    )


def _build_duplicate_manifest_path(path: Path) -> None:
    files = {"sessions/a.jsonl": b"ok"}
    record = _record("sessions/a.jsonl", b"ok")
    return _write_archive(
        path,
        files=files,
        manifest=_manifest(files, files_override=[record, dict(record)]),
    )


def _build_unsafe_manifest_path(path: Path) -> None:
    files = {"sessions/a.jsonl": b"ok"}
    record = _record("sessions\\a.jsonl", b"ok")
    return _write_archive(
        path,
        files=files,
        manifest=_manifest(files, files_override=[record]),
    )


def _build_listed_file_missing(path: Path) -> None:
    files = {"sessions/a.jsonl": b"ok"}
    extra = _record("sessions/missing.jsonl", b"gone")
    return _write_archive(
        path,
        files=files,
        manifest=_manifest(files, files_override=[*_manifest(files)["files"], extra]),
    )


def _build_directory_entry_replaces_listed_file(path: Path) -> None:
    files = {"sessions/a.jsonl": b"ok"}
    return _write_archive(
        path,
        manifest=_manifest(files),
        directory_entries=("sessions/a.jsonl",),
    )


def _build_symlink_archive(path: Path) -> None:
    return _write_archive(
        path,
        manifest=_manifest({"sessions/a.jsonl": b"outside-target"}),
        symlink_entries=("sessions/a.jsonl",),
    )


def _build_duplicate_archive_entry(path: Path) -> None:
    return _write_archive(
        path,
        manifest=_manifest({"sessions/a.jsonl": b"ok"}),
        duplicate_entries=("sessions/a.jsonl",),
    )


ARCHIVE_CASES = (
    ("missing-manifest", _build_missing_manifest, "missing manifest"),
    ("corrupt-manifest", _build_corrupt_manifest, "manifest is corrupt"),
    ("unsupported-schema", _build_unsupported_schema, "unsupported archive schema"),
    ("files-not-list", _build_files_not_list, "files must be a list"),
    ("entry-not-object", _build_entry_not_object, "entry is invalid"),
    ("bad-size-metadata", _build_bad_size_metadata, "invalid manifest metadata"),
    ("bad-digest-metadata", _build_bad_digest_metadata, "invalid manifest metadata"),
    ("duplicate-manifest-path", _build_duplicate_manifest_path, "duplicate manifest path"),
    ("unsafe-manifest-path", _build_unsafe_manifest_path, "unsafe archive path"),
    ("listed-file-missing", _build_listed_file_missing, "missing files listed in manifest"),
    (
        "directory-replaces-listed-file",
        _build_directory_entry_replaces_listed_file,
        "missing files listed in manifest",
    ),
    ("symlink-entry", _build_symlink_archive, "symlink"),
    ("duplicate-archive-entry", _build_duplicate_archive_entry, "duplicate archive entry"),
)
CASE_IDS = [case_id for case_id, _builder, _match in ARCHIVE_CASES]


@pytest.mark.parametrize("builder,match", [(b, m) for _id, b, m in ARCHIVE_CASES], ids=CASE_IDS)
def test_restore_rejects_malformed_archive_without_partial_target(
    tmp_path: Path, builder: Any, match: str
) -> None:
    archive = builder(tmp_path / "broken.zip")
    restore_root = tmp_path / "restore-root"
    restore_root.mkdir()
    target = restore_root / "restored"

    with pytest.raises(ValueError, match=match):
        restore_data(archive, target)

    assert not target.exists()
    assert list(restore_root.iterdir()) == []


def test_restore_failure_during_checksum_with_force_restores_existing_target(
    tmp_path: Path,
) -> None:
    target = tmp_path / "restore-target"
    target.mkdir()
    (target / "old.txt").write_text("old data", encoding="utf-8")
    (target / "sessions").mkdir()
    (target / "sessions" / "keep.jsonl").write_text("keep", encoding="utf-8")

    archive = tmp_path / "tampered.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("sessions/a.jsonl", b"ok")
        bundle.writestr("sessions/b.jsonl", b"tampered")
        manifest = _manifest(
            {"sessions/a.jsonl": b"ok", "sessions/b.jsonl": b"expected"}
        )
        bundle.writestr(MANIFEST_NAME, json.dumps(manifest))

    with pytest.raises(ValueError, match="checksum mismatch"):
        restore_data(archive, target, force=True)

    assert (target / "old.txt").read_text(encoding="utf-8") == "old data"
    assert (target / "sessions" / "keep.jsonl").read_text(encoding="utf-8") == "keep"
    assert not (target / "sessions" / "a.jsonl").exists()
    assert not (target / "sessions" / "b.jsonl").exists()
    assert list(tmp_path.glob(".restore-*")) == []
    assert list(tmp_path.glob("restore-target.pre-restore-*")) == []


def test_backup_cli_reports_malformed_archive_with_exit_2(
    tmp_path: Path, capsys: Any
) -> None:
    archive = tmp_path / "cli-broken.zip"
    _build_missing_manifest(archive)
    target = tmp_path / "cli-target"

    assert main(["restore", str(archive), "--target", str(target)]) == 2

    captured = capsys.readouterr()
    assert "manifest" in captured.err
    assert not target.exists()
