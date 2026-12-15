"""Request-local storage for the validated logical tenant context."""

from contextvars import ContextVar, Token

from domain.models.tenant_context import TenantContext

_current_tenant_context: ContextVar[TenantContext | None] = ContextVar(
    "rekipe_tenant_context", default=None
)


def get_current_tenant_context() -> TenantContext | None:
    return _current_tenant_context.get()


def set_current_tenant_context(context: TenantContext) -> Token[TenantContext | None]:
    return _current_tenant_context.set(context)


def reset_current_tenant_context(token: Token[TenantContext | None]) -> None:
    _current_tenant_context.reset(token)
