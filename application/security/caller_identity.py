"""Authenticated caller propagated to downstream MCP services."""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class CallerIdentity:
    authorization: str | None
    tenant_id: str
    request_id: str


_current: ContextVar[CallerIdentity | None] = ContextVar(
    "meal_planner_caller_identity",
    default=None,
)


def set_current_caller_identity(
    identity: CallerIdentity,
) -> Token[CallerIdentity | None]:
    return _current.set(identity)


def reset_current_caller_identity(token: Token[CallerIdentity | None]) -> None:
    _current.reset(token)


def downstream_headers() -> dict[str, str]:
    identity = _current.get()
    if identity is None:
        raise RuntimeError("Contexte appelant absent pour l'appel inter-service")
    headers = {
        "X-Rekipe-Tenant-Id": identity.tenant_id,
        "X-Request-Id": identity.request_id,
    }
    if identity.authorization:
        headers["Authorization"] = identity.authorization
    return headers
