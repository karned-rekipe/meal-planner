"""Exact deny-by-default authorization policy for the REST surface."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
import json
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute

from domain.models.tenant_context import TenantContext

_POLICY_PATH = Path(__file__).parents[3] / "security" / "surface-policy.json"
_BUSINESS_PREFIXES = ("/v1", "/admin")


@dataclass(frozen=True, slots=True)
class OperationPolicy:
    operation_id: str
    method: str
    path: str
    permission: str
    roles: frozenset[str]


class SurfacePolicyError(RuntimeError):
    """The registered business surface and its security policy diverge."""


@cache
def load_surface_policy() -> dict[tuple[str, str, str], OperationPolicy]:
    try:
        payload: dict[str, Any] = json.loads(_POLICY_PATH.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise SurfacePolicyError(f"Politique REST illisible: {_POLICY_PATH}") from exc

    if payload.get("schema_version") != 1 or payload.get("default") != "deny":
        raise SurfacePolicyError(
            "La politique REST doit être en schema v1 et default=deny"
        )

    policies: dict[tuple[str, str, str], OperationPolicy] = {}
    for raw in payload.get("operations", []):
        try:
            policy = OperationPolicy(
                operation_id=str(raw["operation_id"]),
                method=str(raw["method"]).upper(),
                path=str(raw["path"]),
                permission=str(raw["permission"]),
                roles=frozenset(str(role) for role in raw["roles"]),
            )
        except (KeyError, TypeError) as exc:
            raise SurfacePolicyError("Entrée de politique REST invalide") from exc
        key = (policy.operation_id, policy.method, policy.path)
        if key in policies:
            raise SurfacePolicyError(f"Politique REST dupliquée: {key}")
        if not policy.roles:
            raise SurfacePolicyError(f"Aucun rôle autorisé pour: {key}")
        policies[key] = policy

    if not policies:
        raise SurfacePolicyError("La politique REST ne contient aucune opération")
    return policies


def registered_business_surface(app: Any) -> set[tuple[str, str, str]]:
    return {
        (route.unique_id, method.upper(), route.path)
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith(_BUSINESS_PREFIXES)
        for method in route.methods
    }


def validate_surface_policy(app: Any) -> None:
    registered = registered_business_surface(app)
    declared = set(load_surface_policy())
    if registered == declared:
        return

    missing = sorted(registered - declared)
    stale = sorted(declared - registered)
    raise SurfacePolicyError(
        f"Surface REST non classifiée ou obsolète; missing={missing!r}; stale={stale!r}"
    )


def authorize_rest_request(
    request: Request,
    context: TenantContext,
) -> OperationPolicy:
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        raise _security_configuration_error(context.request_id)

    key = (route.unique_id, request.method.upper(), route.path)
    policy = load_surface_policy().get(key)
    if policy is None:
        raise _security_configuration_error(context.request_id)

    if context.roles.isdisjoint(policy.roles):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "forbidden_role",
                "message": "Le rôle actif n'autorise pas cette opération",
                "permission": policy.permission,
                "request_id": context.request_id,
            },
        )

    request.state.permission = policy.permission
    return policy


def _security_configuration_error(request_id: str) -> HTTPException:
    return HTTPException(
        status_code=500,
        detail={
            "code": "security_policy_misconfigured",
            "message": "L'opération demandée n'est pas classifiée",
            "request_id": request_id,
        },
    )
