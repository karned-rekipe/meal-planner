from adapters.input.fastapi.routers import (
    AdminRouter,
    HouseholdMemberRouter,
    HouseholdScheduleRouter,
    MemberMealRoutineRouter,
    MealPlanRouter,
    PreparationTaskRouter,
    TenantPreferencesRouter,
)
from adapters.input.fastapi.dependencies import require_authenticated_request
from arclith import Arclith
from fastapi import Depends, FastAPI
from infrastructure.containers.meal_plan_container import build_meal_plan_service
from infrastructure.purge_registry import purge_registry


def register_routers(app: FastAPI, arclith: Arclith) -> None:
    protected = [Depends(require_authenticated_request)]
    service, logger = build_meal_plan_service(arclith)
    purge_registry.register("meal_plans", service.purge)
    app.include_router(MealPlanRouter(service, logger).router, dependencies=protected)
    app.include_router(
        PreparationTaskRouter(service, logger).router, dependencies=protected
    )
    app.include_router(
        TenantPreferencesRouter(service, logger).router, dependencies=protected
    )
    app.include_router(
        HouseholdMemberRouter(service, logger).router, dependencies=protected
    )
    app.include_router(
        HouseholdScheduleRouter(service, logger).router, dependencies=protected
    )
    app.include_router(
        MemberMealRoutineRouter(service, logger).router, dependencies=protected
    )
    app.include_router(AdminRouter(purge_registry).router, dependencies=protected)
