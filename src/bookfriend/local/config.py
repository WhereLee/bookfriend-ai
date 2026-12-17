from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful assistant running in a local single-user harness. "
    "Use available tools when they help answer the user. When working with "
    "long documents, read or search only what is needed, keep track of where "
    "facts come from, and say clearly what has been verified. If information "
    "is missing, say so instead of guessing."
)

_ROOT = Path(__file__).resolve().parents[3]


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


def load_env(cwd: Path | None = None) -> None:
    base = Path.cwd() if cwd is None else Path(cwd)
    _load_dotenv(base / ".env")
    _load_dotenv(_ROOT / ".env")


def _text(
    env: Mapping[str, str], name: str, default: str = ""
) -> str:
    raw = env.get(name)
    if raw is None:
        return default
    value = str(raw).strip()
    return value if value else default


def _int(
    env: Mapping[str, str], name: str, default: int, *, minimum: int = 1
) -> int:
    raw = _text(env, name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def _float(
    env: Mapping[str, str], name: str, default: float, *, minimum: float = 0.0
) -> float:
    raw = _text(env, name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def _optional_positive_float(
    env: Mapping[str, str], name: str
) -> float | None:
    raw = _text(env, name)
    if not raw or raw.lower() in {"off", "none", "0", "false", "no"}:
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _optional_positive_int(
    env: Mapping[str, str], name: str
) -> int | None:
    raw = _text(env, name)
    if not raw or raw.lower() in {"off", "none", "0", "false", "no"}:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _bool(
    env: Mapping[str, str], name: str, default: bool
) -> bool:
    raw = _text(env, name)
    if not raw:
        return default
    lowered = raw.lower()
    if lowered in {"1", "on", "true", "yes", "enabled"}:
        return True
    if lowered in {"0", "off", "false", "no", "disabled"}:
        return False
    raise ValueError(f"{name} must be on/off or true/false, got {raw!r}")


def _headers(env: Mapping[str, str]) -> dict[str, str]:
    raw = _text(env, "HARNESS_HEADERS")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("HARNESS_HEADERS must be a JSON object") from exc
    if not isinstance(value, dict):
        raise ValueError("HARNESS_HEADERS must be a JSON object")
    return {str(key): str(item) for key, item in value.items()}


@dataclass(frozen=True)
class ModelEndpoint:
    provider: str = "deepseek"
    model: str = "deepseek-chat"
    protocol: str = "chat_completions"
    base_url: str = ""
    api_key: str = field(default="", repr=False)
    headers: Mapping[str, str] = field(default_factory=dict)
    context_window: int = 128_000
    max_output_tokens: int = 8_192
    request_timeout_s: float = 120.0
    stream_idle_timeout_s: float = 360.0
    max_retries: int = 5
    timeout_max_retries: int = 1

    def __post_init__(self) -> None:
        if not self.provider:
            raise ValueError("provider must not be empty")
        if not self.model:
            raise ValueError("model must not be empty")
        if not self.protocol:
            raise ValueError("protocol must not be empty")
        if self.context_window <= 0:
            raise ValueError("context_window must be positive")
        if self.max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")
        if self.request_timeout_s <= 0 or self.stream_idle_timeout_s <= 0:
            raise ValueError("timeouts must be positive")
        if self.max_retries < 0 or self.timeout_max_retries < 0:
            raise ValueError("retry counts must be non-negative")
        object.__setattr__(self, "headers", dict(self.headers))

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)


@dataclass(frozen=True)
class LocalSettings:
    data_dir: Path = Path("data")
    host: str = "127.0.0.1"
    port: int = 8000
    primary: ModelEndpoint = field(default_factory=ModelEndpoint)
    fallback: ModelEndpoint | None = None
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    temperature: float | None = None
    turn_time_budget_s: float | None = None
    max_steps: int | None = None
    max_tool_calls: int | None = None
    compact_enabled: bool = True
    compact_threshold_ratio: float = 0.8
    compact_headroom_tokens: int = 65_536
    compact_retain_ratio: float = 0.16
    compact_retain_tokens: int | None = None
    compact_summary_max_tokens: int = 2048

    def __post_init__(self) -> None:
        if not 0 < self.compact_threshold_ratio < 1:
            raise ValueError("compact_threshold_ratio must be in (0, 1)")
        if not 0 <= self.compact_retain_ratio < 1:
            raise ValueError("compact_retain_ratio must be in [0, 1)")
        if self.compact_headroom_tokens < 0:
            raise ValueError("compact_headroom_tokens must be non-negative")
        if self.compact_retain_tokens is not None and self.compact_retain_tokens <= 0:
            raise ValueError("compact_retain_tokens must be positive")
        if self.compact_summary_max_tokens <= 0:
            raise ValueError("compact_summary_max_tokens must be positive")
        if self.port <= 0 or self.port > 65535:
            raise ValueError("port must be in 1..65535")

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None
    ) -> "LocalSettings":
        if env is None:
            load_env()
            env = os.environ
        primary = _primary_from_env(env)
        fallback = _fallback_from_env(env)
        return cls(
            data_dir=Path(_text(env, "HARNESS_DATA_DIR", "data")),
            host=_text(env, "HARNESS_HOST", "127.0.0.1"),
            port=_int(env, "HARNESS_PORT", 8000),
            primary=primary,
            fallback=fallback,
            system_prompt=_text(
                env, "HARNESS_SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT
            ),
            temperature=(
                _float(env, "HARNESS_TEMPERATURE", 0.0)
                if _text(env, "HARNESS_TEMPERATURE")
                else None
            ),
            turn_time_budget_s=_optional_positive_float(
                env, "HARNESS_TURN_TIME_BUDGET_S"
            ),
            max_steps=_optional_positive_int(env, "HARNESS_MAX_STEPS"),
            max_tool_calls=_optional_positive_int(
                env, "HARNESS_MAX_TOOL_CALLS"
            ),
            compact_enabled=_bool(env, "HARNESS_COMPACT_ENABLED", True),
            compact_threshold_ratio=_float(
                env, "HARNESS_COMPACT_THRESHOLD_RATIO", 0.8, minimum=0.01
            ),
            compact_headroom_tokens=_int(
                env, "HARNESS_COMPACT_HEADROOM_TOKENS", 65_536, minimum=0
            ),
            compact_retain_ratio=_float(
                env, "HARNESS_COMPACT_RETAIN_RATIO", 0.16, minimum=0.0
            ),
            compact_retain_tokens=_optional_positive_int(
                env, "HARNESS_COMPACT_RETAIN_TOKENS"
            ),
            compact_summary_max_tokens=_int(
                env, "HARNESS_COMPACT_SUMMARY_MAX_TOKENS", 2048
            ),
        )

    @property
    def model_configured(self) -> bool:
        return self.primary.configured


def _provider_defaults(provider: str) -> tuple[str, str, str, str]:
    if provider == "deepseek":
        return (
            "https://api.deepseek.com",
            "deepseek-chat",
            "DEEPSEEK_API_KEY",
            "DEEPSEEK_BASE_URL",
        )
    if provider == "mimo":
        return (
            "https://api.xiaomimimo.com/v1",
            "mimo-v2.6-flash",
            "MIMO_API_KEY",
            "MIMO_BASE_URL",
        )
    return "", "default", "", ""


def _endpoint_from_env(
    env: Mapping[str, str],
    *,
    prefix: str = "HARNESS_",
    default_provider: str = "deepseek",
) -> ModelEndpoint:
    provider = _text(env, f"{prefix}PROVIDER") or default_provider
    base_default, model_default, key_fallback, base_fallback = _provider_defaults(
        provider
    )
    base_url = (
        _text(env, f"{prefix}BASE_URL")
        or (_text(env, base_fallback) if base_fallback else "")
        or base_default
    )
    api_key = _text(env, f"{prefix}API_KEY") or (
        _text(env, key_fallback) if key_fallback else ""
    )
    model = _text(env, f"{prefix}MODEL") or model_default
    protocol = _text(env, f"{prefix}PROTOCOL") or _text(
        env, "HARNESS_PROTOCOL", "chat_completions"
    )
    headers = _headers(env) if prefix == "HARNESS_" else {}
    if provider == "mimo" and "api-key" not in headers:
        headers = {**headers, "api-key": api_key}
    return ModelEndpoint(
        provider=provider,
        model=model,
        protocol=protocol,
        base_url=base_url,
        api_key=api_key,
        headers=headers,
        context_window=_int(env, f"{prefix}CONTEXT_WINDOW", 128_000),
        max_output_tokens=_int(env, f"{prefix}MAX_OUTPUT_TOKENS", 8_192),
        request_timeout_s=_float(
            env, f"{prefix}REQUEST_TIMEOUT_S", 120.0, minimum=0.1
        ),
        stream_idle_timeout_s=_float(
            env, f"{prefix}STREAM_IDLE_TIMEOUT_S", 360.0, minimum=0.1
        ),
        max_retries=_int(env, f"{prefix}MAX_RETRIES", 5, minimum=0),
        timeout_max_retries=_int(
            env, f"{prefix}TIMEOUT_MAX_RETRIES", 1, minimum=0
        ),
    )


def _primary_from_env(env: Mapping[str, str]) -> ModelEndpoint:
    return _endpoint_from_env(env)


def _fallback_from_env(env: Mapping[str, str]) -> ModelEndpoint | None:
    if not (
        _text(env, "HARNESS_FALLBACK_PROVIDER")
        or _text(env, "HARNESS_FALLBACK_MODEL")
    ):
        return None
    return _endpoint_from_env(
        env, prefix="HARNESS_FALLBACK_", default_provider="deepseek"
    )


__all__ = [
    "DEFAULT_SYSTEM_PROMPT",
    "LocalSettings",
    "ModelEndpoint",
    "load_env",
]
