from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _resolve_project_root(module_file: Path) -> Path:

    resolved = module_file.resolve()
    for parent in resolved.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    parents = resolved.parents
    return parents[1] if len(parents) > 1 else resolved.parent


PROJECT_ROOT = _resolve_project_root(Path(__file__))


def _dotenv_value(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        quote = value[0]
        inner = value[1:-1]
        if quote == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner
    return value


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), _dotenv_value(value))


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def load_env() -> None:
    _load_dotenv(Path.cwd() / ".env")
    _load_dotenv(PROJECT_ROOT / ".env")
    _load_dotenv(Path.cwd() / ".env.deepseek")
    _load_dotenv(PROJECT_ROOT / ".env.deepseek")


@dataclass(frozen=True)
class ProviderConfig:
    name: str
    api_key: str
    base_url: str
    timeout: float
    max_retries: int
    max_output_tokens: int
    stream_timeout: float = 0.0
    protocols: tuple[str, ...] = ("chat_completions", "responses")


@dataclass(frozen=True)
class ModelSpec:
    alias: str
    provider: str
    model: str
    supports_web_search: bool = True
    display_name: str = ""


MODELS: dict[str, ModelSpec] = {
    "mimo-flash": ModelSpec(
        "mimo-flash", "mimo", "mimo-v2.6-flash", display_name="MiMo Flash"
    ),
    "mimo-pro": ModelSpec(
        "mimo-pro", "mimo", "mimo-v2.6-pro", display_name="MiMo Pro"
    ),
    "deepseek-flash": ModelSpec(
        "deepseek-flash", "deepseek", "deepseek-flash", display_name="DeepSeek Flash"
    ),
    "deepseek-pro": ModelSpec(
        "deepseek-pro", "deepseek", "deepseek-v4-pro", display_name="DeepSeek Pro"
    ),
}

PROVIDER_PROTOCOLS: dict[str, tuple[str, ...]] = {
    "mimo": ("chat_completions", "responses"),
    "deepseek": ("chat_completions", "responses"),
}


def _stream_timeout(env_name: str, timeout: float) -> float:
    value = _env_float(env_name, 0.0)
    if value > 0:
        return value
    return timeout * 3.0


def get_provider_config(provider: str) -> ProviderConfig:
    load_env()
    if provider == "mimo":
        timeout = _env_float("MIMO_TIMEOUT", 120.0)
        return ProviderConfig(
            name="mimo",
            api_key=os.environ.get("MIMO_API_KEY", ""),
            base_url=os.environ.get(
                "MIMO_BASE_URL", "https://api.xiaomimimo.com/v1"
            ).rstrip("/"),
            timeout=timeout,
            max_retries=_env_int("MIMO_MAX_RETRIES", 10),
            max_output_tokens=_env_int("MIMO_MAX_OUTPUT_TOKENS", 65536),
            stream_timeout=_stream_timeout("MIMO_STREAM_TIMEOUT", timeout),
            protocols=PROVIDER_PROTOCOLS["mimo"],
        )
    if provider == "deepseek":
        timeout = _env_float("DEEPSEEK_TIMEOUT", 120.0)
        return ProviderConfig(
            name="deepseek",
            api_key=os.environ.get("DEEPSEEK_API_KEY", ""),
            base_url=os.environ.get(
                "DEEPSEEK_BASE_URL", "https://api.deepseek.com"
            ).rstrip("/"),
            timeout=timeout,
            max_retries=_env_int("DEEPSEEK_MAX_RETRIES", 10),
            max_output_tokens=_env_int("DEEPSEEK_MAX_OUTPUT_TOKENS", 65536),
            stream_timeout=_stream_timeout("DEEPSEEK_STREAM_TIMEOUT", timeout),
            protocols=PROVIDER_PROTOCOLS["deepseek"],
        )
    raise ValueError(f"未知 provider：{provider}")


def get_model(alias: str) -> ModelSpec:
    try:
        return MODELS[alias]
    except KeyError as exc:
        raise ValueError(f"未知模型别名：{alias}") from exc
