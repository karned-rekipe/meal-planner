import base64
import hashlib
import hmac
import json
from uuid import UUID

import pytest

from application.security.membership_link_grant import (
    MembershipLinkGrantError,
    verify_membership_link_grant,
)

TENANT_ID = UUID("fc880718-cfc4-57e4-b7c5-2ceaad4199af")
MEMBERSHIP_ID = UUID("8ec10692-f31b-5aba-9771-1b9da653c33e")
SECRET = "test-membership-link-secret-000000000000"


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _grant(*, tenant_id: UUID = TENANT_ID, membership_id: UUID = MEMBERSHIP_ID) -> str:
    header = _b64(b'{"alg":"HS256","typ":"JWT"}')
    payload = _b64(
        json.dumps(
            {
                "aud": "rekipe-meal-planner",
                "exp": 1060,
                "iat": 1000,
                "iss": "rekipe-tenant-access",
                "jti": "grant-1",
                "membership_id": str(membership_id),
                "membership_status": "active",
                "tenant_id": str(tenant_id),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{payload}"
    signature = _b64(
        hmac.new(SECRET.encode(), signing_input.encode(), hashlib.sha256).digest()
    )
    return f"{signing_input}.{signature}"


def test_membership_link_grant_accepts_exact_tenant_and_membership() -> None:
    verify_membership_link_grant(
        _grant(),
        tenant_id=TENANT_ID,
        membership_id=MEMBERSHIP_ID,
        secret=SECRET,
        now=1010,
    )


@pytest.mark.parametrize(
    ("tenant_id", "membership_id"),
    [
        (UUID("324dd3aa-995f-4e51-8255-c51bfcbfa461"), MEMBERSHIP_ID),
        (TENANT_ID, UUID("58cb4702-89bb-4860-9140-6ce42d51026f")),
    ],
)
def test_membership_link_grant_rejects_cross_tenant_or_cross_membership(
    tenant_id: UUID, membership_id: UUID
) -> None:
    with pytest.raises(MembershipLinkGrantError):
        verify_membership_link_grant(
            _grant(),
            tenant_id=tenant_id,
            membership_id=membership_id,
            secret=SECRET,
            now=1010,
        )


def test_membership_link_grant_rejects_expired_or_tampered_tokens() -> None:
    with pytest.raises(MembershipLinkGrantError):
        verify_membership_link_grant(
            _grant(),
            tenant_id=TENANT_ID,
            membership_id=MEMBERSHIP_ID,
            secret=SECRET,
            now=1061,
        )
    with pytest.raises(MembershipLinkGrantError):
        verify_membership_link_grant(
            f"{_grant()}x",
            tenant_id=TENANT_ID,
            membership_id=MEMBERSHIP_ID,
            secret=SECRET,
            now=1010,
        )
