from datetime import date
from typing import Annotated
from uuid import UUID as StdUUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from uuid6 import UUID

from adapters.input.fastapi.dependencies import inject_tenant_uri
from adapters.input.fastapi.routers.meal_plan_router import MealPlanRouter
from adapters.input.schemas.member_meal_routine_schema import (
    MemberMealRoutinePayload,
    MemberMealRoutineSchema,
    MemberRoutineExceptionResultSchema,
    MemberRoutineOccurrenceExceptionPayload,
    MemberRoutineOccurrenceExceptionSchema,
    MemberRoutinePreviewSchema,
)
from application.services.meal_plan_service import MealPlanService
from arclith.adapters.input.schemas.response_wrapper import (
    ApiResponse,
    success_response,
)
from arclith.domain.ports.logger import Logger
from domain.exceptions import (
    HouseholdMemberNotFound,
    IngredientNotFound,
    InvalidMealPlanOperation,
    MemberMealRoutineNotFound,
    RecipeNotEligible,
    RecipeNotFound,
    VersionConflict,
)


class MemberMealRoutineRouter:
    def __init__(self, service: MealPlanService, logger: Logger) -> None:
        self._service = service
        self._logger = logger
        self.router = APIRouter(
            prefix="/v1/member-meal-routines",
            tags=["member-meal-routines"],
            dependencies=[Depends(inject_tenant_uri)],
        )
        self._register_routes()

    def _register_routes(self) -> None:
        self.router.add_api_route(
            "/",
            self.list_member_meal_routines,
            methods=["GET"],
            response_model=ApiResponse[list[MemberMealRoutineSchema]],
            status_code=200,
        )
        self.router.add_api_route(
            "/",
            self.create_member_meal_routine,
            methods=["POST"],
            response_model=ApiResponse[MemberMealRoutineSchema],
            status_code=201,
        )
        self.router.add_api_route(
            "/{uuid}",
            self.get_member_meal_routine,
            methods=["GET"],
            response_model=ApiResponse[MemberMealRoutineSchema],
            status_code=200,
        )
        self.router.add_api_route(
            "/{uuid}",
            self.update_member_meal_routine,
            methods=["PUT"],
            response_model=ApiResponse[MemberMealRoutineSchema],
            status_code=200,
        )
        self.router.add_api_route(
            "/{uuid}",
            self.delete_member_meal_routine,
            methods=["DELETE"],
            status_code=204,
        )
        self.router.add_api_route(
            "/{uuid}/exceptions",
            self.skip_member_routine_occurrence,
            methods=["POST"],
            response_model=ApiResponse[MemberRoutineExceptionResultSchema],
            status_code=201,
        )
        self.router.add_api_route(
            "/{uuid}/exceptions/{occurrence_date}",
            self.restore_member_routine_occurrence,
            methods=["DELETE"],
            response_model=ApiResponse[MemberMealRoutineSchema],
            status_code=200,
        )
        self.router.add_api_route(
            "/{uuid}/refresh-source",
            self.refresh_member_meal_routine_source,
            methods=["POST"],
            response_model=ApiResponse[MemberMealRoutineSchema],
            status_code=200,
        )
        self.router.add_api_route(
            "/{uuid}/preview",
            self.preview_member_meal_routine,
            methods=["GET"],
            response_model=ApiResponse[MemberRoutinePreviewSchema],
            status_code=200,
        )

    @staticmethod
    def _to_uuid6(uuid: StdUUID) -> UUID:
        return UUID(str(uuid))

    async def list_member_meal_routines(
        self,
        member_id: StdUUID | None = Query(None),
    ) -> ApiResponse[list[MemberMealRoutineSchema]]:
        routines = await self._service.list_member_meal_routines(
            self._to_uuid6(member_id) if member_id is not None else None,
        )
        return success_response(
            [
                MemberMealRoutineSchema.model_validate(routine, from_attributes=True)
                for routine in routines
            ]
        )

    async def create_member_meal_routine(
        self,
        payload: MemberMealRoutinePayload,
        response: Response,
    ) -> ApiResponse[MemberMealRoutineSchema]:
        try:
            routine = await self._service.create_member_meal_routine(
                payload.to_domain()
            )
        except self._domain_errors() as exc:
            raise self._to_http_exception(exc) from exc
        response.headers["ETag"] = MealPlanRouter._etag(routine.version)
        return success_response(
            MemberMealRoutineSchema.model_validate(routine, from_attributes=True)
        )

    async def get_member_meal_routine(
        self,
        uuid: StdUUID,
        response: Response,
    ) -> ApiResponse[MemberMealRoutineSchema]:
        try:
            routine = await self._service.get_member_meal_routine(self._to_uuid6(uuid))
        except MemberMealRoutineNotFound as exc:
            raise self._to_http_exception(exc) from exc
        response.headers["ETag"] = MealPlanRouter._etag(routine.version)
        return success_response(
            MemberMealRoutineSchema.model_validate(routine, from_attributes=True)
        )

    async def update_member_meal_routine(
        self,
        uuid: StdUUID,
        payload: MemberMealRoutinePayload,
        response: Response,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> ApiResponse[MemberMealRoutineSchema]:
        expected_version = MealPlanRouter._parse_if_match(if_match)
        try:
            routine = await self._service.update_member_meal_routine(
                self._to_uuid6(uuid),
                payload.to_domain(),
                expected_version,
            )
        except self._domain_errors() as exc:
            raise self._to_http_exception(exc) from exc
        response.headers["ETag"] = MealPlanRouter._etag(routine.version)
        return success_response(
            MemberMealRoutineSchema.model_validate(routine, from_attributes=True)
        )

    async def delete_member_meal_routine(
        self,
        uuid: StdUUID,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> None:
        expected_version = MealPlanRouter._parse_if_match(if_match)
        try:
            await self._service.delete_member_meal_routine(
                self._to_uuid6(uuid), expected_version
            )
        except (MemberMealRoutineNotFound, VersionConflict) as exc:
            raise self._to_http_exception(exc) from exc

    async def skip_member_routine_occurrence(
        self,
        uuid: StdUUID,
        payload: MemberRoutineOccurrenceExceptionPayload,
        response: Response,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> ApiResponse[MemberRoutineExceptionResultSchema]:
        expected_version = MealPlanRouter._parse_if_match(if_match)
        try:
            routine, exception = await self._service.skip_member_routine_occurrence(
                self._to_uuid6(uuid),
                payload.occurrence_date,
                expected_version,
                payload.reason,
            )
        except (MemberMealRoutineNotFound, VersionConflict) as exc:
            raise self._to_http_exception(exc) from exc
        response.headers["ETag"] = MealPlanRouter._etag(routine.version)
        return success_response(
            MemberRoutineExceptionResultSchema(
                routine=MemberMealRoutineSchema.model_validate(
                    routine, from_attributes=True
                ),
                exception=MemberRoutineOccurrenceExceptionSchema.model_validate(
                    exception, from_attributes=True
                ),
            ),
        )

    async def restore_member_routine_occurrence(
        self,
        uuid: StdUUID,
        occurrence_date: date,
        response: Response,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> ApiResponse[MemberMealRoutineSchema]:
        expected_version = MealPlanRouter._parse_if_match(if_match)
        try:
            routine = await self._service.restore_member_routine_occurrence(
                self._to_uuid6(uuid),
                occurrence_date,
                expected_version,
            )
        except (MemberMealRoutineNotFound, VersionConflict) as exc:
            raise self._to_http_exception(exc) from exc
        response.headers["ETag"] = MealPlanRouter._etag(routine.version)
        return success_response(
            MemberMealRoutineSchema.model_validate(routine, from_attributes=True)
        )

    async def refresh_member_meal_routine_source(
        self,
        uuid: StdUUID,
        response: Response,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> ApiResponse[MemberMealRoutineSchema]:
        expected_version = MealPlanRouter._parse_if_match(if_match)
        try:
            routine = await self._service.refresh_member_meal_routine_source(
                self._to_uuid6(uuid),
                expected_version,
            )
        except self._domain_errors() as exc:
            raise self._to_http_exception(exc) from exc
        response.headers["ETag"] = MealPlanRouter._etag(routine.version)
        return success_response(
            MemberMealRoutineSchema.model_validate(routine, from_attributes=True)
        )

    async def preview_member_meal_routine(
        self,
        uuid: StdUUID,
        date_from: date = Query(...),
        date_to: date = Query(...),
    ) -> ApiResponse[MemberRoutinePreviewSchema]:
        try:
            preview = await self._service.preview_member_meal_routine(
                self._to_uuid6(uuid),
                date_from,
                date_to,
            )
        except (MemberMealRoutineNotFound, InvalidMealPlanOperation) as exc:
            raise self._to_http_exception(exc) from exc
        return success_response(MemberRoutinePreviewSchema.model_validate(preview))

    @staticmethod
    def _domain_errors() -> tuple[type[Exception], ...]:
        return (
            HouseholdMemberNotFound,
            IngredientNotFound,
            InvalidMealPlanOperation,
            MemberMealRoutineNotFound,
            RecipeNotEligible,
            RecipeNotFound,
            VersionConflict,
        )

    @staticmethod
    def _to_http_exception(exc: Exception) -> HTTPException:
        if isinstance(exc, (HouseholdMemberNotFound, MemberMealRoutineNotFound)):
            return HTTPException(status_code=404, detail=str(exc))
        if isinstance(exc, VersionConflict):
            return HTTPException(status_code=412, detail=str(exc))
        if isinstance(
            exc,
            (
                IngredientNotFound,
                InvalidMealPlanOperation,
                RecipeNotEligible,
                RecipeNotFound,
            ),
        ):
            return HTTPException(status_code=422, detail=str(exc))
        return HTTPException(status_code=500, detail="Unexpected member routine error")
