from uuid import UUID

import pytest

from application.security.tenant_context import (
    TenantContextError,
    select_tenant_context,
)

TENANT_A = "4e58bb19-ae45-41c4-a919-bb0671806637"
TENANT_B = "92af819d-b30a-40b5-926c-c746fe2c5948"
MEMBERSHIP_A = "67857a13-35ef-4bb7-856d-b64f455ad435"
MEMBERSHIP_B = "63cb8b55-3c72-4bdb-b7bc-7b6ac8a7b49e"


def _claims(*memberships: dict) -> dict:
    return {
        "sub": "keycloak-user",
        "scope": "openid planning:read",
        "rekipe_tenants": {"schema_version": 1, "memberships": list(memberships)},
    }


def _membership(tenant_id: str, membership_id: str, roles: list[str]) -> dict:
    return {
        "tenant_id": tenant_id,
        "membership_id": membership_id,
        "roles": roles,
        "version": 1,
    }


def test_selects_the_only_membership_without_header() -> None:
    context = select_tenant_context(
        _claims(_membership(TENANT_A, MEMBERSHIP_A, ["member"])), None, "request-1"
    )
    assert context.tenant_id == UUID(TENANT_A)
    assert context.membership_id == UUID(MEMBERSHIP_A)
    assert context.roles == frozenset({"member"})
    assert context.scopes == frozenset({"openid", "planning:read"})


def test_multi_tenant_user_must_select_an_active_tenant() -> None:
    claims = _claims(
        _membership(TENANT_A, MEMBERSHIP_A, ["admin"]),
        _membership(TENANT_B, MEMBERSHIP_B, ["guest"]),
    )
    with pytest.raises(TenantContextError) as exc_info:
        select_tenant_context(claims, None, None)
    assert exc_info.value.code == "missing_active_tenant"
    assert exc_info.value.status_code == 400


def test_selects_roles_from_the_matching_membership_only() -> None:
    claims = _claims(
        _membership(TENANT_A, MEMBERSHIP_A, ["admin"]),
        _membership(TENANT_B, MEMBERSHIP_B, ["guest"]),
    )
    context = select_tenant_context(claims, TENANT_B, None)
    assert context.tenant_id == UUID(TENANT_B)
    assert context.roles == frozenset({"guest"})


def test_rejects_tenant_substitution() -> None:
    with pytest.raises(TenantContextError) as exc_info:
        select_tenant_context(
            _claims(_membership(TENANT_A, MEMBERSHIP_A, ["member"])), TENANT_B, None
        )
    assert exc_info.value.code == "invalid_tenant"
    assert exc_info.value.status_code == 403


@pytest.mark.parametrize(
    "claim",
    [
        None,
        {"schema_version": 2, "memberships": []},
        {"schema_version": 1, "memberships": []},
        {
            "schema_version": 1,
            "memberships": [_membership(TENANT_A, MEMBERSHIP_A, ["read_only"])],
        },
        {
            "schema_version": 1,
            "memberships": [
                _membership(TENANT_A, MEMBERSHIP_A, ["member"]),
                _membership(TENANT_A, MEMBERSHIP_B, ["guest"]),
            ],
        },
    ],
)
def test_rejects_invalid_or_ambiguous_membership_claim(claim: object) -> None:
    with pytest.raises(TenantContextError) as exc_info:
        select_tenant_context({"sub": "user", "rekipe_tenants": claim}, TENANT_A, None)
    assert exc_info.value.code == "invalid_token"
    assert exc_info.value.status_code == 401
