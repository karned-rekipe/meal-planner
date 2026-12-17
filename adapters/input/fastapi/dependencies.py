from __future__ import annotations

from collections.abc import AsyncIterator
from functools import cache
import os
from pathlib import Path
from typing import Annotated, Any, Callable, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from adapters.input.fastapi.security import (
    auth_bypass_enabled,
    enforce_local_bypass_request,
)
from adapters.input.fastapi.surface_policy import authorize_rest_request
from application.security.caller_identity import (
    CallerIdentity,
    reset_current_caller_identity,
    set_current_caller_identity,
)
from application.security.tenant_context import (
    TenantContextError,
    build_local_tenant_context,
    select_tenant_context,
)
from arclith.domain.models.tenant import (
    AdapterTenantCoords,
    TenantContext as AdapterTenantContext,
)
from arclith.infrastructure.config import load_config_dir
from domain.models.tenant_context import TenantContext
from infrastructure.tenant_context import (
    reset_current_tenant_context,
    set_current_tenant_context,
)
from infrastructure.vault_token import refresh_vault_token_from_file

_CONFIG_PATH = Path(__file__).parent.parent.parent.parent / "config"
_http_bearer = HTTPBearer(auto_error=False)


def _is_auth_disabled() -> bool:
    return auth_bypass_enabled()


@cache
def _get_config():
    return load_config_dir(_CONFIG_PATH)


@cache
def _get_header_tenant_resolver():
    from arclith.adapters.output.memory.cache_adapter import MemoryCacheAdapter
    from arclith.adapters.output.vault.tenant_adapter import VaultTenantResolver

    config = _get_config()
    if config.tenant is None:
        raise RuntimeError("config.tenant requis en mode multitenant")
    return VaultTenantResolver(
        "mongodb",
        config.tenant.vault_addr,
        config.tenant.vault_mount,
        config.tenant.vault_path_prefix,
        MemoryCacheAdapter(),
        config.cache.tenant_uri_ttl,
    )


def _meal_planner_storage_context(
    context: AdapterTenantContext,
) -> AdapterTenantContext:
    mongo = context.get("mongodb")
    if mongo is None:
        return context
    meal_planner_db_name = mongo.get("meal_planner_db_name")
    if not meal_planner_db_name:
        return context
    params = dict(mongo.params)
    params["db_name"] = meal_planner_db_name
    adapters = dict(context.adapters)
    adapters["mongodb"] = AdapterTenantCoords(params=params)
    return AdapterTenantContext(adapters=adapters)


async def _inject_from_tenant_id(tenant_id: str) -> None:
    from arclith.adapters.context import set_tenant_context

    refresh_vault_token_from_file()
    set_tenant_context(
        _meal_planner_storage_context(
            await _get_header_tenant_resolver().resolve(tenant_id)
        )
    )


async def inject_tenant_uri(request: Request) -> None:
    if getattr(request.state, "tenant_context", None) is None:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "authentication_required",
                "message": "Authentification requise",
            },
        )


class _IssuerValidatingDecoder:
    def __init__(self, delegate: Any, issuer: str) -> None:
        self._delegate = delegate
        self._issuer = issuer

    async def decode(self, token: str) -> dict:
        claims = await self._delegate.decode(token)
        if claims.get("iss") != self._issuer:
            raise ValueError("Issuer JWT invalide")
        return claims


@cache
def _get_require_auth_fn(*, enforce_license: bool = True) -> Callable:
    from arclith.adapters.input.fastapi.auth import make_require_auth
    from arclith.adapters.input.jwt.decoder import JWTDecoder
    from arclith.adapters.input.license.validator import RoleLicenseValidator
    from arclith.adapters.output.memory.cache_adapter import MemoryCacheAdapter

    config = _get_config()
    keycloak = config.keycloak
    if keycloak is None:
        raise RuntimeError("config.keycloak requis pour require_auth")
    issuer = os.getenv(
        "REKIPE_AUTH_ISSUER_URL", f"{keycloak.url.rstrip('/')}/realms/{keycloak.realm}"
    ).rstrip("/")
    jwks_uri = os.getenv(
        "REKIPE_AUTH_JWKS_URI",
        f"{keycloak.url.rstrip('/')}/realms/{keycloak.realm}/protocol/openid-connect/certs",
    )
    decoder = _IssuerValidatingDecoder(
        JWTDecoder(
            jwks_uri, keycloak.audience, MemoryCacheAdapter(), config.cache.jwks_ttl
        ),
        issuer,
    )
    license_validator = (
        RoleLicenseValidator(config.license.role)
        if enforce_license and config.license
        else None
    )
    return make_require_auth(
        jwt_decoder=cast("JWTDecoder", decoder),
        license_validator=license_validator,
    )


async def require_auth(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_http_bearer)],
) -> dict:
    if _is_auth_disabled():
        return {"sub": "local-dev", "auth_disabled": True}
    return await _get_require_auth_fn()(credentials)


async def require_authenticated_request(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_http_bearer)],
) -> AsyncIterator[TenantContext]:
    try:
        if _is_auth_disabled():
            enforce_local_bypass_request(request)
            tenant_id = _required_local_value("REKIPE_TENANT_ID")
            selected = request.headers.get("X-Rekipe-Tenant-Id")
            if selected and selected != tenant_id:
                raise TenantContextError(
                    "invalid_tenant", "Le tenant actif n'est pas autorisé", 403
                )
            context = build_local_tenant_context(
                tenant_id=tenant_id,
                membership_id=_required_local_value("REKIPE_MEMBERSHIP_ID"),
                request_id=request.headers.get("X-Request-Id"),
            )
            storage_tenant_id = _required_local_value("REKIPE_TENANT_URI")
        else:
            claims = await _get_require_auth_fn()(credentials)
            context = select_tenant_context(
                claims,
                request.headers.get("X-Rekipe-Tenant-Id"),
                request.headers.get("X-Request-Id"),
            )
            storage_tenant_id = str(context.tenant_id)
    except TenantContextError as exc:
        raise _tenant_http_error(exc, request) from exc
    authorize_rest_request(request, context)
    try:
        await _inject_from_tenant_id(storage_tenant_id)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "tenant_storage_unavailable",
                "message": "Le stockage du tenant est indisponible",
                "request_id": context.request_id,
            },
        ) from exc
    request.state.tenant_context = context
    token = set_current_tenant_context(context)
    caller_token = set_current_caller_identity(
        CallerIdentity(
            authorization=request.headers.get("Authorization"),
            tenant_id=str(context.tenant_id),
            request_id=context.request_id,
        )
    )
    try:
        yield context
    finally:
        reset_current_caller_identity(caller_token)
        reset_current_tenant_context(token)
        from arclith.adapters.context import set_tenant_context

        set_tenant_context(AdapterTenantContext())


async def require_portability_request(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_http_bearer)],
) -> AsyncIterator[TenantContext]:
    if _is_auth_disabled():
        async for context in require_authenticated_request(request, credentials):
            yield context
        return
    try:
        claims = await _get_require_auth_fn(enforce_license=False)(credentials)
        raw_scope = claims.get("scope", "")
        scopes = frozenset(raw_scope.split()) if isinstance(raw_scope, str) else frozenset()
        if "tenant:portability" not in scopes:
            raise TenantContextError("insufficient_scope", "Scope de portabilité requis", 403)
        subject = claims.get("sub")
        raw_tenant_id = request.headers.get("X-Rekipe-Tenant-Id")
        if not isinstance(subject, str) or not subject or not raw_tenant_id:
            raise TenantContextError("invalid_token", "Contexte machine incomplet", 401)
        tenant_id = UUID(raw_tenant_id)
        if str(tenant_id) != raw_tenant_id.lower():
            raise ValueError("non canonical tenant id")
        context = TenantContext(
            user_id=subject,
            tenant_id=tenant_id,
            membership_id=uuid5(
                NAMESPACE_URL,
                f"rekipe-portability:{subject}:{tenant_id}",
            ),
            roles=frozenset({"admin"}),
            request_id=request.headers.get("X-Request-Id") or str(uuid4()),
            actor_type="service",
            scopes=scopes,
        )
    except (TenantContextError, ValueError) as exc:
        error = (
            exc
            if isinstance(exc, TenantContextError)
            else TenantContextError("invalid_tenant", "Le tenant cible est invalide", 403)
        )
        raise _tenant_http_error(error, request) from exc
    authorize_rest_request(request, context)
    try:
        await _inject_from_tenant_id(str(context.tenant_id))
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "tenant_storage_unavailable", "request_id": context.request_id},
        ) from exc
    request.state.tenant_context = context
    token = set_current_tenant_context(context)
    caller_token = set_current_caller_identity(
        CallerIdentity(
            authorization=request.headers.get("Authorization"),
            tenant_id=str(context.tenant_id),
            request_id=context.request_id,
        )
    )
    try:
        yield context
    finally:
        reset_current_caller_identity(caller_token)
        reset_current_tenant_context(token)
        from arclith.adapters.context import set_tenant_context

        set_tenant_context(AdapterTenantContext())


def _required_local_value(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} est requis avec le bypass local")
    return value


def _tenant_http_error(exc: TenantContextError, request: Request) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={
            "code": exc.code,
            "message": exc.message,
            "request_id": request.headers.get("X-Request-Id", ""),
        },
    )
