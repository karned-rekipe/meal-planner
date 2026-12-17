from __future__ import annotations

import pytest
import httpx
from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from uuid import UUID

from adapters.input.fastapi.dependencies import (
    require_authenticated_request,
    require_portability_request,
)
from adapters.input.fastapi.security import (
    api_documentation_kwargs,
    enforce_local_bypass_request,
    validate_security_mode,
)
from adapters.input.fastapi.surface_policy import (
    authorize_rest_request,
    load_surface_policy,
    registered_business_surface,
    validate_surface_policy,
)
from domain.models.tenant_context import TenantContext


def _request(client_host: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/v1/meal-plans/",
            "headers": [],
            "client": (client_host, 12345),
            "server": ("127.0.0.1", 8010),
            "scheme": "http",
            "query_string": b"",
        }
    )


def test_auth_bypass_fails_closed_outside_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REKIPE_AUTH_DISABLED", "true")
    monkeypatch.delenv("REKIPE_ENVIRONMENT", raising=False)

    with pytest.raises(RuntimeError, match="REKIPE_ENVIRONMENT=local"):
        validate_security_mode()


def test_local_auth_bypass_accepts_only_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REKIPE_AUTH_DISABLED", "true")
    monkeypatch.setenv("REKIPE_ENVIRONMENT", "local")

    enforce_local_bypass_request(_request("127.0.0.1"))
    with pytest.raises(HTTPException) as exc_info:
        enforce_local_bypass_request(_request("10.0.0.42"))

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail["code"] == "auth_bypass_remote_forbidden"


def test_api_documentation_is_disabled_on_shared_or_non_loopback_listener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("REKIPE_ENVIRONMENT", raising=False)
    assert api_documentation_kwargs("127.0.0.1")["openapi_url"] is None
    monkeypatch.setenv("REKIPE_ENVIRONMENT", "local")
    assert api_documentation_kwargs("0.0.0.0")["openapi_url"] is None
    assert api_documentation_kwargs("127.0.0.1") == {}


def test_every_registered_business_route_requires_authentication() -> None:
    from main import app

    business_routes = [
        route
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith(("/v1", "/admin"))
    ]

    assert business_routes
    assert all(
        any(
            dependency.call in {require_authenticated_request, require_portability_request}
            for dependency in route.dependant.dependencies
        )
        for route in business_routes
    )


def test_portability_routes_require_machine_portability_scope() -> None:
    from main import app

    portability_routes = [
        route
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith("/v1/portability/")
    ]

    assert portability_routes
    assert all(
        any(
            dependency.call is require_portability_request
            for dependency in route.dependant.dependencies
        )
        for route in portability_routes
    )


@pytest.mark.asyncio
async def test_tenant_header_without_bearer_is_rejected() -> None:
    from main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.get(
            "/v1/meal-plans/",
            headers={"X-Tenant-URI": "foyer-demo"},
        )

    assert response.status_code == 401


def _tenant_context(roles: frozenset[str]) -> TenantContext:
    return TenantContext(
        user_id="user-1",
        tenant_id=UUID("fc880718-cfc4-57e4-b7c5-2ceaad4199af"),
        membership_id=UUID("8ec10692-f31b-5aba-9771-1b9da653c33e"),
        roles=roles,
        request_id="request-1",
    )


def _routed_request(route: APIRoute, method: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": route.path,
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
            "scheme": "http",
            "query_string": b"",
            "route": route,
        }
    )


def test_rest_surface_policy_exactly_covers_registered_operations() -> None:
    from main import app

    validate_surface_policy(app)
    assert registered_business_surface(app) == set(load_surface_policy())


def test_guest_role_cannot_use_a_writer_operation() -> None:
    from main import app

    policy = next(
        item for item in load_surface_policy().values() if "guest" not in item.roles
    )
    route = next(
        candidate
        for candidate in app.routes
        if isinstance(candidate, APIRoute)
        and candidate.unique_id == policy.operation_id
        and candidate.path == policy.path
    )

    with pytest.raises(HTTPException) as exc_info:
        authorize_rest_request(
            _routed_request(route, policy.method),
            _tenant_context(frozenset({"guest"})),
        )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail["code"] == "forbidden_role"


def test_unclassified_fictitious_route_is_denied() -> None:
    async def fictitious_endpoint() -> None:
        return None

    route = APIRoute(
        "/v1/fictitious",
        fictitious_endpoint,
        methods=["GET"],
        operation_id="fictitious_operation",
    )

    with pytest.raises(HTTPException) as exc_info:
        authorize_rest_request(
            _routed_request(route, "GET"),
            _tenant_context(frozenset({"admin"})),
        )

    assert exc_info.value.status_code == 500
    assert exc_info.value.detail["code"] == "security_policy_misconfigured"
