from datetime import date
from typing import Annotated
from uuid import UUID as StdUUID

import fastmcp
from pydantic import Field
from uuid6 import UUID

from adapters.input.fastmcp.dependencies import inject_tenant_uri, require_auth_mcp
from adapters.input.schemas.meal_plan_schema import (
    MealPlanCreateSchema,
    MealPlanPatchSchema,
    MealPlanSchema,
    MealPlanUpdateSchema,
    PreparationPreviewRequestSchema,
    PreparationPreviewSchema,
    PreparationPlanningWarningSchema,
    PreparationTaskSchema,
    PreparationTaskUpdateSchema,
    meal_plan_create_payload_to_domain,
    meal_plan_to_summary,
    meal_plan_update_payload_to_domain,
)
from adapters.input.schemas.member_meal_routine_schema import (
    MemberMealRoutinePayload,
    MemberMealRoutineSchema,
    MemberRoutineOccurrenceExceptionPayload,
    MemberRoutinePreviewSchema,
)
from adapters.input.schemas.household_schedule_schema import (
    HouseholdSchoolZoneUpdateSchema,
    HouseholdScheduleUpdateSchema,
    SchoolVacationCalendarSyncResultSchema,
    SchoolVacationCalendarSyncSchema,
    SchoolVacationPeriodPayload,
    SchoolVacationPeriodSchema,
    household_schedule_to_schema,
)
from adapters.input.schemas.household_member_schema import (
    HouseholdMemberAvatarPayload,
    HouseholdMemberPayload,
    HouseholdMemberSchema,
)
from adapters.input.schemas.tenant_preferences_schema import (
    TenantPreferencesSchema,
    TenantPreferencesUpdateSchema,
    tenant_preferences_update_payload_to_domain,
)
from application.services.meal_plan_service import ItemRef
from application.services.meal_plan_service import MealPlanService
from arclith.domain.ports.logger import Logger
from domain.models.enums import MealPlanStatus
from domain.models.preparation_task import PreparationTaskStatus


class MealPlanMCP:
    def __init__(
        self, service: MealPlanService, logger: Logger, mcp: fastmcp.FastMCP
    ) -> None:
        self._service = service
        self._logger = logger
        self._mcp = mcp
        self._register_tools()

    @staticmethod
    def _to_uuid6(uuid: StdUUID) -> UUID:
        return UUID(str(uuid))

    def _register_tools(self) -> None:
        service = self._service
        logger = self._logger
        to_uuid6 = self._to_uuid6

        @self._mcp.tool
        async def create_meal_plan(
            payload: MealPlanCreateSchema, ctx: fastmcp.Context | None = None
        ) -> dict:
            """Create a meal plan for a free date period."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.create(meal_plan_create_payload_to_domain(payload))
            logger.info(
                "✅ MealPlan created via MCP", uuid=str(result.uuid), name=result.name
            )
            return MealPlanSchema.model_validate(result).model_dump(mode="json")

        @self._mcp.tool
        async def get_meal_plan(
            uuid: Annotated[str, Field(description="Meal plan UUID")],
            ctx: fastmcp.Context | None = None,
        ) -> dict | None:
            """Read one meal plan with recipe status enrichment."""
            await inject_tenant_uri(ctx)
            result = await service.read(to_uuid6(StdUUID(uuid)))
            if result is None:
                logger.warning("⚠️ MealPlan not found via MCP", uuid=uuid)
                return None
            return MealPlanSchema.model_validate(result).model_dump(mode="json")

        @self._mcp.tool
        async def list_meal_plans(
            status: MealPlanStatus | None = None,
            date_from: date | None = None,
            date_to: date | None = None,
            page: int = 1,
            page_size: int = 20,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """List meal plans with V3 filters."""
            await inject_tenant_uri(ctx)
            offset = (page - 1) * page_size
            items, total = await service.find_page_filtered(
                status=status,
                date_from=date_from,
                date_to=date_to,
                offset=offset,
                limit=page_size,
            )
            return {
                "data": [
                    meal_plan_to_summary(item).model_dump(mode="json") for item in items
                ],
                "pagination": {"page": page, "page_size": page_size, "total": total},
            }

        @self._mcp.tool
        async def update_meal_plan(
            uuid: str,
            expected_version: int,
            payload: MealPlanUpdateSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Replace a meal plan with optimistic locking."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            existing = await service.read(to_uuid6(StdUUID(uuid)))
            if existing is None:
                return {"error": "not_found"}
            result = await service.update_with_expected(
                to_uuid6(StdUUID(uuid)),
                meal_plan_update_payload_to_domain(existing, payload),
                expected_version,
            )
            return MealPlanSchema.model_validate(result).model_dump(mode="json")

        @self._mcp.tool
        async def patch_meal_plan_slots(
            uuid: str,
            expected_version: int,
            payload: MealPlanPatchSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Patch slots and items atomically."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.patch_slots(
                to_uuid6(StdUUID(uuid)),
                [operation.to_service_operation() for operation in payload.operations],
                expected_version,
            )
            return MealPlanSchema.model_validate(result).model_dump(mode="json")

        @self._mcp.tool
        async def patch_calendar(
            payload: MealPlanPatchSchema,
            expected_version: int | None = None,
            date_from: date | None = None,
            date_to: date | None = None,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Patch perpetual calendar slots and items atomically for the requested dates."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.patch_calendar(
                [operation.to_service_operation() for operation in payload.operations],
                expected_version=expected_version,
                date_start=date_from,
                date_end=date_to,
            )
            return MealPlanSchema.model_validate(result).model_dump(mode="json")

        @self._mcp.tool
        async def transition_meal_plan_status(
            uuid: str,
            expected_version: int,
            target_status: MealPlanStatus,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Transition a meal plan status."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.transition_status(
                to_uuid6(StdUUID(uuid)), target_status, expected_version
            )
            return MealPlanSchema.model_validate(result).model_dump(mode="json")

        @self._mcp.tool
        async def delete_meal_plan(
            uuid: str,
            expected_version: int,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Hard-delete a draft or abandoned meal plan."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            await service.delete_with_expected(
                to_uuid6(StdUUID(uuid)), expected_version
            )
            return {"deleted": True}

        @self._mcp.tool
        async def refresh_recipe_snapshots(
            uuid: str,
            expected_version: int,
            items: list[ItemRef],
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Refresh recipe snapshots for selected meal items."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.refresh_recipe_snapshots(
                to_uuid6(StdUUID(uuid)), items, expected_version
            )
            return MealPlanSchema.model_validate(result).model_dump(mode="json")

        @self._mcp.tool
        async def preview_recipe_preparation(
            payload: PreparationPreviewRequestSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Preview timestamped preparation tasks before adding a recipe occurrence."""
            await inject_tenant_uri(ctx)
            service_at, tasks, warnings = await service.preview_recipe_preparation(
                recipe_uuid=to_uuid6(payload.recipe_uuid),
                slot_date=payload.slot_date,
                slot_code=payload.slot_code,
                service_time=payload.service_time,
                headcount=payload.headcount,
            )
            return PreparationPreviewSchema(
                service_at=service_at,
                tasks=[PreparationTaskSchema.model_validate(task) for task in tasks],
                warnings=[
                    PreparationPlanningWarningSchema.model_validate(warning)
                    for warning in warnings
                ],
            ).model_dump(mode="json")

        @self._mcp.tool
        async def list_preparation_tasks(
            date_from: date | None = None,
            date_to: date | None = None,
            status: PreparationTaskStatus | None = None,
            ctx: fastmcp.Context | None = None,
        ) -> list[dict]:
            """List preparation tasks independently of the visible meal-plan period."""
            await inject_tenant_uri(ctx)
            records = await service.list_preparation_tasks(
                date_from=date_from,
                date_to=date_to,
                status=status,
            )
            return [
                PreparationTaskSchema.model_validate(
                    {
                        **task.model_dump(),
                        "plan_version": plan_version,
                    }
                ).model_dump(mode="json")
                for task, plan_version in records
            ]

        @self._mcp.tool
        async def list_preparation_warnings(
            ctx: fastmcp.Context | None = None,
        ) -> list[dict]:
            """List unresolved preparation planning warnings requiring human attention."""
            await inject_tenant_uri(ctx)
            return [
                PreparationPlanningWarningSchema.model_validate(warning).model_dump(
                    mode="json"
                )
                for warning in await service.list_preparation_warnings()
            ]

        @self._mcp.tool
        async def update_preparation_task(
            uuid: str,
            expected_version: int,
            payload: PreparationTaskUpdateSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Complete, reschedule, or restore one preparation task with optimistic locking."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            task, plan_version = await service.update_preparation_task(
                to_uuid6(StdUUID(uuid)),
                expected_plan_version=expected_version,
                status=payload.status,
                scheduled_at=payload.scheduled_at,
                revert_to_calculated=payload.revert_to_calculated,
            )
            return PreparationTaskSchema.model_validate(
                {
                    **task.model_dump(),
                    "plan_version": plan_version,
                }
            ).model_dump(mode="json")

        @self._mcp.tool
        async def reconcile_preparation_tasks(
            meal_plan_uuid: str,
            expected_version: int,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Recalculate generated preparation tasks from the stored recipe snapshots."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.reconcile_preparation_tasks(
                to_uuid6(StdUUID(meal_plan_uuid)),
                expected_version,
            )
            return MealPlanSchema.model_validate(result).model_dump(mode="json")

        @self._mcp.tool
        async def get_meal_plan_shopping_projection(
            uuid: str, ctx: fastmcp.Context | None = None
        ) -> dict:
            """Build the shopping projection for a meal plan."""
            await inject_tenant_uri(ctx)
            return await service.build_shopping_projection(to_uuid6(StdUUID(uuid)))

        @self._mcp.tool
        async def get_meal_calendar(
            date_from: date,
            date_to: date,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Read the household calendar with attendance and generated member routine occurrences."""
            await inject_tenant_uri(ctx)
            result = await service.get_calendar(date_from, date_to)
            return MealPlanSchema.model_validate(result).model_dump(mode="json")

        @self._mcp.tool
        async def get_calendar_shopping_projection(
            date_from: date,
            date_to: date,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Build a shopping projection including applicable member routines for a calendar period."""
            await inject_tenant_uri(ctx)
            return await service.build_calendar_shopping_projection(date_from, date_to)

        @self._mcp.tool
        async def get_tenant_preferences(ctx: fastmcp.Context | None = None) -> dict:
            """Read tenant food preferences."""
            await inject_tenant_uri(ctx)
            result = await service.get_tenant_preferences()
            return TenantPreferencesSchema.model_validate(result).model_dump(
                mode="json"
            )

        @self._mcp.tool
        async def update_tenant_preferences(
            expected_version: int,
            payload: TenantPreferencesUpdateSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Update tenant food preferences."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.update_tenant_preferences(
                tenant_preferences_update_payload_to_domain(payload),
                expected_version,
            )
            return TenantPreferencesSchema.model_validate(result).model_dump(
                mode="json"
            )

        @self._mcp.tool
        async def get_household_schedule(ctx: fastmcp.Context | None = None) -> dict:
            """Read the named household attendance schedule and all configured rules."""
            await inject_tenant_uri(ctx)
            schedule, rules = await service.get_household_schedule()
            return household_schedule_to_schema(schedule, rules).model_dump(mode="json")

        @self._mcp.tool
        async def update_household_schedule(
            expected_version: int,
            payload: HouseholdScheduleUpdateSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Replace named household attendance rules. Every rule must identify present people."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            existing, _ = await service.get_household_schedule()
            schedule, rules = await service.update_household_schedule(
                payload.to_domain(),
                [rule.to_domain(existing.uuid) for rule in payload.rules],
                expected_version,
            )
            return household_schedule_to_schema(schedule, rules).model_dump(mode="json")

        @self._mcp.tool
        async def set_household_school_zone(
            expected_version: int,
            payload: HouseholdSchoolZoneUpdateSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Set the French school vacation zone without replacing attendance rules."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            schedule = await service.update_household_school_zone(
                payload.school_zone, expected_version
            )
            _, rules = await service.get_household_schedule()
            return household_schedule_to_schema(schedule, rules).model_dump(mode="json")

        @self._mcp.tool
        async def list_household_members(
            ctx: fastmcp.Context | None = None,
        ) -> list[dict]:
            """List all named people available for meal planning."""
            await inject_tenant_uri(ctx)
            return [
                HouseholdMemberSchema.model_validate(
                    member, from_attributes=True
                ).model_dump(mode="json")
                for member in await service.list_household_members()
            ]

        @self._mcp.tool
        async def create_household_member(
            payload: HouseholdMemberPayload,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Create a named household member or recurring guest."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.create_household_member(payload.to_domain())
            return HouseholdMemberSchema.model_validate(
                result, from_attributes=True
            ).model_dump(mode="json")

        @self._mcp.tool
        async def update_household_member(
            uuid: str,
            expected_version: int,
            payload: HouseholdMemberPayload,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Update a named household member with optimistic locking."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.update_household_member(
                to_uuid6(StdUUID(uuid)),
                payload.to_domain(),
                expected_version,
            )
            return HouseholdMemberSchema.model_validate(
                result, from_attributes=True
            ).model_dump(mode="json")

        @self._mcp.tool
        async def update_household_member_avatar(
            uuid: str,
            expected_version: int,
            payload: HouseholdMemberAvatarPayload,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Update the avatar data URI for a named household member."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.update_household_member_avatar(
                to_uuid6(StdUUID(uuid)),
                payload.avatar_data,
                expected_version,
            )
            return HouseholdMemberSchema.model_validate(
                result, from_attributes=True
            ).model_dump(mode="json")

        @self._mcp.tool
        async def delete_household_member(
            uuid: str,
            expected_version: int,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Delete a named household member."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            await service.delete_household_member(
                to_uuid6(StdUUID(uuid)), expected_version
            )
            return {"deleted": True}

        @self._mcp.tool
        async def list_member_meal_routines(
            member_id: str | None = None,
            ctx: fastmcp.Context | None = None,
        ) -> list[dict]:
            """List recurring consumptions, optionally for one named household member."""
            await inject_tenant_uri(ctx)
            routines = await service.list_member_meal_routines(
                to_uuid6(StdUUID(member_id)) if member_id is not None else None,
            )
            return [
                MemberMealRoutineSchema.model_validate(
                    routine, from_attributes=True
                ).model_dump(mode="json")
                for routine in routines
            ]

        @self._mcp.tool
        async def get_member_meal_routine(
            uuid: str,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Read one member recurring consumption and its local exceptions."""
            await inject_tenant_uri(ctx)
            routine = await service.get_member_meal_routine(to_uuid6(StdUUID(uuid)))
            return MemberMealRoutineSchema.model_validate(
                routine, from_attributes=True
            ).model_dump(mode="json")

        @self._mcp.tool
        async def create_member_meal_routine(
            payload: MemberMealRoutinePayload,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Create a recurring recipe or normalized ingredient consumption for a named member."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            routine = await service.create_member_meal_routine(payload.to_domain())
            return MemberMealRoutineSchema.model_validate(
                routine, from_attributes=True
            ).model_dump(mode="json")

        @self._mcp.tool
        async def update_member_meal_routine(
            uuid: str,
            expected_version: int,
            payload: MemberMealRoutinePayload,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Replace a member recurring consumption while preserving occurrence exceptions."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            routine = await service.update_member_meal_routine(
                to_uuid6(StdUUID(uuid)),
                payload.to_domain(),
                expected_version,
            )
            return MemberMealRoutineSchema.model_validate(
                routine, from_attributes=True
            ).model_dump(mode="json")

        @self._mcp.tool
        async def delete_member_meal_routine(
            uuid: str,
            expected_version: int,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Delete a member routine so future generated occurrences disappear without touching manual items."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            await service.delete_member_meal_routine(
                to_uuid6(StdUUID(uuid)), expected_version
            )
            return {"deleted": True}

        @self._mcp.tool
        async def skip_member_routine_occurrence(
            uuid: str,
            expected_version: int,
            payload: MemberRoutineOccurrenceExceptionPayload,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Skip one generated occurrence; the exception survives later reconciliations."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            routine, exception = await service.skip_member_routine_occurrence(
                to_uuid6(StdUUID(uuid)),
                payload.occurrence_date,
                expected_version,
                payload.reason,
            )
            return {
                "routine": MemberMealRoutineSchema.model_validate(
                    routine, from_attributes=True
                ).model_dump(mode="json"),
                "exception": exception.model_dump(mode="json"),
            }

        @self._mcp.tool
        async def restore_member_routine_occurrence(
            uuid: str,
            occurrence_date: date,
            expected_version: int,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Remove a local skip and return the occurrence to automatic calculation."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            routine = await service.restore_member_routine_occurrence(
                to_uuid6(StdUUID(uuid)),
                occurrence_date,
                expected_version,
            )
            return MemberMealRoutineSchema.model_validate(
                routine, from_attributes=True
            ).model_dump(mode="json")

        @self._mcp.tool
        async def refresh_member_meal_routine_source(
            uuid: str,
            expected_version: int,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Refresh Recipe-owned snapshots and normalized ingredient labels used by one routine."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            routine = await service.refresh_member_meal_routine_source(
                to_uuid6(StdUUID(uuid)),
                expected_version,
            )
            return MemberMealRoutineSchema.model_validate(
                routine, from_attributes=True
            ).model_dump(mode="json")

        @self._mcp.tool
        async def preview_member_meal_routine(
            uuid: str,
            date_from: date,
            date_to: date,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Preview presence-aware occurrences and shopping quantities before changing a plan."""
            await inject_tenant_uri(ctx)
            preview = await service.preview_member_meal_routine(
                to_uuid6(StdUUID(uuid)),
                date_from,
                date_to,
            )
            return MemberRoutinePreviewSchema.model_validate(preview).model_dump(
                mode="json"
            )

        @self._mcp.tool
        async def list_school_vacation_periods(
            ctx: fastmcp.Context | None = None,
        ) -> list[dict]:
            """List tenant school vacation periods used by household scheduling."""
            await inject_tenant_uri(ctx)
            return [
                SchoolVacationPeriodSchema.model_validate(
                    period, from_attributes=True
                ).model_dump(mode="json")
                for period in await service.list_school_vacation_periods()
            ]

        @self._mcp.tool
        async def create_school_vacation_period(
            payload: SchoolVacationPeriodPayload,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Create a manual or official school vacation period for the tenant."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.create_school_vacation_period(payload.to_domain())
            return SchoolVacationPeriodSchema.model_validate(
                result, from_attributes=True
            ).model_dump(mode="json")

        @self._mcp.tool
        async def sync_official_school_vacation_periods(
            payload: SchoolVacationCalendarSyncSchema,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Fetch and idempotently synchronize the official French school vacation calendar."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            (
                zone,
                date_start,
                date_end,
                created,
                updated,
                deleted,
                periods,
            ) = await service.sync_official_school_vacation_periods(
                payload.school_zone,
                payload.date_start,
                payload.date_end,
            )
            return SchoolVacationCalendarSyncResultSchema(
                school_zone=zone,
                date_start=date_start,
                date_end=date_end,
                created=created,
                updated=updated,
                deleted=deleted,
                periods=[
                    SchoolVacationPeriodSchema.model_validate(
                        period, from_attributes=True
                    )
                    for period in periods
                ],
            ).model_dump(mode="json")

        @self._mcp.tool
        async def update_school_vacation_period(
            uuid: str,
            expected_version: int,
            payload: SchoolVacationPeriodPayload,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Update a school vacation period with optimistic locking."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            result = await service.update_school_vacation_period(
                to_uuid6(StdUUID(uuid)),
                payload.to_domain(),
                expected_version,
            )
            return SchoolVacationPeriodSchema.model_validate(
                result, from_attributes=True
            ).model_dump(mode="json")

        @self._mcp.tool
        async def delete_school_vacation_period(
            uuid: str,
            expected_version: int,
            ctx: fastmcp.Context | None = None,
        ) -> dict:
            """Delete a school vacation period."""
            await require_auth_mcp(ctx)
            await inject_tenant_uri(ctx)
            await service.delete_school_vacation_period(
                to_uuid6(StdUUID(uuid)), expected_version
            )
            return {"deleted": True}

        @self._mcp.tool
        async def find_recent_recipe_uuids(
            days: int = 30, ctx: fastmcp.Context | None = None
        ) -> list[str]:
            """Return recipe UUIDs used in recent confirmed/done plans."""
            await inject_tenant_uri(ctx)
            return [
                str(item) for item in await service.find_recent_recipe_uuids(days=days)
            ]
