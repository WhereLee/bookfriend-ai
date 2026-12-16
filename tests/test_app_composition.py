from __future__ import annotations

from bookfriend.app.compose import compose_app
from bookfriend.app.settings import load_settings
from bookfriend.quota import QuotaClient, reset_warnings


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


def test_compose_app_wires_quota_from_env(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("BOOKFRIEND_QUOTA_ENABLED", "on")
    monkeypatch.setenv("BOOKFRIEND_CORE_BASE_URL", "http://core:8081")
    monkeypatch.setenv("BOOKFRIEND_INTERNAL_AUTH_SECRET", "compose-secret")
    reset_warnings()
    components = compose_app(tmp_path)
    assert isinstance(components.quota, QuotaClient)
    assert components.harness.quota is components.quota
    assert components.quota.config.base_url == "http://core:8081"
    assert components.quota.config.require_context is True


def test_compose_app_leaves_quota_disabled_without_env(
    monkeypatch, tmp_path
) -> None:
    for name in (
        "BOOKFRIEND_QUOTA_ENABLED",
        "BOOKFRIEND_CORE_BASE_URL",
        "BOOKFRIEND_INTERNAL_AUTH_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)
    components = compose_app(tmp_path)
    assert components.quota is None
    assert components.harness.quota is None
