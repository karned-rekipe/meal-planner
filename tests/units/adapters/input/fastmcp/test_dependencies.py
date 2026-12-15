from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest

from adapters.input.fastmcp.authorization import ADMIN_SCOPE, READ_SCOPE, WRITE_SCOPE
from adapters.input.fastmcp.dependencies import (
    _logical_tenant_context,
    _pin_session,
    inject_tenant_uri,
    require_admin_mcp,
    require_auth_mcp,
)
from arclith.domain.models.tenant import (
    AdapterTenantCoords,
    TenantContext as StorageContext,
)
from domain.models.tenant_context import TenantContext

TENANT_A = "fc880718-cfc4-57e4-b7c5-2ceaad4199af"
TENANT_B = "3d69df0c-52c0-5ef5-aed7-aebc9773da9f"
MEMBERSHIP_A = "8ec10692-f31b-5aba-9771-1b9da653c33e"
MEMBERSHIP_B = "e212d9b8-d4d6-5ec0-b293-d589e18b313a"


def _claims(
    *, role: str = "member", scopes: str = f"{READ_SCOPE} {WRITE_SCOPE}"
) -> dict:
    return {
        "sub": "user-1",
        "scope": scopes,
        "rekipe_tenants": {
            "schema_version": 1,
            "memberships": [
                {
                    "tenant_id": TENANT_A,
                    "membership_id": MEMBERSHIP_A,
                    "roles": [role],
                    "version": 1,
                }
            ],
        },
    }


def _context() -> SimpleNamespace:
    return SimpleNamespace()


async def _select(claims: dict) -> TenantContext:
    with (
        patch(
            "adapters.input.fastmcp.dependencies._extract_headers",
            return_value={"x-rekipe-tenant-id": TENANT_A},
        ),
        patch(
            "adapters.input.fastmcp.dependencies.get_access_token",
            return_value=SimpleNamespace(claims=claims),
        ),
        patch("adapters.input.fastmcp.dependencies._pin_session", new=AsyncMock()),
    ):
        return await _logical_tenant_context(_context())  # type: ignore[arg-type]


async def test_mcp_requires_a_request_context() -> None:
    with pytest.raises(PermissionError, match="authentication_required"):
        await inject_tenant_uri(None)


async def test_mcp_selects_membership_and_scopes_from_token() -> None:
    context = await _select(_claims())

    assert context.tenant_id == UUID(TENANT_A)
    assert context.membership_id == UUID(MEMBERSHIP_A)
    assert context.roles == frozenset({"member"})
    assert context.scopes == frozenset({READ_SCOPE, WRITE_SCOPE})


async def test_writer_guard_rejects_guest_even_with_write_scope() -> None:
    context = await _select(_claims(role="guest"))
    with (
        patch(
            "adapters.input.fastmcp.dependencies._logical_tenant_context",
            new=AsyncMock(return_value=context),
        ),
        pytest.raises(PermissionError, match="forbidden_role"),
    ):
        await require_auth_mcp(_context())  # type: ignore[arg-type]


async def test_writer_guard_rejects_missing_scope() -> None:
    context = await _select(_claims(scopes=READ_SCOPE))
    with (
        patch(
            "adapters.input.fastmcp.dependencies._logical_tenant_context",
            new=AsyncMock(return_value=context),
        ),
        pytest.raises(PermissionError, match="insufficient_scope"),
    ):
        await require_auth_mcp(_context())  # type: ignore[arg-type]


async def test_admin_guard_requires_admin_role_and_scope() -> None:
    context = await _select(
        _claims(role="admin", scopes=f"{READ_SCOPE} {WRITE_SCOPE} {ADMIN_SCOPE}")
    )
    with patch(
        "adapters.input.fastmcp.dependencies._logical_tenant_context",
        new=AsyncMock(return_value=context),
    ):
        assert await require_admin_mcp(_context()) == context  # type: ignore[arg-type]


async def test_mcp_resolves_the_meal_planner_database_after_validation() -> None:
    logical = await _select(_claims())
    resolved = StorageContext(
        adapters={
            "mongodb": AdapterTenantCoords(
                params={"db_name": "recipe", "meal_planner_db_name": "meal-planner"}
            )
        }
    )
    resolver = SimpleNamespace(resolve=AsyncMock(return_value=resolved))
    with (
        patch(
            "adapters.input.fastmcp.dependencies._logical_tenant_context",
            new=AsyncMock(return_value=logical),
        ),
        patch(
            "adapters.input.fastmcp.dependencies._get_header_tenant_resolver",
            return_value=resolver,
        ),
        patch("arclith.adapters.context.set_tenant_context") as set_storage,
        patch("adapters.input.fastmcp.dependencies.set_current_tenant_context"),
    ):
        await inject_tenant_uri(_context())  # type: ignore[arg-type]

    resolver.resolve.assert_awaited_once_with(TENANT_A)
    stored = set_storage.call_args.args[0]
    assert stored.get("mongodb").get("db_name") == "meal-planner"


async def test_mcp_session_cannot_switch_tenant() -> None:
    context = await _select(_claims())
    ctx = SimpleNamespace(
        get_state=AsyncMock(
            return_value={
                "user_id": "user-1",
                "tenant_id": TENANT_B,
                "membership_id": MEMBERSHIP_B,
            }
        ),
        set_state=AsyncMock(),
    )
    with pytest.raises(PermissionError, match="cross_tenant_session_forbidden"):
        await _pin_session(ctx, context)  # type: ignore[arg-type]
