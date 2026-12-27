from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any, Mapping

from ..harness.llm import (
    Route,
    RoutePlan,
)
from ..harness.llm.protocols import (
    normalize_protocol,
    protocol_route_id,
)
from ..harness.session import (
    SessionHeader,
)
from .config import (
    EffectiveModelProfile,
    ModelEndpoint,
)
from .errors import (
    LocalError,
    LocalValidationError,
    ModelNotConfiguredError,
)
from .features import SessionPolicy

from .runtime_support import (
    _ModelRouteChoice,
)
from .session_runtime import SessionSlot as _SessionState

log = logging.getLogger(__name__)


class RuntimeRoutingMixin:
    def _build_model_choices(self) -> list[_ModelRouteChoice]:
        if self._base_route_plan is None:
            return []
        endpoints = list(self.settings.configured_endpoints())
        routes = list(self._base_route_plan.routes)
        choices: list[_ModelRouteChoice] = []
        used: set[int] = set()
        for index, endpoint in enumerate(endpoints):
            try:
                route_id = protocol_route_id(
                    endpoint.provider, normalize_protocol(endpoint.protocol)
                )
            except ValueError:
                route_id = endpoint.provider
            match: Route | None = None
            for provider in (route_id, endpoint.provider):
                for route in routes:
                    if (
                        id(route) not in used
                        and route.provider == provider
                        and route.model == endpoint.model
                    ):
                        match = route
                        break
                if match is not None:
                    break
            if (
                match is None
                and index < len(routes)
                and id(routes[index]) not in used
                and routes[index].model == endpoint.model
            ):
                match = routes[index]
            if match is not None:
                used.add(id(match))
                choices.append(_ModelRouteChoice(endpoint=endpoint, route=match))
        return choices

    def _route_plan_for_choice(self, index: int) -> RoutePlan:
        assert self._base_route_plan is not None
        selected = self._model_choices[index].route
        key = (selected.provider, selected.model)
        routes = [selected] + [
            route
            for route in self._base_route_plan.routes
            if (route.provider, route.model) != key
        ]
        return RoutePlan(
            routes=tuple(routes),
            allow_fallback_codes=self._base_route_plan.allow_fallback_codes,
        )

    def _match_model_choice(
        self,
        provider: str,
        model: str,
        protocol: str | None,
    ) -> int | None:
        normalized: str | None = None
        if protocol is not None:
            try:
                normalized = normalize_protocol(protocol)
            except ValueError:
                return None
        for index, choice in enumerate(self._model_choices):
            endpoint = choice.endpoint
            if endpoint.provider != provider or endpoint.model != model:
                continue
            if normalized is not None:
                try:
                    if normalize_protocol(endpoint.protocol) != normalized:
                        continue
                except ValueError:
                    return None
            return index
        return None

    def _model_selection_path(self) -> Path:
        return self._data_dir / "model-selection.json"

    @property
    def model_selection_warning(self) -> dict[str, Any] | None:
        if self._model_selection_warning is None:
            return None
        return dict(self._model_selection_warning)

    def _ignore_model_selection(self, error: BaseException | None) -> None:
        if error is not None:
            log.warning(
                "saved model selection is unreadable or invalid; using default primary route",
                exc_info=(type(error), error, error.__traceback__),
            )
        else:
            log.warning(
                "saved model selection does not match a configured route; using default primary route"
            )
        self._active_model_index = 0
        if self._base_route_plan is not None:
            self.route_plan = self._base_route_plan
        self._model_selection_warning = {
            "code": "MODEL_SELECTION_IGNORED",
            "message": "保存的模型选择不可用，已恢复默认模型；可在模型选择器中重新选择。",
        }

    def _load_model_selection(self) -> None:
        self._model_selection_warning = None
        path = self._model_selection_path()
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError) as exc:
            self._ignore_model_selection(exc)
            return
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            self._ignore_model_selection(exc)
            return
        if not isinstance(payload, dict):
            self._ignore_model_selection(None)
            return
        provider = payload.get("provider")
        model = payload.get("model")
        protocol = payload.get("protocol")
        if not all(
            isinstance(value, str) and value
            for value in (provider, model, protocol)
        ):
            self._ignore_model_selection(None)
            return
        index = self._match_model_choice(provider, model, protocol)
        if index is None:
            self._ignore_model_selection(None)
            return
        self._active_model_index = index
        self.route_plan = self._route_plan_for_choice(index)

    def _persist_model_selection(self, endpoint: ModelEndpoint) -> None:
        target = self._model_selection_path()
        temp = target.with_name(
            f".{target.name}.{uuid.uuid4().hex[:8]}.tmp"
        )
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            temp.write_text(
                json.dumps(
                    {
                        "provider": endpoint.provider,
                        "model": endpoint.model,
                        "protocol": endpoint.protocol,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            os.replace(temp, target)
        except OSError as exc:
            log.warning("failed to persist model selection", exc_info=True)
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                log.warning("failed to clean temporary model selection file", exc_info=True)
            raise LocalError(
                "模型选择保存失败，请检查本地存储后重试。",
                code="MODEL_SELECTION_PERSIST_FAILED",
            ) from exc

    def select_model(
        self,
        provider: str,
        model: str,
        protocol: str | None = None,
    ) -> ModelEndpoint:
        with self._lifecycle:
            if not self.model_configured or not self._model_choices:
                raise ModelNotConfiguredError("model is not configured")
            target_index = self._match_model_choice(provider, model, protocol)
            if target_index is None:
                label = f"{provider}/{model}"
                if protocol:
                    label += f" ({protocol})"
                log.warning("rejected model route switch: %s is not configured", label)
                raise LocalValidationError(
                    f"model route is not configured: {label}"
                )
            if (
                target_index == self._active_model_index
                and self._model_selection_warning is None
            ):
                return self._model_choices[target_index].endpoint
            new_plan = self._route_plan_for_choice(target_index)
            endpoint = self._model_choices[target_index].endpoint
            self._persist_model_selection(endpoint)
            if self.subagents is not None:
                self.subagents.set_route_plan(new_plan)
            with self._lock:
                self._active_model_index = target_index
                self.route_plan = new_plan
                self._model_selection_warning = None
                for state in self._states.values():
                    self._sync_state_route(state, new_plan)
            log.info("switched active model route to %s", endpoint.describe())
            return endpoint

    def _sync_state_route(
        self,
        state: _SessionState,
        route_plan: RoutePlan,
    ) -> None:
        agent = state.agent
        if agent is None or agent.busy:
            return
        if state.route_plan is route_plan and agent.options.route_plan is route_plan:
            return
        if agent.options.route_plan is not route_plan:
            agent.set_route_plan(route_plan)
        if state.loop is not None:
            state.loop.compaction = (
                self._compaction(
                    route_plan.routes[0],
                    state.meter,
                    route_plan=route_plan,
                )
                if state.meter is not None
                else None
            )
        state.route_plan = route_plan
        state.context_key = None
        state.view_seq = -1

    @property
    def active_endpoint(self) -> ModelEndpoint:
        if self._model_choices:
            return self._model_choices[self._active_model_index].endpoint
        return self.settings.primary

    @property
    def context_window(self) -> int | None:
        if self._effective is not None:
            return self._effective.context_window
        return self.settings.primary.context_window

    @property
    def effective_profile(self) -> EffectiveModelProfile | None:
        return self._effective

    @property
    def web_approvals(self) -> bool:
        return self._approval is self.approval_broker

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def session_policy(self) -> SessionPolicy | None:
        return self._session_policy

    def _policy_view_fields(self, header: SessionHeader) -> dict[str, Any]:
        if self._session_policy is None:
            return {}
        fields = self._session_policy.view_fields(header)
        if not isinstance(fields, Mapping):
            raise TypeError("session policy view_fields must return a mapping")
        return dict(fields)

    def circuit_metrics(self) -> dict[str, Any]:
        return {
            "providers": self.circuit_breaker.snapshot(),
            "counters": self.circuit_breaker.counters(),
            "config": {
                "enabled": self.circuit_breaker.config.enabled,
                "failureThreshold": self.circuit_breaker.config.failure_threshold,
                "cooldownS": self.circuit_breaker.config.cooldown_s,
            },
        }

    def instructions_info(self) -> dict[str, Any]:
        return {
            "files": list(self.settings.instructions_loaded),
            "chars": len(self.settings.instructions),
            "maxBytes": self.settings.instructions_max_bytes,
        }

