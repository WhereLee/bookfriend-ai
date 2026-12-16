
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class Principal:
    subject: str
    owner: bool = True
    claims: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.subject, str) or not self.subject:
            raise ValueError("principal subject must be a non-empty string")


def principal_subject(principal: str | Principal) -> str:
    return principal.subject if isinstance(principal, Principal) else principal


def principal_is_owner(principal: str | Principal) -> bool:
    if isinstance(principal, Principal):
        return principal.owner
    return principal == "owner"


__all__ = ["Principal", "principal_is_owner", "principal_subject"]
