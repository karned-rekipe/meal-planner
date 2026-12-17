from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from arclith.domain.models.tenant import AdapterTenantCoords, TenantContext
from arclith.infrastructure.config import load_config_dir
from fastapi import HTTPException, Request


def _request() -> Request:
    return Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})


def test_runtime_config_uses_multitenant_mongodb() -> None:
    config = load_config_dir(Path(__file__).parents[5] / "config")
    assert config.adapters.repository == "mongodb"
    assert config.adapters.multitenant is True


async def test_compatibility_injector_requires_the_global_validated_context() -> None:
    from adapters.input.fastapi.dependencies import inject_tenant_uri

    request = _request()
    with pytest.raises(HTTPException) as exc_info:
        await inject_tenant_uri(request)
    assert exc_info.value.status_code == 401
    request.state.tenant_context = object()
    await inject_tenant_uri(request)


def test_meal_planner_storage_uses_its_dedicated_database_when_present() -> None:
    from adapters.input.fastapi.dependencies import _meal_planner_storage_context

    fallback = TenantContext(
        adapters={"mongodb": AdapterTenantCoords(params={"db_name": "legacy"})}
    )
    assert _meal_planner_storage_context(fallback) is fallback
    shared = TenantContext(
        adapters={
            "mongodb": AdapterTenantCoords(
                params={
                    "db_name": "legacy",
                    "meal_planner_db_name": "planning-tenant-a",
                }
            )
        }
    )
    assert (
        _meal_planner_storage_context(shared).get("mongodb").get("db_name")
        == "planning-tenant-a"
    )


async def test_validated_tenant_id_is_the_only_storage_selector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import adapters.input.fastapi.dependencies as dependencies

    resolved = TenantContext(
        adapters={"mongodb": AdapterTenantCoords(params={"db_name": "planning-a"})}
    )
    resolver = SimpleNamespace(resolve=AsyncMock(return_value=resolved))
    monkeypatch.setattr(dependencies, "_get_header_tenant_resolver", lambda: resolver)
    with patch("arclith.adapters.context.set_tenant_context") as set_context:
        await dependencies._inject_from_tenant_id(
            "4e58bb19-ae45-41c4-a919-bb0671806637"
        )
    resolver.resolve.assert_awaited_once_with("4e58bb19-ae45-41c4-a919-bb0671806637")
    set_context.assert_called_once_with(resolved)


def test_require_auth_fn_is_cached() -> None:
    import adapters.input.fastapi.dependencies as dependencies

    config = SimpleNamespace(
        keycloak=SimpleNamespace(
            url="http://keycloak:8080", realm="test", audience="test-api"
        ),
        cache=SimpleNamespace(jwks_ttl=3600),
        license=None,
    )
    dependencies._get_require_auth_fn.cache_clear()
    with patch.object(dependencies, "_get_config", return_value=config):
        assert (
            dependencies._get_require_auth_fn() is dependencies._get_require_auth_fn()
        )
    dependencies._get_require_auth_fn.cache_clear()


def test_portability_auth_skips_only_the_user_license_validator() -> None:
    import adapters.input.fastapi.dependencies as dependencies

    config = SimpleNamespace(
        keycloak=SimpleNamespace(
            url="http://keycloak:8080", realm="test", audience="meal-planner-api"
        ),
        cache=SimpleNamespace(jwks_ttl=3600),
        license=SimpleNamespace(role="licensed"),
    )
    regular_auth = MagicMock(name="regular_auth")
    portability_auth = MagicMock(name="portability_auth")
    make_require_auth = MagicMock(side_effect=[regular_auth, portability_auth])
    license_validator = MagicMock(name="license_validator")

    dependencies._get_require_auth_fn.cache_clear()
    with (
        patch.object(dependencies, "_get_config", return_value=config),
        patch(
            "arclith.adapters.input.fastapi.auth.make_require_auth",
            make_require_auth,
        ),
        patch(
            "arclith.adapters.input.license.validator.RoleLicenseValidator",
            return_value=license_validator,
        ),
    ):
        assert dependencies._get_require_auth_fn() is regular_auth
        assert (
            dependencies._get_require_auth_fn(enforce_license=False)
            is portability_auth
        )

    assert (
        make_require_auth.call_args_list[0].kwargs["license_validator"]
        is license_validator
    )
    assert make_require_auth.call_args_list[1].kwargs["license_validator"] is None
    dependencies._get_require_auth_fn.cache_clear()


def test_require_auth_raises_without_keycloak_config() -> None:
    import adapters.input.fastapi.dependencies as dependencies

    dependencies._get_require_auth_fn.cache_clear()
    with patch.object(
        dependencies, "_get_config", return_value=MagicMock(keycloak=None)
    ):
        with pytest.raises(RuntimeError, match="config.keycloak requis"):
            dependencies._get_require_auth_fn()
    dependencies._get_require_auth_fn.cache_clear()


async def test_require_auth_supports_local_bypass_and_delegation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import adapters.input.fastapi.dependencies as dependencies

    monkeypatch.setattr(dependencies, "_is_auth_disabled", lambda: True)
    assert await dependencies.require_auth(None) == {
        "sub": "local-dev",
        "auth_disabled": True,
    }
    delegated = AsyncMock(return_value={"sub": "user"})
    monkeypatch.setattr(dependencies, "_is_auth_disabled", lambda: False)
    monkeypatch.setattr(dependencies, "_get_require_auth_fn", lambda: delegated)
    credentials = MagicMock()
    assert await dependencies.require_auth(credentials) == {"sub": "user"}
    delegated.assert_awaited_once_with(credentials)
