from datetime import date
from typing import Annotated
from uuid import UUID as StdUUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from uuid6 import UUID

from adapters.input.fastapi.dependencies import inject_tenant_uri
from adapters.input.fastapi.routers.meal_plan_router import MealPlanRouter
from adapters.input.schemas.meal_plan_schema import (
    MealPlanSchema,
    PreparationPreviewRequestSchema,
    PreparationPreviewSchema,
    PreparationPlanningWarningSchema,
    PreparationTaskSchema,
    PreparationTaskUpdateSchema,
)
from application.services.meal_plan_service import MealPlanService
from arclith.adapters.input.schemas.response_wrapper import (
    ApiResponse,
    success_response,
)
from arclith.domain.ports.logger import Logger
from domain.exceptions import (
    InvalidMealPlanOperation,
    MealPlanNotFound,
    RecipeNotEligible,
    RecipeNotFound,
    VersionConflict,
)
from domain.models.preparation_task import PreparationTaskStatus


class PreparationTaskRouter:
    def __init__(self, service: MealPlanService, logger: Logger) -> None:
        self._service = service
        self._logger = logger
        self.router = APIRouter(
            prefix="/v1/preparation-tasks",
            tags=["preparation-tasks"],
            dependencies=[Depends(inject_tenant_uri)],
        )
        self._register_routes()

    def _register_routes(self) -> None:
        self.router.add_api_route(
            "/",
            self.list_tasks,
            methods=["GET"],
            response_model=ApiResponse[list[PreparationTaskSchema]],
        )
        self.router.add_api_route(
            "/preview",
            self.preview,
            methods=["POST"],
            response_model=ApiResponse[PreparationPreviewSchema],
        )
        self.router.add_api_route(
            "/warnings",
            self.list_warnings,
            methods=["GET"],
            response_model=ApiResponse[list[PreparationPlanningWarningSchema]],
        )
        self.router.add_api_route(
            "/{uuid}",
            self.update_task,
            methods=["PATCH"],
            response_model=ApiResponse[PreparationTaskSchema],
        )
        self.router.add_api_route(
            "/reconcile/{plan_uuid}",
            self.reconcile,
            methods=["POST"],
            response_model=ApiResponse[MealPlanSchema],
        )

    async def list_tasks(
        self,
        date_from: date | None = Query(None),
        date_to: date | None = Query(None),
        status: PreparationTaskStatus | None = Query(None),
    ) -> ApiResponse[list[PreparationTaskSchema]]:
        if date_from is not None and date_to is not None and date_to < date_from:
            raise HTTPException(
                status_code=422,
                detail="date_to must be greater than or equal to date_from",
            )
        records = await self._service.list_preparation_tasks(
            date_from=date_from,
            date_to=date_to,
            status=status,
        )
        return success_response(
            [
                PreparationTaskSchema.model_validate(
                    {
                        **task.model_dump(),
                        "plan_version": plan_version,
                    }
                )
                for task, plan_version in records
            ]
        )

    async def preview(
        self, payload: PreparationPreviewRequestSchema
    ) -> ApiResponse[PreparationPreviewSchema]:
        try:
            (
                service_at,
                tasks,
                warnings,
            ) = await self._service.preview_recipe_preparation(
                recipe_uuid=UUID(str(payload.recipe_uuid)),
                slot_date=payload.slot_date,
                slot_code=payload.slot_code,
                service_time=payload.service_time,
                headcount=payload.headcount,
            )
        except (InvalidMealPlanOperation, RecipeNotFound, RecipeNotEligible) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return success_response(
            PreparationPreviewSchema(
                service_at=service_at,
                tasks=[PreparationTaskSchema.model_validate(task) for task in tasks],
                warnings=[
                    PreparationPlanningWarningSchema.model_validate(warning)
                    for warning in warnings
                ],
            )
        )

    async def list_warnings(
        self,
    ) -> ApiResponse[list[PreparationPlanningWarningSchema]]:
        return success_response(
            [
                PreparationPlanningWarningSchema.model_validate(warning)
                for warning in await self._service.list_preparation_warnings()
            ]
        )

    async def update_task(
        self,
        uuid: StdUUID,
        payload: PreparationTaskUpdateSchema,
        response: Response,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> ApiResponse[PreparationTaskSchema]:
        expected_version = MealPlanRouter._parse_if_match(if_match)
        try:
            task, plan_version = await self._service.update_preparation_task(
                UUID(str(uuid)),
                expected_plan_version=expected_version,
                status=payload.status,
                scheduled_at=payload.scheduled_at,
                revert_to_calculated=payload.revert_to_calculated,
            )
        except VersionConflict as exc:
            raise HTTPException(status_code=412, detail=str(exc)) from exc
        except MealPlanNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InvalidMealPlanOperation as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        response.headers["ETag"] = MealPlanRouter._etag(plan_version)
        return success_response(
            PreparationTaskSchema.model_validate(
                {
                    **task.model_dump(),
                    "plan_version": plan_version,
                }
            )
        )

    async def reconcile(
        self,
        plan_uuid: StdUUID,
        response: Response,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> ApiResponse[MealPlanSchema]:
        expected_version = MealPlanRouter._parse_if_match(if_match)
        try:
            plan = await self._service.reconcile_preparation_tasks(
                UUID(str(plan_uuid)), expected_version
            )
        except VersionConflict as exc:
            raise HTTPException(status_code=412, detail=str(exc)) from exc
        except MealPlanNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except InvalidMealPlanOperation as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        response.headers["ETag"] = MealPlanRouter._etag(plan.version)
        return success_response(
            MealPlanSchema.model_validate(plan, from_attributes=True)
        )
