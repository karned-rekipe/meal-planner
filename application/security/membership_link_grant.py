from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any
from uuid import UUID


class MembershipLinkGrantError(ValueError):
    pass


def verify_membership_link_grant(
    token: str,
    *,
    tenant_id: UUID,
    membership_id: UUID,
    secret: str | None = None,
    now: float | None = None,
) -> None:
    signing_secret = (
        secret
        if secret is not None
        else os.getenv("REKIPE_MEMBERSHIP_LINK_GRANT_SECRET") or ""
    )
    if len(signing_secret.encode()) < 32:
        raise MembershipLinkGrantError("La validation des liaisons est indisponible")
    header_part, payload_part, signature, header, payload = _decode_grant(token)
    _verify_header(header)
    _verify_signature(header_part, payload_part, signature, signing_secret)
    _verify_time_window(payload, time.time() if now is None else now)
    _verify_contract(payload)
    _verify_scope(payload, tenant_id, membership_id)


def _decode_grant(
    token: str,
) -> tuple[str, str, bytes, dict[str, Any], dict[str, Any]]:
    try:
        header_part, payload_part, signature_part = token.split(".")
        header = _decode_json(header_part)
        payload = _decode_json(payload_part)
        signature = _b64decode(signature_part)
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise MembershipLinkGrantError("Le grant de liaison est invalide") from exc
    return header_part, payload_part, signature, header, payload


def _verify_header(header: dict[str, Any]) -> None:
    if header != {"alg": "HS256", "typ": "JWT"}:
        raise MembershipLinkGrantError("L'algorithme du grant est invalide")


def _verify_signature(
    header_part: str, payload_part: str, signature: bytes, secret: str
) -> None:
    signing_input = f"{header_part}.{payload_part}".encode()
    expected_signature = hmac.new(secret.encode(), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(signature, expected_signature):
        raise MembershipLinkGrantError("La signature du grant est invalide")


def _verify_time_window(payload: dict[str, Any], current_time: float) -> None:
    issued_at = payload.get("iat")
    expires_at = payload.get("exp")
    valid_types = (
        not isinstance(issued_at, bool)
        and not isinstance(expires_at, bool)
        and isinstance(issued_at, int)
        and isinstance(expires_at, int)
    )
    if not valid_types:
        raise MembershipLinkGrantError("Le grant de liaison est expiré")
    assert isinstance(issued_at, int) and isinstance(expires_at, int)
    if issued_at > current_time + 30 or expires_at <= current_time:
        raise MembershipLinkGrantError("Le grant de liaison est expiré")
    if expires_at - issued_at > 120:
        raise MembershipLinkGrantError("Le grant de liaison est expiré")


def _verify_contract(payload: dict[str, Any]) -> None:
    valid_jti = isinstance(payload.get("jti"), str) and bool(payload["jti"])
    if not valid_jti:
        raise MembershipLinkGrantError("Le contrat du grant est invalide")
    if payload.get("iss") != "rekipe-tenant-access":
        raise MembershipLinkGrantError("Le contrat du grant est invalide")
    if payload.get("aud") != "rekipe-meal-planner":
        raise MembershipLinkGrantError("Le contrat du grant est invalide")
    if payload.get("membership_status") not in {"active", "invited"}:
        raise MembershipLinkGrantError("Le contrat du grant est invalide")


def _verify_scope(
    payload: dict[str, Any], tenant_id: UUID, membership_id: UUID
) -> None:
    if payload.get("tenant_id") != str(tenant_id):
        raise MembershipLinkGrantError("Le grant appartient à un autre tenant")
    if payload.get("membership_id") != str(membership_id):
        raise MembershipLinkGrantError("Le grant appartient à un autre membership")


def _decode_json(value: str) -> dict[str, Any]:
    decoded = json.loads(_b64decode(value))
    if not isinstance(decoded, dict):
        raise ValueError("JSON object required")
    return decoded


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
