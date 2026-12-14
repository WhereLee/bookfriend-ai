from __future__ import annotations

from bookfriend.app.compose import compose_app
from bookfriend.app.settings import load_settings


def test_compose_app_wires_components(tmp_path) -> None:
    components = compose_app(tmp_path)
    assert components.library.root == tmp_path
    assert components.harness.library is components.library
    assert components.knowledge_jobs is not None
    assert components.metrics is not None


def test_settings_read_environment(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("BOOKFRIEND_LIBRARY_ROOT", str(tmp_path))
    monkeypatch.setenv("BOOKFRIEND_CLAIM_CHECK", "on")
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", "secret-value")
    monkeypatch.setenv("BOOKFRIEND_BOOK_CACHE_SIZE", "3")
    settings = load_settings()
    assert settings.library_root == tmp_path
    assert settings.claim_check is True
    assert settings.internal_auth_secret == "secret-value"
    assert settings.book_cache_size == 3
    assert settings.max_upload_bytes == 80 * 1024 * 1024
