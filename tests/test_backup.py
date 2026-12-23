from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from bookfriend.backup import MANIFEST_NAME, SCHEMA_VERSION, export_data, main, restore_data


def _sample_data(root: Path) -> None:
    files = {
        "sessions/a.jsonl": '{"type":"session/header"}\n',
        "session-index/a.json": '{"version":2}\n',
        "novel/library/book-1/book.json": '{"id":"book-1"}\n',
        "novel/library/book-1/chapters/0001.txt": "正文\n",
        "novel/rules.json": '{"schemaVersion":1,"rules":[]}\n',
        "model-selection.json": '{"provider":"p","model":"m","protocol":"chat_completions"}\n',
        "artifacts/book-1/tool-call-1.txt": "full output",
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (root / ".env").write_text("HARNESS_API_KEY=secret\n", encoding="utf-8")
    (root / "unrelated.txt").write_text("secret\n", encoding="utf-8")


def test_export_excludes_secrets_and_round_trips(tmp_path: Path) -> None:
    source = tmp_path / "data"
    _sample_data(source)
    archive = tmp_path / "backup.zip"
    result = export_data(source, archive)
    assert result["files"] == 7
    with zipfile.ZipFile(archive) as bundle:
        names = set(bundle.namelist())
        assert "sessions/a.jsonl" in names
        assert "novel/library/book-1/chapters/0001.txt" in names
        assert "artifacts/book-1/tool-call-1.txt" in names
        assert ".env" not in names and "unrelated.txt" not in names
        manifest = json.loads(bundle.read(MANIFEST_NAME))
        assert manifest["schemaVersion"] == SCHEMA_VERSION
        assert {item["path"] for item in manifest["files"]} == names - {MANIFEST_NAME}
    target = tmp_path / "restored"
    restored = restore_data(archive, target)
    assert restored["files"] == 7
    assert (target / "sessions" / "a.jsonl").read_text(encoding="utf-8") == '{"type":"session/header"}\n'
    assert (target / "novel" / "library" / "book-1" / "chapters" / "0001.txt").read_text(
        encoding="utf-8"
    ) == "正文\n"
    assert not (target / ".env").exists()
    assert not (target / "unrelated.txt").exists()

    no_artifacts = tmp_path / "no-artifacts.zip"
    export_data(source, no_artifacts, include_artifacts=False)
    with zipfile.ZipFile(no_artifacts) as bundle:
        assert not any(name.startswith("artifacts/") for name in bundle.namelist())


def test_restore_requires_empty_target_and_force_keeps_backup(tmp_path: Path) -> None:
    source = tmp_path / "data"
    _sample_data(source)
    archive = tmp_path / "backup.zip"
    export_data(source, archive)
    target = tmp_path / "restore-target"
    target.mkdir()
    (target / "old.txt").write_text("old", encoding="utf-8")
    with pytest.raises(ValueError, match="not empty"):
        restore_data(archive, target)
    assert (target / "old.txt").read_text(encoding="utf-8") == "old"
    result = restore_data(archive, target, force=True)
    assert result["backup"] is not None
    backup = Path(result["backup"])
    assert (backup / "old.txt").read_text(encoding="utf-8") == "old"
    assert (target / "sessions" / "a.jsonl").is_file()
    assert not (target / "old.txt").exists()


def _write_manifest(archive: zipfile.ZipFile, files: dict[str, bytes]) -> None:
    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "createdAt": "2026-01-01T00:00:00Z",
        "includeArtifacts": False,
        "files": [
            {
                "path": name,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            for name, data in files.items()
        ],
    }
    archive.writestr(MANIFEST_NAME, json.dumps(manifest))


def test_restore_rejects_path_traversal_extra_files_and_hash_mismatch(tmp_path: Path) -> None:
    with zipfile.ZipFile(tmp_path / "escape.zip", "w") as archive:
        _write_manifest(archive, {"../escape.txt": b"x"})
        archive.writestr("../escape.txt", b"x")
    with pytest.raises(ValueError, match="unsafe archive path"):
        restore_data(tmp_path / "escape.zip", tmp_path / "out1")
    assert not (tmp_path / "escape.txt").exists()

    with zipfile.ZipFile(tmp_path / "extra.zip", "w") as archive:
        _write_manifest(archive, {"sessions/a.jsonl": b"ok"})
        archive.writestr("sessions/a.jsonl", b"ok")
        archive.writestr("sessions/b.jsonl", b"extra")
    with pytest.raises(ValueError, match="unlisted"):
        restore_data(tmp_path / "extra.zip", tmp_path / "out2")

    with zipfile.ZipFile(tmp_path / "tampered.zip", "w") as archive:
        _write_manifest(archive, {"sessions/a.jsonl": b"ok"})
        archive.writestr("sessions/a.jsonl", b"bad")
    with pytest.raises(ValueError, match="checksum mismatch"):
        restore_data(tmp_path / "tampered.zip", tmp_path / "out3")
    assert not (tmp_path / "out3" / "sessions" / "a.jsonl").exists()


def test_export_rejects_output_inside_data_dir_and_cli_commands(tmp_path: Path, capsys) -> None:
    source = tmp_path / "data"
    _sample_data(source)
    with pytest.raises(ValueError, match="outside the data dir"):
        export_data(source, source / "backup.zip")
    archive = tmp_path / "cli.zip"
    assert main(["export", "--data-dir", str(source), "--output", str(archive), "--no-artifacts"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["files"] == 6
    target = tmp_path / "cli-restore"
    assert main(["restore", str(archive), "--target", str(target)]) == 0
    assert (target / "novel" / "rules.json").is_file()
    assert main(["restore", str(tmp_path / "missing.zip"), "--target", str(target)]) == 2
