import asyncio
import math
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator
from uuid6 import UUID as UUID7

from arclith import BaseService, Logger
from domain.exceptions import (
    HouseholdMemberNotFound,
    HouseholdMembershipAlreadyLinked,
    IngredientNotFound,
    InvalidMealPlanOperation,
    InvalidStatusTransition,
    MealPlanNotFound,
    MemberMealRoutineNotFound,
    OverlapWithConfirmedPlan,
    SchoolVacationCalendarUnavailable,
    SchoolVacationPeriodNotFound,
    VersionConflict,
)
from domain.models.enums import (
    DayOfWeek,
    HeadcountSource,
    MealItemType,
    MealPlanStatus,
    MemberRoutineExceptionKind,
    MemberRoutineSourceType,
    ScheduleMode,
    SchoolPeriodType,
    SchoolZone,
    SlotCode,
    VacationPeriodSource,
    WeekParity,
)
from domain.models.household_member import HouseholdMember
from domain.models.household_schedule import HouseholdSchedule, HouseholdScheduleRule
from domain.models.ingredient_snapshot import IngredientSnapshot
from domain.models.legacy_meal_plan_entry import LegacyMealPlanEntry
from domain.models.meal_item import MealItem
from domain.models.meal_plan import MealPlan
from domain.models.meal_slot import MealSlot
from domain.models.member_meal_routine import (
    MemberMealRoutine,
    MemberRoutineIngredient,
    MemberRoutineOccurrence,
    MemberRoutineOccurrenceException,
)
from domain.models.preparation_task import (
    PreparationPlanningWarning,
    PreparationTask,
    PreparationTaskKind,
    PreparationTaskProvenance,
    PreparationTaskStatus,
)
from domain.models.recipe_preparation import RecipePreparationProgress
from domain.models.recipe_snapshot import RecipeSnapshot
from domain.models.school_vacation_period import SchoolVacationPeriod
from domain.models.tenant_preferences import MealSlotDefinition, TenantPreferences
from domain.ports.output.household_schedule_repository import (
    HouseholdScheduleRepository,
)
from domain.ports.output.household_member_repository import HouseholdMemberRepository
from domain.ports.output.meal_plan_repository import MealPlanRepository
from domain.ports.output.member_meal_routine_repository import (
    MemberMealRoutineRepository,
)
from domain.ports.output.recipe_client import RecipeClient
from domain.ports.output.school_vacation_calendar_client import (
    SchoolVacationCalendarClient,
)
from domain.ports.output.school_vacation_period_repository import (
    SchoolVacationPeriodRepository,
)
from domain.ports.output.tenant_preferences_repository import (
    TenantPreferencesRepository,
)

PERPETUAL_CALENDAR_KIND = "perpetual_calendar"
PERPETUAL_CALENDAR_NAME = "Planning perpétuel"
DEFAULT_CALENDAR_DAYS = 15
DEFAULT_MAX_CALENDAR_DAYS = 366
SLOT_CREATING_OPERATIONS = {"set_headcount", "set_members", "add_item"}
LEGACY_LUNCH_SLOT_CODES = {"1", "lunch", "midi", "dej", "dejeuner", "déjeuner"}
LEGACY_DINNER_SLOT_CODES = {"3", "dinner", "soir", "diner", "dîner"}
DAY_OF_WEEK_BY_INDEX: tuple[DayOfWeek, ...] = (
    DayOfWeek.MONDAY,
    DayOfWeek.TUESDAY,
    DayOfWeek.WEDNESDAY,
    DayOfWeek.THURSDAY,
    DayOfWeek.FRIDAY,
    DayOfWeek.SATURDAY,
    DayOfWeek.SUNDAY,
)


def _repository_uuid(value: UUID) -> UUID7:
    return UUID7(str(value))


def _unit_token(value: str) -> str:
    """Return a comparison token while retaining the original unit for unknown values."""
    decomposed = unicodedata.normalize("NFD", value.strip().casefold())
    without_accents = "".join(
        char for char in decomposed if not unicodedata.combining(char)
    )
    return "".join(char for char in without_accents if char.isalnum())


def _normalise_shopping_unit(unit: str) -> tuple[str, float]:
    """Map deterministic unit aliases and physical conversions to shopping units.

    Ambiguous culinary quantities deliberately remain unchanged: a pinch, a
    generic unit, a bunch, and a piece are not safely convertible without an
    ingredient-specific rule.
    """
    cleaned = unit.strip()
    token = _unit_token(cleaned)

    if token in {"x", "piece"}:
        return "pièce", 1.0
    if token == "boite":
        return "boîte", 1.0
    if token == "gousse":
        return "gousse", 1.0
    if token in {"cac", "cc", "cuillereacafe"}:
        return "c. à café", 1.0
    if token in {"cas", "cs", "cuillereasoupe"}:
        return "c. à soupe", 1.0

    mass_factors = {"mg": 0.001, "g": 1.0, "kg": 1000.0}
    if token in mass_factors:
        return "g", mass_factors[token]

    volume_factors = {"ml": 0.1, "cl": 1.0, "l": 100.0, "litre": 100.0}
    if token in volume_factors:
        return "cl", volume_factors[token]

    return cleaned, 1.0


def _strip_slot_code(value: object) -> object:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        raise ValueError("slot_code cannot be empty")
    return stripped


class MealItemInput(BaseModel):
    uuid: UUID | None = None
    position: int | None = Field(None, ge=0)
    item_type: MealItemType
    headcount: int | None = Field(None, ge=1, le=99)
    member_ids: list[UUID] = Field(default_factory=list)
    recipe_uuid: UUID | None = None
    recipe_snapshot: RecipeSnapshot | None = None
    preparation_progress: RecipePreparationProgress | None = None
    service_time: time | None = None
    ingredient_uuid: UUID | None = None
    ingredient_name: str | None = None
    ingredient_quantity: float | None = Field(None, ge=0)
    ingredient_unit: str | None = None
    note: str | None = Field(None, max_length=500)
    legacy_id: int | None = None


class SlotPatchOperation(BaseModel):
    op: Literal[
        "set_headcount",
        "set_members",
        "add_item",
        "update_item",
        "remove_item",
        "reorder_items",
        "set_preparation_progress",
    ]
    slot_date: date
    slot_code: SlotCode = Field(..., min_length=1, max_length=80)
    headcount: int | None = Field(None, ge=0, le=20)
    member_ids: list[UUID] = Field(default_factory=list, max_length=20)
    item_uuid: UUID | None = None
    item: MealItemInput | None = None
    new_positions: dict[UUID, int] | None = None
    preparation_progress: RecipePreparationProgress | None = None

    @field_validator("slot_code", mode="before")
    @classmethod
    def strip_slot_code(cls, value: object) -> object:
        return _strip_slot_code(value)


class ItemRef(BaseModel):
    slot_date: date
    slot_code: SlotCode = Field(..., min_length=1, max_length=80)
    item_uuid: UUID

    @field_validator("slot_code", mode="before")
    @classmethod
    def strip_slot_code(cls, value: object) -> object:
        return _strip_slot_code(value)


class MealPlanService(BaseService[MealPlan]):
    def __init__(
        self,
        repository: MealPlanRepository,
        logger: Logger,
        retention_days: float | None = None,
        recipe_client: RecipeClient | None = None,
        tenant_preferences_repository: TenantPreferencesRepository | None = None,
        household_schedule_repository: HouseholdScheduleRepository | None = None,
        household_member_repository: HouseholdMemberRepository | None = None,
        member_meal_routine_repository: MemberMealRoutineRepository | None = None,
        school_vacation_period_repository: SchoolVacationPeriodRepository | None = None,
        school_vacation_calendar_client: SchoolVacationCalendarClient | None = None,
        max_calendar_days: int = DEFAULT_MAX_CALENDAR_DAYS,
    ) -> None:
        super().__init__(repository, logger, retention_days)
        self._meal_plan_repo = repository
        self._recipe_client = recipe_client
        self._tenant_preferences_repo = tenant_preferences_repository
        self._household_schedule_repo = household_schedule_repository
        self._household_member_repo = household_member_repository
        self._member_meal_routine_repo = member_meal_routine_repository
        self._school_vacation_period_repo = school_vacation_period_repository
        self._school_vacation_calendar_client = school_vacation_calendar_client
        if max_calendar_days < 1:
            raise ValueError("max_calendar_days must be greater than zero")
        self._max_calendar_days = max_calendar_days
        self._idempotency_cache: dict[str, MealPlan] = {}

    @property
    def meal_plan_repository(self) -> MealPlanRepository:
        return self._meal_plan_repo

    @property
    def tenant_preferences_repository(self) -> TenantPreferencesRepository | None:
        return self._tenant_preferences_repo

    @property
    def household_schedule_repository(self) -> HouseholdScheduleRepository | None:
        return self._household_schedule_repo

    @property
    def household_member_repository(self) -> HouseholdMemberRepository | None:
        return self._household_member_repo

    @property
    def member_meal_routine_repository(self) -> MemberMealRoutineRepository | None:
        return self._member_meal_routine_repo

    @property
    def school_vacation_period_repository(
        self,
    ) -> SchoolVacationPeriodRepository | None:
        return self._school_vacation_period_repo

    async def create(
        self, entity: MealPlan, idempotency_key: str | None = None
    ) -> MealPlan:
        if idempotency_key and idempotency_key in self._idempotency_cache:
            return self._idempotency_cache[idempotency_key]
        completed = await self._complete_plan_slots(entity)
        plan = await self._prepare_for_save(completed)
        plan = await self._reconcile_preparation_plan(plan)
        if plan.status == MealPlanStatus.CONFIRMED:
            await self._assert_no_confirmed_overlap(plan.date_start, plan.date_end)
        created = await super().create(plan)
        if idempotency_key:
            self._idempotency_cache[idempotency_key] = created
        return created

    async def read(self, uuid: UUID) -> MealPlan | None:
        plan = await super().read(_repository_uuid(uuid))
        if plan is None:
            return None
        plan = await self._apply_household_schedule(plan)
        plan = await self._apply_member_routines(plan)
        return self._with_snapshot_stale_warnings(
            await self._enrich_recipe_status(plan)
        )

    async def update(self, entity: MealPlan) -> MealPlan:
        return await self.update_with_expected(entity.uuid, entity, entity.version)

    async def update_with_expected(
        self, uuid: UUID, payload: MealPlan, expected_version: int
    ) -> MealPlan:
        existing = await self._get_existing(uuid)
        self._assert_version(existing, expected_version)
        plan = payload.model_copy(
            update={
                "uuid": existing.uuid,
                "created_at": existing.created_at,
                "created_by": existing.created_by,
                "migration_metadata": existing.migration_metadata,
                "version": existing.version,
            },
        )
        completed = await self._complete_plan_slots(plan)
        plan = await self._prepare_for_save(completed)
        plan = await self._reconcile_preparation_plan(plan)
        if plan.status == MealPlanStatus.CONFIRMED:
            await self._assert_no_confirmed_overlap(
                plan.date_start, plan.date_end, exclude_uuid=plan.uuid
            )
        updated = plan.model_copy(
            update={
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        return await self._meal_plan_repo.update(updated)

    async def patch_slots(
        self,
        uuid: UUID,
        operations: list[SlotPatchOperation],
        expected_version: int,
    ) -> MealPlan:
        existing = await self._get_existing(uuid)
        self._assert_version(existing, expected_version)
        self._assert_mutable(existing)
        slot_codes = await self._meal_slot_codes()
        slots = [slot.model_copy(deep=True) for slot in existing.slots]
        for operation in operations:
            if operation.op in SLOT_CREATING_OPERATIONS:
                self._assert_slot_date_inside_plan(existing, operation.slot_date)
                slot_index = self._find_slot_index_or_none(
                    slots, operation.slot_date, operation.slot_code
                )
                if slot_index is None:
                    self._assert_global_slot_code(operation.slot_code, slot_codes)
                    slot_index = self._append_slot(
                        slots, operation.slot_date, operation.slot_code
                    )
            else:
                slot_index = self._find_slot_index(
                    slots, operation.slot_date, operation.slot_code
                )
            slots = await self._apply_slot_operation(slots, slot_index, operation)

        updated = existing.model_copy(
            update={
                "slots": slots,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        updated = await self._complete_plan_slots(updated)
        updated = await self._reconcile_preparation_plan(updated)
        return await self._meal_plan_repo.update(updated)

    async def transition_status(
        self,
        uuid: UUID,
        target_status: MealPlanStatus,
        expected_version: int,
    ) -> MealPlan:
        existing = await self._get_existing(uuid)
        self._assert_version(existing, expected_version)
        allowed = {
            MealPlanStatus.DRAFT: {MealPlanStatus.CONFIRMED, MealPlanStatus.ABANDONED},
            MealPlanStatus.CONFIRMED: {MealPlanStatus.DONE, MealPlanStatus.ABANDONED},
            MealPlanStatus.DONE: set(),
            MealPlanStatus.ABANDONED: set(),
        }
        if target_status not in allowed[existing.status]:
            raise InvalidStatusTransition(
                f"{existing.status.value} -> {target_status.value} is not allowed"
            )
        if target_status == MealPlanStatus.CONFIRMED:
            await self._assert_no_confirmed_overlap(
                existing.date_start, existing.date_end, exclude_uuid=existing.uuid
            )
        updated = existing.model_copy(
            update={
                "status": target_status,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        updated = await self._reconcile_preparation_plan(updated)
        return await self._meal_plan_repo.update(updated)

    async def delete_with_expected(self, uuid: UUID, expected_version: int) -> None:
        existing = await self._get_existing(uuid)
        self._assert_version(existing, expected_version)
        if existing.status not in (MealPlanStatus.DRAFT, MealPlanStatus.ABANDONED):
            raise InvalidMealPlanOperation(
                "Only draft or abandoned meal plans can be deleted"
            )
        await self._meal_plan_repo.delete(_repository_uuid(uuid))

    async def delete(self, uuid: UUID, deleted_by: str | None = None) -> None:
        existing = await self._get_existing(uuid)
        await self.delete_with_expected(uuid, existing.version)

    async def refresh_recipe_snapshots(
        self,
        uuid: UUID,
        refs: list[ItemRef],
        expected_version: int,
    ) -> MealPlan:
        existing = await self._get_existing(uuid)
        self._assert_version(existing, expected_version)
        self._assert_mutable(existing)
        slots = [slot.model_copy(deep=True) for slot in existing.slots]
        for ref in refs:
            slot_index = self._find_slot_index(slots, ref.slot_date, ref.slot_code)
            slot = slots[slot_index]
            new_items: list[MealItem] = []
            for item in slot.items:
                if (
                    item.uuid == ref.item_uuid
                    and item.item_type == MealItemType.RECIPE
                    and item.recipe_uuid is not None
                ):
                    snapshot = await self._get_recipe_snapshot(item.recipe_uuid)
                    new_items.append(
                        item.model_copy(
                            update={
                                "recipe_snapshot": snapshot,
                                "recipe_status": None,
                                "recipe_modified": False,
                            }
                        )
                    )
                else:
                    new_items.append(item)
            slots[slot_index] = slot.model_copy(update={"items": new_items})
        updated = existing.model_copy(
            update={
                "slots": slots,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        updated = await self._reconcile_preparation_plan(updated)
        return await self._meal_plan_repo.update(updated)

    async def find_page_filtered(
        self,
        *,
        status: MealPlanStatus | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        offset: int = 0,
        limit: int | None = None,
    ) -> tuple[list[MealPlan], int]:
        return await self._meal_plan_repo.find_page_filtered(
            status=status,
            date_from=date_from,
            date_to=date_to,
            offset=offset,
            limit=limit,
        )

    async def find_by_name(self, name: str) -> list[MealPlan]:
        return await self._meal_plan_repo.find_by_name(name)

    async def find_recent_recipe_uuids(self, days: int = 30) -> set[UUID]:
        return await self._meal_plan_repo.find_recent_recipe_uuids(
            date.today() - timedelta(days=days)
        )

    async def get_calendar(
        self,
        date_start: date | None = None,
        date_end: date | None = None,
    ) -> MealPlan:
        range_start, range_end = self._resolve_calendar_range(date_start, date_end)
        plan = await self._get_or_create_perpetual_plan(range_start, range_end)
        projected = await self._project_plan_to_range(plan, range_start, range_end)
        return projected

    async def patch_calendar(
        self,
        operations: list[SlotPatchOperation],
        *,
        expected_version: int | None = None,
        date_start: date | None = None,
        date_end: date | None = None,
    ) -> MealPlan:
        if not operations:
            return await self.get_calendar(date_start, date_end)

        operation_dates = [operation.slot_date for operation in operations]
        range_start, range_end = self._resolve_calendar_range(
            date_start or min(operation_dates),
            date_end or max(operation_dates),
        )
        existing = await self._get_or_create_perpetual_plan(range_start, range_end)
        # Perpetual calendar edits are operation-scoped. A global ETag would
        # reject independent cell edits after any other calendar change.
        _ = expected_version
        self._assert_mutable(existing)

        slot_codes = await self._meal_slot_codes()
        slots = [slot.model_copy(deep=True) for slot in existing.slots]
        for operation in operations:
            if operation.op in SLOT_CREATING_OPERATIONS:
                slot_index = self._find_slot_index_or_none(
                    slots, operation.slot_date, operation.slot_code
                )
                if slot_index is None:
                    self._assert_global_slot_code(operation.slot_code, slot_codes)
                    slot_index = self._append_slot(
                        slots, operation.slot_date, operation.slot_code
                    )
            else:
                slot_index = self._find_slot_index(
                    slots, operation.slot_date, operation.slot_code
                )
            slots = await self._apply_slot_operation(slots, slot_index, operation)

        persisted_slots = self._persistable_calendar_slots(slots)
        storage_start, storage_end = self._calendar_storage_bounds(
            persisted_slots,
            fallback_start=range_start,
            fallback_end=range_end,
        )
        updated = existing.model_copy(
            update={
                "date_start": storage_start,
                "date_end": storage_end,
                "slots": persisted_slots,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        updated = await self._reconcile_preparation_plan(updated)
        persisted = await self._meal_plan_repo.update(updated)
        projected = await self._project_plan_to_range(persisted, range_start, range_end)
        return projected

    async def get_tenant_preferences(self) -> TenantPreferences:
        if self._tenant_preferences_repo is None:
            return TenantPreferences()
        preferences = await self._tenant_preferences_repo.get_singleton()
        if preferences is not None:
            return preferences
        return await self._tenant_preferences_repo.save_singleton(TenantPreferences())

    async def update_tenant_preferences(
        self,
        preferences: TenantPreferences,
        expected_version: int,
    ) -> TenantPreferences:
        existing = await self.get_tenant_preferences()
        self._assert_version(existing, expected_version)
        existing_slots = {slot.code: slot for slot in existing.meal_slots}
        meal_slots = [
            slot.model_copy(update={
                "preparation_minutes": existing_slots[slot.code].preparation_minutes,
            })
            if "preparation_minutes" not in slot.model_fields_set and slot.code in existing_slots
            else slot
            for slot in preferences.meal_slots
        ]
        updated = preferences.model_copy(
            update={
                "meal_slots": meal_slots,
                "uuid": existing.uuid,
                "created_at": existing.created_at,
                "created_by": existing.created_by,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        if self._tenant_preferences_repo is None:
            saved = updated
        else:
            saved = await self._tenant_preferences_repo.save_singleton(updated)
        await self._reconcile_all_preparation_plans(saved)
        return saved

    async def preview_recipe_preparation(
        self,
        *,
        recipe_uuid: UUID,
        slot_date: date,
        slot_code: SlotCode,
        headcount: int,
        service_time: time | None = None,
    ) -> tuple[datetime, list[PreparationTask], list[PreparationPlanningWarning]]:
        snapshot = await self._get_recipe_snapshot(recipe_uuid)
        plan_uuid = UUID7(
            str(
                uuid5(
                    NAMESPACE_URL,
                    f"preparation-preview:{recipe_uuid}:{slot_date.isoformat()}:{slot_code}:{service_time}:{headcount}",
                )
            )
        )
        item = MealItem(
            uuid=uuid5(NAMESPACE_URL, f"preparation-preview-item:{plan_uuid}"),
            position=0,
            item_type=MealItemType.RECIPE,
            headcount=headcount,
            recipe_uuid=recipe_uuid,
            recipe_snapshot=snapshot,
            service_time=service_time,
        )
        preview = MealPlan(
            uuid=plan_uuid,
            name="Aperçu des préparations",
            date_start=slot_date,
            date_end=slot_date,
            slots=[
                MealSlot(
                    date=slot_date,
                    slot_code=slot_code,
                    headcount=headcount,
                    items=[item],
                )
            ],
        )
        reconciled = await self._reconcile_preparation_plan(preview)
        reconciled_item = reconciled.slots[0].items[0]
        if reconciled_item.service_at is None:
            raise InvalidMealPlanOperation(
                "L'heure de service ne peut pas être calculée pour ce repas."
            )
        return (
            reconciled_item.service_at,
            reconciled.preparation_tasks,
            reconciled.preparation_warnings,
        )

    async def list_preparation_tasks(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        status: PreparationTaskStatus | None = None,
    ) -> list[tuple[PreparationTask, int]]:
        records: list[tuple[PreparationTask, int]] = []
        zone = ZoneInfo((await self.get_tenant_preferences()).timezone)
        for plan in await self._meal_plan_repo.find_all():
            if plan.is_deleted:
                continue
            for task in plan.preparation_tasks:
                local_date = task.scheduled_at.astimezone(zone).date()
                if date_from is not None and local_date < date_from:
                    continue
                if date_to is not None and local_date > date_to:
                    continue
                if status is not None and task.status != status:
                    continue
                records.append((task, plan.version))
        return sorted(
            records,
            key=lambda record: (record[0].scheduled_at, record[0].label.casefold()),
        )

    async def list_preparation_warnings(self) -> list[PreparationPlanningWarning]:
        warnings: list[PreparationPlanningWarning] = []
        for plan in await self._meal_plan_repo.find_all():
            if plan.is_deleted:
                continue
            enriched = self._with_snapshot_stale_warnings(
                await self._enrich_recipe_status(plan)
            )
            warnings.extend(enriched.preparation_warnings)
        return sorted(
            warnings,
            key=lambda warning: (
                warning.target_meal_at or datetime.max.replace(tzinfo=timezone.utc),
                warning.code,
            ),
        )

    async def update_preparation_task(
        self,
        task_uuid: UUID,
        *,
        expected_plan_version: int,
        status: PreparationTaskStatus | None = None,
        scheduled_at: datetime | None = None,
        revert_to_calculated: bool = False,
    ) -> tuple[PreparationTask, int]:
        for plan in await self._meal_plan_repo.find_all():
            if plan.is_deleted:
                continue
            task_index = next(
                (
                    index
                    for index, task in enumerate(plan.preparation_tasks)
                    if task.uuid == task_uuid
                ),
                None,
            )
            if task_index is None:
                continue
            self._assert_version(plan, expected_plan_version)
            task = plan.preparation_tasks[task_index]
            updates: dict[str, object] = {}
            if revert_to_calculated:
                updates.update(
                    scheduled_at=task.calculated_scheduled_at,
                    manual_override=False,
                )
            elif scheduled_at is not None:
                if scheduled_at.utcoffset() is None:
                    raise InvalidMealPlanOperation(
                        "scheduled_at must be timezone-aware"
                    )
                updates.update(
                    scheduled_at=scheduled_at.astimezone(timezone.utc),
                    manual_override=True,
                )
            if status is not None:
                updates["status"] = status
                updates["completed_at"] = (
                    datetime.now(timezone.utc)
                    if status == PreparationTaskStatus.COMPLETED
                    else None
                )
                updates["cancelled_at"] = (
                    datetime.now(timezone.utc)
                    if status == PreparationTaskStatus.CANCELLED
                    else None
                )
            updated_task = PreparationTask.model_validate(
                {**task.model_dump(), **updates}
            )
            tasks = list(plan.preparation_tasks)
            tasks[task_index] = updated_task
            slots = (
                self._sync_task_with_recipe_preparation(
                    plan.slots,
                    tasks,
                    updated_task,
                )
                if status is not None
                else plan.slots
            )
            updated_plan = plan.model_copy(
                update={
                    "preparation_tasks": tasks,
                    "slots": slots,
                    "version": plan.version + 1,
                    "updated_at": datetime.now(timezone.utc),
                },
            )
            await self._meal_plan_repo.update(updated_plan)
            return updated_task, updated_plan.version
        raise InvalidMealPlanOperation(f"preparation task {task_uuid} not found")

    @staticmethod
    def _sync_task_with_recipe_preparation(
        slots: list[MealSlot],
        tasks: list[PreparationTask],
        updated_task: PreparationTask,
    ) -> list[MealSlot]:
        """Reflect a backplanning task in the matching recipe preparation step."""
        item_uuid = updated_task.source_meal_item_uuid
        step_uuid = updated_task.source_step_uuid
        if item_uuid is None or step_uuid is None:
            return slots

        step_id = f"step:{step_uuid}"
        step_is_completed = any(
            task.source_meal_item_uuid == item_uuid
            and task.source_step_uuid == step_uuid
            and task.status == PreparationTaskStatus.COMPLETED
            for task in tasks
        )
        updated_slots: list[MealSlot] = []
        for slot in slots:
            updated_items: list[MealItem] = []
            slot_changed = False
            for item in slot.items:
                if item.uuid != item_uuid or item.item_type != MealItemType.RECIPE:
                    updated_items.append(item)
                    continue

                progress = item.preparation_progress or RecipePreparationProgress(
                    target_servings=(
                        len(item.member_ids)
                        or item.headcount
                        or (item.recipe_snapshot.servings_default if item.recipe_snapshot else 1)
                    )
                )
                completed_step_ids = list(progress.completed_step_ids)
                if step_is_completed and step_id not in completed_step_ids:
                    completed_step_ids.append(step_id)
                elif not step_is_completed:
                    completed_step_ids = [
                        candidate
                        for candidate in completed_step_ids
                        if candidate != step_id
                    ]
                updated_items.append(item.model_copy(update={
                    "preparation_progress": progress.model_copy(update={
                        "completed_step_ids": completed_step_ids,
                    }),
                }))
                slot_changed = True
            updated_slots.append(
                slot.model_copy(update={"items": updated_items})
                if slot_changed
                else slot
            )
        return updated_slots

    async def reconcile_preparation_tasks(
        self, uuid: UUID, expected_version: int
    ) -> MealPlan:
        existing = await self._get_existing(uuid)
        self._assert_version(existing, expected_version)
        reconciled = await self._reconcile_preparation_plan(existing)
        if (
            reconciled.slots == existing.slots
            and reconciled.preparation_tasks == existing.preparation_tasks
            and reconciled.preparation_warnings == existing.preparation_warnings
        ):
            return existing
        updated = reconciled.model_copy(
            update={
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        return await self._meal_plan_repo.update(updated)

    async def get_household_schedule(
        self,
    ) -> tuple[HouseholdSchedule, list[HouseholdScheduleRule]]:
        if self._household_schedule_repo is None:
            return HouseholdSchedule(), []
        schedule = await self._household_schedule_repo.get_singleton()
        if schedule is None:
            schedule = await self._household_schedule_repo.save_singleton(
                HouseholdSchedule()
            )
        elif schedule.schedule_mode != ScheduleMode.MEMBERS:
            schedule = schedule.model_copy(
                update={"schedule_mode": ScheduleMode.MEMBERS}
            )
        rules = await self._household_schedule_repo.list_rules(schedule.uuid)
        return schedule, rules

    async def update_household_schedule(
        self,
        schedule: HouseholdSchedule,
        rules: list[HouseholdScheduleRule],
        expected_version: int,
    ) -> tuple[HouseholdSchedule, list[HouseholdScheduleRule]]:
        existing, _ = await self.get_household_schedule()
        self._assert_version(existing, expected_version)
        await self._assert_household_schedule_rules_are_valid(rules)
        updated = schedule.model_copy(
            update={
                "uuid": existing.uuid,
                "created_at": existing.created_at,
                "created_by": existing.created_by,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        normalized_rules = await self._normalize_household_schedule_rules(
            existing.uuid, rules
        )
        if self._household_schedule_repo is None:
            return updated, normalized_rules
        saved_schedule = await self._household_schedule_repo.save_singleton(updated)
        saved_rules = await self._household_schedule_repo.replace_rules(
            saved_schedule.uuid, normalized_rules
        )
        return saved_schedule, saved_rules

    async def update_household_school_zone(
        self,
        school_zone: SchoolZone | None,
        expected_version: int,
    ) -> HouseholdSchedule:
        existing, _ = await self.get_household_schedule()
        self._assert_version(existing, expected_version)
        updated = existing.model_copy(
            update={
                "school_zone": school_zone,
                "schedule_mode": ScheduleMode.MEMBERS,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        if self._household_schedule_repo is None:
            return updated
        return await self._household_schedule_repo.save_singleton(updated)

    async def list_household_members(self) -> list[HouseholdMember]:
        if self._household_member_repo is None:
            return []
        return await self._household_member_repo.list_all()

    async def create_household_member(self, member: HouseholdMember) -> HouseholdMember:
        if self._household_member_repo is None:
            return member
        for existing in await self._household_member_repo.list_all():
            if self._same_household_member_creation(existing, member):
                return existing
        return await self._household_member_repo.save(member)

    @staticmethod
    def _same_household_member_creation(
        existing: HouseholdMember,
        requested: HouseholdMember,
    ) -> bool:
        """Recognize an exact replay without conflating distinct homonyms."""
        return (
            existing.name.casefold() == requested.name.casefold()
            and existing.member_type is requested.member_type
            and existing.gender is requested.gender
            and existing.birth_year == requested.birth_year
            and existing.color.casefold() == requested.color.casefold()
        )

    async def update_household_member(
        self,
        uuid: UUID,
        member: HouseholdMember,
        expected_version: int,
    ) -> HouseholdMember:
        existing = await self._get_existing_household_member(uuid)
        self._assert_version(existing, expected_version)
        updated = member.model_copy(
            update={
                "uuid": existing.uuid,
                "created_at": existing.created_at,
                "created_by": existing.created_by,
                "avatar_data": existing.avatar_data,
                "membership_id": existing.membership_id,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        if self._household_member_repo is None:
            return updated
        return await self._household_member_repo.save(updated)

    async def link_household_membership(
        self,
        uuid: UUID,
        membership_id: UUID | None,
        expected_version: int,
    ) -> HouseholdMember:
        existing = await self._get_existing_household_member(uuid)
        self._assert_version(existing, expected_version)
        if membership_id is not None and self._household_member_repo is not None:
            linked = await self._household_member_repo.find_by_membership_id(
                membership_id
            )
            if linked is not None and linked.uuid != existing.uuid:
                raise HouseholdMembershipAlreadyLinked(
                    "Ce membership est déjà lié à une personne du foyer"
                )
        updated = existing.model_copy(
            update={
                "membership_id": membership_id,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        if self._household_member_repo is None:
            return updated
        return await self._household_member_repo.save(updated)

    async def update_household_member_avatar(
        self,
        uuid: UUID,
        avatar_data: str,
        expected_version: int,
    ) -> HouseholdMember:
        existing = await self._get_existing_household_member(uuid)
        self._assert_version(existing, expected_version)
        updated = existing.model_copy(
            update={
                "avatar_data": avatar_data,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        if self._household_member_repo is None:
            return updated
        return await self._household_member_repo.save(updated)

    async def delete_household_member(self, uuid: UUID, expected_version: int) -> None:
        existing = await self._get_existing_household_member(uuid)
        self._assert_version(existing, expected_version)
        if self._household_member_repo is not None:
            await self._household_member_repo.delete(uuid)

    async def list_member_meal_routines(
        self, member_id: UUID | None = None
    ) -> list[MemberMealRoutine]:
        if self._member_meal_routine_repo is None:
            return []
        return await self._member_meal_routine_repo.list_all(member_id)

    async def get_member_meal_routine(self, uuid: UUID) -> MemberMealRoutine:
        return await self._get_existing_member_meal_routine(uuid)

    async def create_member_meal_routine(
        self, routine: MemberMealRoutine
    ) -> MemberMealRoutine:
        normalized = await self._normalize_member_meal_routine(routine)
        if self._member_meal_routine_repo is None:
            return normalized
        return await self._member_meal_routine_repo.create(normalized)

    async def update_member_meal_routine(
        self,
        uuid: UUID,
        routine: MemberMealRoutine,
        expected_version: int,
    ) -> MemberMealRoutine:
        existing = await self._get_existing_member_meal_routine(uuid)
        self._assert_version(existing, expected_version)
        slot_changed = routine.slot_code != existing.slot_code
        source_changed = self._member_routine_source_changed(existing, routine)
        candidate = routine.model_copy(
            update={
                "uuid": existing.uuid,
                "created_at": existing.created_at,
                "created_by": existing.created_by,
                "exceptions": [] if slot_changed else existing.exceptions,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        if not source_changed:
            candidate = self._with_preserved_member_routine_source(existing, candidate)
        normalized = await self._normalize_member_meal_routine(
            candidate, refresh_source=source_changed
        )
        if self._member_meal_routine_repo is None:
            return normalized
        return await self._member_meal_routine_repo.save(normalized, expected_version)

    async def delete_member_meal_routine(
        self, uuid: UUID, expected_version: int
    ) -> None:
        existing = await self._get_existing_member_meal_routine(uuid)
        self._assert_version(existing, expected_version)
        if self._member_meal_routine_repo is not None:
            await self._member_meal_routine_repo.delete_with_expected(
                uuid, expected_version
            )

    async def skip_member_routine_occurrence(
        self,
        uuid: UUID,
        occurrence_date: date,
        expected_version: int,
        reason: str | None = None,
    ) -> tuple[MemberMealRoutine, MemberRoutineOccurrenceException]:
        existing = await self._get_existing_member_meal_routine(uuid)
        self._assert_version(existing, expected_version)
        for exception in existing.exceptions:
            if (
                exception.occurrence_date == occurrence_date
                and exception.slot_code == existing.slot_code
            ):
                return existing, exception

        exception = MemberRoutineOccurrenceException(
            uuid=uuid5(
                NAMESPACE_URL,
                f"member-routine-exception:{existing.uuid}:{occurrence_date}:{existing.slot_code}",
            ),
            occurrence_date=occurrence_date,
            slot_code=existing.slot_code,
            kind=MemberRoutineExceptionKind.SKIP,
            reason=reason,
        )
        updated = existing.model_copy(
            update={
                "exceptions": [*existing.exceptions, exception],
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        if self._member_meal_routine_repo is not None:
            updated = await self._member_meal_routine_repo.save(
                updated, expected_version
            )
        return updated, exception

    async def restore_member_routine_occurrence(
        self,
        uuid: UUID,
        occurrence_date: date,
        expected_version: int,
    ) -> MemberMealRoutine:
        existing = await self._get_existing_member_meal_routine(uuid)
        self._assert_version(existing, expected_version)
        exceptions = [
            exception
            for exception in existing.exceptions
            if not (
                exception.occurrence_date == occurrence_date
                and exception.slot_code == existing.slot_code
            )
        ]
        if len(exceptions) == len(existing.exceptions):
            return existing
        updated = existing.model_copy(
            update={
                "exceptions": exceptions,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        if self._member_meal_routine_repo is None:
            return updated
        return await self._member_meal_routine_repo.save(updated, expected_version)

    async def refresh_member_meal_routine_source(
        self,
        uuid: UUID,
        expected_version: int,
    ) -> MemberMealRoutine:
        existing = await self._get_existing_member_meal_routine(uuid)
        self._assert_version(existing, expected_version)
        refreshed = await self._normalize_member_meal_routine(
            existing.model_copy(
                update={
                    "version": existing.version + 1,
                    "updated_at": datetime.now(timezone.utc),
                },
            ),
            refresh_source=True,
        )
        if self._member_meal_routine_repo is None:
            return refreshed
        return await self._member_meal_routine_repo.save(refreshed, expected_version)

    async def preview_member_meal_routine(
        self,
        uuid: UUID,
        date_start: date,
        date_end: date,
    ) -> dict:
        self._assert_calendar_range(
            date_start, date_end, end_field="date_end", start_field="date_start"
        )
        routine = await self._get_existing_member_meal_routine(uuid)
        calendar = await self.get_calendar(date_start, date_end)
        plan = calendar.model_copy(
            update={
                "name": f"Aperçu — {routine.label}"[:120],
                "slots": [
                    slot.model_copy(update={"items": [], "routine_occurrences": []})
                    for slot in calendar.slots
                ],
            },
        )
        plan = await self._apply_member_routines(plan, routines=[routine])
        occurrences = [
            occurrence for slot in plan.slots for occurrence in slot.routine_occurrences
        ]
        return {
            "routine_uuid": str(routine.uuid),
            "member_id": str(routine.member_id),
            "period": {"start": date_start.isoformat(), "end": date_end.isoformat()},
            "occurrences_count": len(occurrences),
            "occurrences": [
                occurrence.model_dump(mode="json") for occurrence in occurrences
            ],
            "shopping_projection": self._build_projection_for_plan(plan),
        }

    async def list_school_vacation_periods(self) -> list[SchoolVacationPeriod]:
        if self._school_vacation_period_repo is None:
            return []
        periods = [
            period
            for period in await self._school_vacation_period_repo.find_all()
            if not period.is_deleted
        ]
        periods.sort(
            key=lambda period: (period.start_date, period.end_date, period.name)
        )
        return periods

    async def create_school_vacation_period(
        self, period: SchoolVacationPeriod
    ) -> SchoolVacationPeriod:
        if self._school_vacation_period_repo is None:
            return period
        return await self._school_vacation_period_repo.create(period)

    async def update_school_vacation_period(
        self,
        uuid: UUID,
        period: SchoolVacationPeriod,
        expected_version: int,
    ) -> SchoolVacationPeriod:
        existing = await self._get_existing_school_vacation_period(uuid)
        self._assert_version(existing, expected_version)
        updated = period.model_copy(
            update={
                "uuid": existing.uuid,
                "created_at": existing.created_at,
                "created_by": existing.created_by,
                "version": existing.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        if self._school_vacation_period_repo is None:
            return updated
        return await self._school_vacation_period_repo.update(updated)

    async def delete_school_vacation_period(
        self, uuid: UUID, expected_version: int
    ) -> None:
        existing = await self._get_existing_school_vacation_period(uuid)
        self._assert_version(existing, expected_version)
        if self._school_vacation_period_repo is None:
            return
        await self._school_vacation_period_repo.delete(_repository_uuid(uuid))

    async def sync_official_school_vacation_periods(
        self,
        school_zone: SchoolZone | None = None,
        date_start: date | None = None,
        date_end: date | None = None,
    ) -> tuple[SchoolZone, date, date, int, int, int, list[SchoolVacationPeriod]]:
        schedule, _ = await self.get_household_schedule()
        resolved_zone, range_start, range_end = self._resolve_official_calendar_request(
            school_zone or schedule.school_zone,
            date_start,
            date_end,
        )
        incoming = await self._fetch_official_school_vacation_periods(
            resolved_zone, range_start, range_end
        )
        if self._school_vacation_period_repo is None:
            return resolved_zone, range_start, range_end, len(incoming), 0, 0, incoming

        existing = await self._list_official_school_vacation_periods(
            resolved_zone, range_start, range_end
        )
        (
            created_count,
            updated_count,
            stale_periods,
            synced_periods,
        ) = await self._reconcile_official_school_vacation_periods(incoming, existing)
        return (
            resolved_zone,
            range_start,
            range_end,
            created_count,
            updated_count,
            len(stale_periods),
            synced_periods,
        )

    @staticmethod
    def _resolve_official_calendar_request(
        school_zone: SchoolZone | None,
        date_start: date | None,
        date_end: date | None,
    ) -> tuple[SchoolZone, date, date]:
        if school_zone is None:
            raise InvalidMealPlanOperation(
                "Une zone scolaire doit être définie avant de récupérer le calendrier officiel."
            )
        range_start = date_start or date(date.today().year, 1, 1)
        range_end = date_end or date(date.today().year + 2, 12, 31)
        if range_end < range_start:
            raise InvalidMealPlanOperation(
                "date_end must be greater than or equal to date_start"
            )
        return school_zone, range_start, range_end

    async def _fetch_official_school_vacation_periods(
        self,
        school_zone: SchoolZone,
        date_start: date,
        date_end: date,
    ) -> list[SchoolVacationPeriod]:
        if self._school_vacation_calendar_client is None:
            raise InvalidMealPlanOperation(
                "Le client du calendrier officiel n'est pas configuré."
            )
        periods = await self._school_vacation_calendar_client.fetch_periods(
            school_zone, date_start, date_end
        )
        if not periods:
            raise SchoolVacationCalendarUnavailable(
                "Le calendrier officiel n'a retourné aucune période pour la zone et les dates demandées."
            )
        return periods

    async def _list_official_school_vacation_periods(
        self,
        school_zone: SchoolZone,
        date_start: date,
        date_end: date,
    ) -> list[SchoolVacationPeriod]:
        if self._school_vacation_period_repo is None:
            return []
        return [
            period
            for period in await self._school_vacation_period_repo.find_all()
            if not period.is_deleted
            and period.source == VacationPeriodSource.OFFICIAL
            and period.school_zone == school_zone
            and period.end_date >= date_start
            and period.start_date <= date_end
        ]

    async def _reconcile_official_school_vacation_periods(
        self,
        incoming: list[SchoolVacationPeriod],
        existing: list[SchoolVacationPeriod],
    ) -> tuple[int, int, list[SchoolVacationPeriod], list[SchoolVacationPeriod]]:
        remaining_by_name: dict[str, list[SchoolVacationPeriod]] = {}
        for period in existing:
            remaining_by_name.setdefault(period.name, []).append(period)

        created_count = 0
        updated_count = 0
        synced_periods: list[SchoolVacationPeriod] = []
        matched_uuids: set[UUID] = set()
        for period in incoming:
            (
                synced,
                was_created,
                was_updated,
            ) = await self._upsert_official_school_vacation_period(
                period,
                remaining_by_name.get(period.name, []),
                matched_uuids,
            )
            synced_periods.append(synced)
            matched_uuids.add(synced.uuid)
            created_count += int(was_created)
            updated_count += int(was_updated)

        stale_periods = [
            period for period in existing if period.uuid not in matched_uuids
        ]
        if self._school_vacation_period_repo is not None:
            for period in stale_periods:
                await self._school_vacation_period_repo.delete(period.uuid)

        synced_periods.sort(
            key=lambda period: (period.start_date, period.end_date, period.name)
        )
        return created_count, updated_count, stale_periods, synced_periods

    async def _upsert_official_school_vacation_period(
        self,
        incoming: SchoolVacationPeriod,
        candidates: list[SchoolVacationPeriod],
        matched_uuids: set[UUID],
    ) -> tuple[SchoolVacationPeriod, bool, bool]:
        exact = next(
            (
                candidate
                for candidate in candidates
                if candidate.start_date == incoming.start_date
                and candidate.end_date == incoming.end_date
            ),
            None,
        )
        if exact is not None:
            return exact, False, False

        candidate = next(
            (item for item in candidates if item.uuid not in matched_uuids), None
        )
        if candidate is None:
            if self._school_vacation_period_repo is None:
                return incoming, True, False
            return await self._school_vacation_period_repo.create(incoming), True, False

        updated = incoming.model_copy(
            update={
                "uuid": candidate.uuid,
                "created_at": candidate.created_at,
                "created_by": candidate.created_by,
                "version": candidate.version + 1,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        if self._school_vacation_period_repo is None:
            return updated, False, True
        return await self._school_vacation_period_repo.update(updated), False, True

    async def build_shopping_projection(self, uuid: UUID) -> dict:
        plan = await self._get_existing(uuid)
        plan = await self._apply_household_schedule(plan)
        plan = await self._apply_member_routines(plan)
        return self._build_projection_for_plan(plan)

    async def build_calendar_shopping_projection(
        self,
        date_start: date | None = None,
        date_end: date | None = None,
    ) -> dict:
        range_start, range_end = self._resolve_calendar_range(date_start, date_end)
        plan = await self._get_or_create_perpetual_plan(range_start, range_end)
        projected = await self._project_plan_to_range(
            plan,
            range_start,
            range_end,
            hydrate_legacy_recipes=True,
        )
        return self._build_projection_for_plan(projected)

    def _build_projection_for_plan(self, plan: MealPlan) -> dict:
        generated_at = datetime.now(timezone.utc).isoformat()
        grouped: dict[tuple[str, str], dict] = {}
        warnings: list[dict] = []
        units_by_ingredient: dict[str, set[str]] = {}

        for slot in plan.slots:
            for item in slot.items:
                self._add_manual_item_to_projection(
                    item,
                    slot=slot,
                    grouped=grouped,
                    warnings=warnings,
                    units_by_ingredient=units_by_ingredient,
                )

            for occurrence in slot.routine_occurrences:
                self._add_member_routine_occurrence_to_projection(
                    occurrence,
                    grouped=grouped,
                    warnings=warnings,
                    units_by_ingredient=units_by_ingredient,
                )

        for ingredient_uuid, units in units_by_ingredient.items():
            if len(units) > 1:
                warnings.append(
                    {
                        "code": "unit_mismatch",
                        "ingredient_uuid": ingredient_uuid,
                        "details": " vs ".join(sorted(units)),
                    },
                )

        headcount_days = sum(
            self._slot_projection_headcount(slot) for slot in plan.slots
        )
        groups = {item["group"] for item in grouped.values() if item.get("group")}
        return {
            "meal_plan_uuid": str(plan.uuid),
            "period": {
                "start": plan.date_start.isoformat(),
                "end": plan.date_end.isoformat(),
            },
            "generated_at": generated_at,
            "totals": {
                "headcount_days": headcount_days,
                "ingredients_count": len(grouped),
                "groups_count": len(groups),
            },
            "ingredients": list(grouped.values()),
            "warnings": warnings,
        }

    @staticmethod
    def _add_manual_item_to_projection(
        item: MealItem,
        *,
        slot: MealSlot,
        grouped: dict[tuple[str, str], dict],
        warnings: list[dict],
        units_by_ingredient: dict[str, set[str]],
    ) -> None:
        if item.item_type == MealItemType.RECIPE and item.recipe_snapshot is not None:
            headcount = MealPlanService._item_headcount(
                item,
                slot.headcount,
                item.recipe_snapshot.servings_default,
            )
            scale_factor = headcount / item.recipe_snapshot.servings_default
            for ingredient in item.recipe_snapshot.ingredients:
                if ingredient.quantity is None or ingredient.unit is None:
                    missing = "quantity" if ingredient.quantity is None else "unit"
                    MealPlanService._append_projection_warning_once(
                        warnings,
                        {
                            "code": f"missing_{missing}",
                            "status": "to_check",
                            "ingredient_uuid": str(ingredient.ingredient_uuid),
                            "details": "La recette contient un ingrédient incomplet, exclu de la projection.",
                        },
                    )
                    continue
                unit, conversion_factor = _normalise_shopping_unit(ingredient.unit)
                key = (str(ingredient.ingredient_uuid), unit)
                units_by_ingredient.setdefault(key[0], set()).add(unit)
                entry = grouped.setdefault(
                    key,
                    {
                        "ingredient_uuid": str(ingredient.ingredient_uuid),
                        "name": ingredient.name,
                        "group": ingredient.group,
                        "rayon": ingredient.rayon,
                        "supplier_uuid": str(ingredient.supplier_uuid)
                        if ingredient.supplier_uuid is not None
                        else None,
                        "season_months": ingredient.season_months,
                        "lines": [],
                        "aggregated": {"quantity": 0.0, "unit": unit},
                    },
                )
                scaled_quantity = ingredient.quantity * scale_factor * conversion_factor
                entry["lines"].append(
                    {
                        "source_type": "recipe",
                        "source_uuid": str(item.uuid),
                        "slot_date": slot.date.isoformat(),
                        "slot_code": slot.slot_code,
                        "scaled_quantity": scaled_quantity,
                        "unit": unit,
                        "scale_factor": scale_factor,
                        "headcount": headcount,
                    },
                )
                entry["aggregated"]["quantity"] += scaled_quantity
            return

        if (
            item.item_type != MealItemType.INGREDIENT
            or item.ingredient_uuid is None
            or not item.ingredient_unit
        ):
            return
        headcount = MealPlanService._item_headcount(item, slot.headcount, 1)
        unit, conversion_factor = _normalise_shopping_unit(item.ingredient_unit)
        key = (str(item.ingredient_uuid), unit)
        units_by_ingredient.setdefault(key[0], set()).add(unit)
        entry = grouped.setdefault(
            key,
            {
                "ingredient_uuid": str(item.ingredient_uuid),
                "name": item.ingredient_name,
                "group": None,
                "rayon": None,
                "supplier_uuid": None,
                "season_months": [],
                "lines": [],
                "aggregated": {"quantity": 0.0, "unit": unit},
            },
        )
        quantity = (item.ingredient_quantity or 0) * headcount * conversion_factor
        entry["lines"].append(
            {
                "source_type": "ingredient",
                "source_uuid": str(item.uuid),
                "slot_date": slot.date.isoformat(),
                "slot_code": slot.slot_code,
                "scaled_quantity": quantity,
                "unit": unit,
                "scale_factor": headcount,
                "headcount": headcount,
            },
        )
        entry["aggregated"]["quantity"] += quantity

    @staticmethod
    def _add_member_routine_occurrence_to_projection(
        occurrence: MemberRoutineOccurrence,
        *,
        grouped: dict[tuple[str, str], dict],
        warnings: list[dict],
        units_by_ingredient: dict[str, set[str]],
    ) -> None:
        if occurrence.source_type == MemberRoutineSourceType.RECIPE:
            snapshot = occurrence.recipe_snapshot
            if snapshot is None:
                MealPlanService._append_projection_warning_once(
                    warnings,
                    {
                        "code": "missing_recipe_snapshot",
                        "status": "to_check",
                        "routine_uuid": str(occurrence.routine_uuid),
                        "member_id": str(occurrence.member_id),
                        "details": "La recette de la routine doit être rafraîchie.",
                    },
                )
                return
            scale_factor = (
                occurrence.repetitions
                * occurrence.recipe_servings_per_repetition
                / snapshot.servings_default
            )
            for ingredient in snapshot.ingredients:
                if ingredient.quantity is None or ingredient.unit is None:
                    missing = "quantity" if ingredient.quantity is None else "unit"
                    MealPlanService._append_projection_warning_once(
                        warnings,
                        {
                            "code": f"missing_{missing}",
                            "status": "to_check",
                            "ingredient_uuid": str(ingredient.ingredient_uuid),
                            "routine_uuid": str(occurrence.routine_uuid),
                            "member_id": str(occurrence.member_id),
                            "details": "La recette contient un ingrédient incomplet, exclu de la projection.",
                        },
                    )
                    continue
                unit, conversion_factor = _normalise_shopping_unit(ingredient.unit)
                key = (str(ingredient.ingredient_uuid), unit)
                units_by_ingredient.setdefault(key[0], set()).add(unit)
                entry = grouped.setdefault(
                    key,
                    {
                        "ingredient_uuid": str(ingredient.ingredient_uuid),
                        "name": ingredient.name,
                        "group": ingredient.group,
                        "rayon": ingredient.rayon,
                        "supplier_uuid": str(ingredient.supplier_uuid)
                        if ingredient.supplier_uuid is not None
                        else None,
                        "season_months": ingredient.season_months,
                        "lines": [],
                        "aggregated": {"quantity": 0.0, "unit": unit},
                    },
                )
                unit_quantity = (
                    ingredient.quantity
                    * occurrence.recipe_servings_per_repetition
                    / snapshot.servings_default
                    * conversion_factor
                )
                scaled_quantity = unit_quantity * occurrence.repetitions
                entry["lines"].append(
                    MealPlanService._member_routine_projection_line(
                        occurrence,
                        unit=unit,
                        unit_quantity=unit_quantity,
                        scaled_quantity=scaled_quantity,
                        scale_factor=scale_factor,
                        source_food_type="recipe",
                    ),
                )
                entry["aggregated"]["quantity"] += scaled_quantity
            return

        for routine_ingredient in occurrence.ingredients:
            if routine_ingredient.quantity is None or routine_ingredient.unit is None:
                missing = "quantity" if routine_ingredient.quantity is None else "unit"
                missing_label = "quantité" if missing == "quantity" else "unité"
                MealPlanService._append_projection_warning_once(
                    warnings,
                    {
                        "code": f"missing_{missing}",
                        "status": "to_check",
                        "ingredient_uuid": str(routine_ingredient.ingredient_uuid),
                        "routine_uuid": str(occurrence.routine_uuid),
                        "member_id": str(occurrence.member_id),
                        "details": f"La {missing_label} doit être renseignée explicitement pour cette routine.",
                    },
                )
                continue

            unit, conversion_factor = _normalise_shopping_unit(routine_ingredient.unit)
            key = (str(routine_ingredient.ingredient_uuid), unit)
            units_by_ingredient.setdefault(key[0], set()).add(unit)
            entry = grouped.setdefault(
                key,
                {
                    "ingredient_uuid": str(routine_ingredient.ingredient_uuid),
                    "name": routine_ingredient.name,
                    "group": None,
                    "rayon": None,
                    "supplier_uuid": None,
                    "season_months": [],
                    "lines": [],
                    "aggregated": {"quantity": 0.0, "unit": unit},
                },
            )
            unit_quantity = routine_ingredient.quantity * conversion_factor
            scaled_quantity = unit_quantity * occurrence.repetitions
            entry["lines"].append(
                MealPlanService._member_routine_projection_line(
                    occurrence,
                    unit=unit,
                    unit_quantity=unit_quantity,
                    scaled_quantity=scaled_quantity,
                    scale_factor=occurrence.repetitions,
                    source_food_type="ingredient",
                ),
            )
            entry["aggregated"]["quantity"] += scaled_quantity

    @staticmethod
    def _member_routine_projection_line(
        occurrence: MemberRoutineOccurrence,
        *,
        unit: str,
        unit_quantity: float,
        scaled_quantity: float,
        scale_factor: float,
        source_food_type: str,
    ) -> dict:
        return {
            "source_type": "member_routine",
            "source_uuid": str(occurrence.routine_uuid),
            "routine_uuid": str(occurrence.routine_uuid),
            "routine_label": occurrence.label,
            "occurrence_uuid": str(occurrence.uuid),
            "member_id": str(occurrence.member_id),
            "slot_date": occurrence.occurrence_date.isoformat(),
            "slot_code": occurrence.slot_code,
            "source_food_type": source_food_type,
            "recipe_uuid": str(occurrence.recipe_uuid)
            if occurrence.recipe_uuid is not None
            else None,
            "unit_quantity": unit_quantity,
            "occurrence_count": occurrence.repetitions,
            "scaled_quantity": scaled_quantity,
            "unit": unit,
            "scale_factor": scale_factor,
            "headcount": 1,
        }

    @staticmethod
    def _append_projection_warning_once(warnings: list[dict], warning: dict) -> None:
        identity = (
            warning.get("code"),
            warning.get("ingredient_uuid"),
            warning.get("routine_uuid"),
            warning.get("member_id"),
        )
        if any(
            (
                item.get("code"),
                item.get("ingredient_uuid"),
                item.get("routine_uuid"),
                item.get("member_id"),
            )
            == identity
            for item in warnings
        ):
            return
        warnings.append(warning)

    async def _get_or_create_perpetual_plan(
        self, date_start: date, date_end: date
    ) -> MealPlan:
        existing = await self._find_perpetual_plan()
        if existing is not None:
            return existing
        plan = MealPlan(
            name=PERPETUAL_CALENDAR_NAME,
            status=MealPlanStatus.DRAFT,
            date_start=date_start,
            date_end=date_end,
            slots=[],
            migration_metadata={"kind": PERPETUAL_CALENDAR_KIND},
        )
        return await super().create(await self._complete_plan_slots(plan))

    async def _find_perpetual_plan(self) -> MealPlan | None:
        for plan in await self._meal_plan_repo.find_all():
            metadata = plan.migration_metadata or {}
            if not plan.is_deleted and metadata.get("kind") == PERPETUAL_CALENDAR_KIND:
                return plan
        return None

    def _resolve_calendar_range(
        self, date_start: date | None, date_end: date | None
    ) -> tuple[date, date]:
        start = date_start or date.today()
        end = date_end or (start + timedelta(days=DEFAULT_CALENDAR_DAYS - 1))
        self._assert_calendar_range(start, end)
        return start, end

    def _assert_calendar_range(
        self,
        start: date,
        end: date,
        *,
        start_field: str = "date_from",
        end_field: str = "date_to",
    ) -> None:
        if end < start:
            raise InvalidMealPlanOperation(
                f"{end_field} must be greater than or equal to {start_field}",
            )
        if (end - start).days + 1 > self._max_calendar_days:
            raise InvalidMealPlanOperation(
                f"calendar range cannot exceed {self._max_calendar_days} days",
            )

    async def _project_plan_to_range(
        self,
        plan: MealPlan,
        date_start: date,
        date_end: date,
        *,
        hydrate_legacy_recipes: bool = False,
    ) -> MealPlan:
        slot_codes = await self._meal_slot_codes()
        slots = MealPlan._complete_slots_for_period(
            plan.slots, date_start, date_end, slot_codes
        )
        projected = plan.model_copy(
            update={"date_start": date_start, "date_end": date_end, "slots": slots}
        )
        projected = await self._apply_household_schedule(projected)
        projected = await self._with_legacy_entries(
            projected, hydrate_recipe_snapshots=hydrate_legacy_recipes
        )
        projected = await self._apply_member_routines(projected)
        return self._with_snapshot_stale_warnings(
            await self._enrich_recipe_status(projected)
        )

    async def _complete_plan_slots(self, plan: MealPlan) -> MealPlan:
        slot_codes = await self._meal_slot_codes()
        slots = MealPlan._complete_slots_for_period(
            plan.slots, plan.date_start, plan.date_end, slot_codes
        )
        completed = plan.model_copy(update={"slots": slots})
        return await self._apply_household_schedule(completed)

    def _persistable_calendar_slots(self, slots: list[MealSlot]) -> list[MealSlot]:
        persisted: list[MealSlot] = []
        for slot in slots:
            items = self._renumber(slot.items)
            has_manual_headcount = slot.headcount_source == HeadcountSource.MANUAL or (
                slot.headcount is not None
                and slot.headcount_source != HeadcountSource.HOUSEHOLD_SCHEDULE
            )
            if not items and not has_manual_headcount:
                continue

            updates: dict[str, object] = {"items": items}
            if slot.headcount_source == HeadcountSource.HOUSEHOLD_SCHEDULE:
                updates["headcount"] = None
                updates["headcount_source"] = None
                updates["member_ids"] = []
            elif has_manual_headcount and slot.headcount_source is None:
                updates["headcount_source"] = HeadcountSource.MANUAL
            persisted.append(slot.model_copy(update=updates))
        return persisted

    @staticmethod
    def _calendar_storage_bounds(
        slots: list[MealSlot],
        *,
        fallback_start: date,
        fallback_end: date,
    ) -> tuple[date, date]:
        if not slots:
            return fallback_start, fallback_end
        dates = [slot.date for slot in slots]
        return min(dates), max(dates)

    async def _meal_slot_codes(self) -> tuple[SlotCode, ...]:
        preferences = await self.get_tenant_preferences()
        return tuple(
            slot.code
            for slot in sorted(preferences.meal_slots, key=lambda item: item.position)
        )

    async def _apply_household_schedule(self, plan: MealPlan) -> MealPlan:
        if self._household_schedule_repo is None:
            return plan
        schedule = await self._household_schedule_repo.get_singleton()
        if schedule is None:
            return plan
        rules = await self._household_schedule_repo.list_rules(schedule.uuid)

        active_member_ids = await self._active_household_member_ids()
        rule_by_key = {
            (
                rule.week_parity,
                rule.school_period_type,
                rule.day_of_week,
                rule.meal_slot_code,
            ): rule
            for rule in rules
        }
        period_types_by_date: dict[date, SchoolPeriodType] = {}
        slots: list[MealSlot] = []
        for slot in plan.slots:
            if slot.headcount_source == HeadcountSource.MANUAL or (
                slot.headcount is not None and slot.headcount_source is None
            ):
                slots.append(slot)
                continue

            school_period_type = period_types_by_date.get(slot.date)
            if school_period_type is None:
                school_period_type = await self._school_period_type(
                    slot.date, schedule.school_zone
                )
                period_types_by_date[slot.date] = school_period_type

            rule = rule_by_key.get(
                (
                    self._week_parity(slot.date),
                    school_period_type,
                    DAY_OF_WEEK_BY_INDEX[slot.date.weekday()],
                    slot.slot_code,
                ),
            )
            if rule is None:
                if slot.headcount_source == HeadcountSource.HOUSEHOLD_SCHEDULE:
                    slots.append(
                        slot.model_copy(
                            update={
                                "headcount": None,
                                "headcount_source": None,
                                "member_ids": [],
                            },
                        ),
                    )
                else:
                    slots.append(slot)
                continue
            member_ids = [
                member_id
                for member_id in rule.member_ids
                if active_member_ids is None or member_id in active_member_ids
            ]
            headcount = len(member_ids)
            slots.append(
                slot.model_copy(
                    update={
                        "headcount": headcount,
                        "headcount_source": HeadcountSource.HOUSEHOLD_SCHEDULE,
                        "member_ids": member_ids,
                    },
                ),
            )
        return plan.model_copy(update={"slots": slots})

    async def _apply_member_routines(
        self,
        plan: MealPlan,
        *,
        routines: list[MemberMealRoutine] | None = None,
    ) -> MealPlan:
        if routines is None:
            routines = await self.list_member_meal_routines()
        active_member_ids = await self._active_household_member_ids()
        declared_slot_codes = set(await self._meal_slot_codes())
        active_routines = [
            routine
            for routine in routines
            if routine.active
            and not routine.is_deleted
            and routine.slot_code in declared_slot_codes
            and (active_member_ids is None or routine.member_id in active_member_ids)
        ]
        if not active_routines:
            return plan.model_copy(
                update={
                    "slots": [
                        slot.model_copy(update={"routine_occurrences": []})
                        for slot in plan.slots
                    ],
                },
            )

        slots: list[MealSlot] = []
        for slot in plan.slots:
            occurrences = [
                self._member_routine_occurrence(routine, slot.date)
                for routine in active_routines
                if self._member_routine_applies(routine, slot)
            ]
            occurrences.sort(
                key=lambda occurrence: (
                    occurrence.member_id,
                    occurrence.label.casefold(),
                )
            )
            slots.append(slot.model_copy(update={"routine_occurrences": occurrences}))
        return plan.model_copy(update={"slots": slots})

    @staticmethod
    def _member_routine_applies(routine: MemberMealRoutine, slot: MealSlot) -> bool:
        return MealPlanService._member_routine_matches_slot_and_period(
            routine,
            slot,
        ) and not MealPlanService._member_routine_is_skipped(routine, slot)

    @staticmethod
    def _member_routine_matches_slot_and_period(
        routine: MemberMealRoutine, slot: MealSlot
    ) -> bool:
        day_of_week = DAY_OF_WEEK_BY_INDEX[slot.date.weekday()]
        return (
            routine.slot_code == slot.slot_code
            and routine.member_id in slot.member_ids
            and (routine.valid_from is None or slot.date >= routine.valid_from)
            and (routine.valid_to is None or slot.date <= routine.valid_to)
            and (not routine.days_of_week or day_of_week in routine.days_of_week)
        )

    @staticmethod
    def _member_routine_is_skipped(routine: MemberMealRoutine, slot: MealSlot) -> bool:
        return any(
            exception.kind == MemberRoutineExceptionKind.SKIP
            and exception.occurrence_date == slot.date
            and exception.slot_code == slot.slot_code
            for exception in routine.exceptions
        )

    @staticmethod
    def _member_routine_occurrence(
        routine: MemberMealRoutine, occurrence_date: date
    ) -> MemberRoutineOccurrence:
        occurrence_key = (
            f"{routine.uuid}:{occurrence_date.isoformat()}:{routine.slot_code}"
        )
        return MemberRoutineOccurrence(
            uuid=uuid5(NAMESPACE_URL, f"member-routine-occurrence:{occurrence_key}"),
            routine_uuid=routine.uuid,
            member_id=routine.member_id,
            label=routine.label,
            occurrence_date=occurrence_date,
            slot_code=routine.slot_code,
            repetitions=routine.repetitions,
            source_type=routine.source_type,
            recipe_uuid=routine.recipe_uuid,
            recipe_servings_per_repetition=routine.recipe_servings_per_repetition,
            recipe_snapshot=routine.recipe_snapshot,
            ingredients=routine.ingredients,
            occurrence_key=occurrence_key,
        )

    async def _school_period_type(
        self,
        target_date: date,
        school_zone: SchoolZone | None,
    ) -> SchoolPeriodType:
        if self._school_vacation_period_repo is None:
            return SchoolPeriodType.REGULAR
        periods = await self._school_vacation_period_repo.find_for_date(
            target_date, school_zone
        )
        if periods:
            return SchoolPeriodType.VACATION
        return SchoolPeriodType.REGULAR

    @staticmethod
    def _week_parity(target_date: date) -> WeekParity:
        week_number = target_date.isocalendar().week
        if week_number % 2 == 0:
            return WeekParity.EVEN
        return WeekParity.ODD

    async def _with_legacy_entries(
        self,
        plan: MealPlan,
        *,
        hydrate_recipe_snapshots: bool = False,
    ) -> MealPlan:
        entries = [
            entry
            for entry in await self._meal_plan_repo.find_legacy_entries(
                plan.date_start, plan.date_end
            )
            if entry.status == "active"
        ]
        if not entries:
            return plan

        slots = [slot.model_copy(deep=True) for slot in plan.slots]
        slot_indexes = {
            (slot.date, slot.slot_code): index for index, slot in enumerate(slots)
        }
        existing_legacy_ids = {
            (slot.date, slot.slot_code, item.legacy_id)
            for slot in slots
            for item in slot.items
            if item.legacy_id is not None
        }
        pending_counts_by_slot: dict[int, int] = {}
        pending_items: list[tuple[LegacyMealPlanEntry, int, int]] = []

        for entry in entries:
            slot_code = self._legacy_slot_code(entry.meal_slot_code_legacy)
            key = (entry.date, slot_code)
            slot_index = slot_indexes.get(key)
            if slot_index is None:
                slot_index = self._append_slot(slots, entry.date, slot_code)
                slot_indexes[key] = slot_index

            if (entry.date, slot_code, entry.legacy_id) in existing_legacy_ids:
                continue

            pending_offset = pending_counts_by_slot.get(slot_index, 0)
            pending_counts_by_slot[slot_index] = pending_offset + 1
            pending_items.append(
                (entry, slot_index, len(slots[slot_index].items) + pending_offset)
            )
            existing_legacy_ids.add((entry.date, slot_code, entry.legacy_id))

        hydrated_items = await asyncio.gather(
            *(
                self._legacy_entry_to_item(
                    entry, position, hydrate_recipe_snapshot=hydrate_recipe_snapshots
                )
                for entry, _, position in pending_items
            )
        )
        for (_, slot_index, _), item in zip(pending_items, hydrated_items, strict=True):
            slot = slots[slot_index]
            slots[slot_index] = slot.model_copy(update={"items": [*slot.items, item]})

        return plan.model_copy(update={"slots": slots})

    async def _legacy_entry_to_item(
        self,
        entry: LegacyMealPlanEntry,
        position: int,
        *,
        hydrate_recipe_snapshot: bool = False,
    ) -> MealItem:
        if entry.entry_type == MealItemType.RECIPE and entry.recipe_uuid is not None:
            if not hydrate_recipe_snapshot:
                return MealItem(
                    position=position,
                    item_type=MealItemType.RECIPE,
                    headcount=entry.headcount,
                    recipe_uuid=entry.recipe_uuid,
                    recipe_snapshot=self._legacy_recipe_snapshot(
                        entry, entry.recipe_uuid
                    ),
                    legacy_id=entry.legacy_id,
                )
            try:
                return MealItem(
                    position=position,
                    item_type=MealItemType.RECIPE,
                    headcount=entry.headcount,
                    recipe_uuid=entry.recipe_uuid,
                    recipe_snapshot=await self._get_recipe_snapshot(entry.recipe_uuid),
                    legacy_id=entry.legacy_id,
                )
            except Exception:
                return self._legacy_mixed_item(entry, position)

        if entry.entry_type == MealItemType.PREP_TASK and entry.note:
            return MealItem(
                position=position,
                item_type=MealItemType.PREP_TASK,
                note=entry.note,
                legacy_id=entry.legacy_id,
            )

        if entry.entry_type == MealItemType.NOTE and entry.note:
            return MealItem(
                position=position,
                item_type=MealItemType.NOTE,
                note=entry.note,
                legacy_id=entry.legacy_id,
            )

        return self._legacy_mixed_item(entry, position)

    @staticmethod
    def _legacy_recipe_snapshot(
        entry: LegacyMealPlanEntry, recipe_uuid: UUID
    ) -> RecipeSnapshot:
        return RecipeSnapshot(
            recipe_uuid=recipe_uuid,
            title=entry.recipe_title or MealPlanService._legacy_item_label(entry),
            short_description=None,
            servings_default=entry.headcount or 1,
            total_duration_min=None,
            ingredients=[],
            snapshot_taken_at=datetime.now(timezone.utc),
            recipe_version=None,
        )

    @staticmethod
    def _legacy_mixed_item(entry: LegacyMealPlanEntry, position: int) -> MealItem:
        return MealItem(
            position=position,
            item_type=MealItemType.MIXED,
            note=MealPlanService._legacy_item_label(entry),
            legacy_id=entry.legacy_id,
        )

    @staticmethod
    def _legacy_item_label(entry: LegacyMealPlanEntry) -> str:
        if entry.note:
            return entry.note
        if entry.recipe_title:
            return entry.recipe_title
        if entry.ingredient_name:
            return entry.ingredient_name
        if entry.recipe_uuid is not None:
            return f"Recette legacy {entry.recipe_uuid}"
        if entry.ingredient_uuid is not None:
            return f"Ingrédient legacy {entry.ingredient_uuid}"
        return f"Entrée legacy #{entry.legacy_id}"

    @staticmethod
    def _legacy_slot_code(value: str | None) -> SlotCode:
        normalized = (value or "").strip().casefold()
        if normalized in LEGACY_LUNCH_SLOT_CODES:
            return "lunch"
        if normalized in LEGACY_DINNER_SLOT_CODES:
            return "dinner"
        return "dinner"

    async def _reconcile_all_preparation_plans(
        self, preferences: TenantPreferences
    ) -> None:
        for plan in await self._meal_plan_repo.find_all():
            if plan.is_deleted:
                continue
            reconciled = await self._reconcile_preparation_plan(
                plan, preferences=preferences
            )
            if (
                reconciled.slots == plan.slots
                and reconciled.preparation_tasks == plan.preparation_tasks
                and reconciled.preparation_warnings == plan.preparation_warnings
            ):
                continue
            await self._meal_plan_repo.update(
                reconciled.model_copy(
                    update={
                        "version": plan.version + 1,
                        "updated_at": datetime.now(timezone.utc),
                    },
                )
            )

    async def _reconcile_preparation_plan(
        self,
        plan: MealPlan,
        *,
        preferences: TenantPreferences | None = None,
        now: datetime | None = None,
    ) -> MealPlan:
        resolved_preferences = preferences or await self.get_tenant_preferences()
        now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        slot_definitions = {slot.code: slot for slot in resolved_preferences.meal_slots}
        calculated_tasks: list[PreparationTask] = []
        warnings: list[PreparationPlanningWarning] = []
        reconciled_slots: list[MealSlot] = []

        for slot in plan.slots:
            reconciled_items: list[MealItem] = []
            for item in slot.items:
                if (
                    item.item_type != MealItemType.RECIPE
                    or item.recipe_snapshot is None
                    or item.recipe_uuid is None
                ):
                    reconciled_items.append(item)
                    continue
                service_at, service_warnings = self._resolve_service_at(
                    plan,
                    slot,
                    item,
                    preferences=resolved_preferences,
                    slot_definitions=slot_definitions,
                )
                warnings.extend(service_warnings)
                reconciled_item = item.model_copy(update={"service_at": service_at})
                reconciled_items.append(reconciled_item)
                if (
                    service_at is None
                    or not item.recipe_snapshot.preparation_constraints
                ):
                    continue
                item_tasks, item_warnings = self._calculate_preparation_tasks(
                    plan,
                    slot,
                    reconciled_item,
                    service_at=service_at,
                    now=now_utc,
                )
                calculated_tasks.extend(item_tasks)
                warnings.extend(item_warnings)
            reconciled_slots.append(slot.model_copy(update={"items": reconciled_items}))

        tasks, retention_warnings = self._merge_preparation_tasks(
            plan,
            calculated_tasks,
        )
        warnings.extend(retention_warnings)
        warnings.sort(
            key=lambda warning: (
                warning.target_meal_at or datetime.max.replace(tzinfo=timezone.utc),
                warning.code,
                str(warning.source_meal_item_uuid or ""),
            )
        )
        return plan.model_copy(
            update={
                "slots": reconciled_slots,
                "preparation_tasks": tasks,
                "preparation_warnings": warnings,
            },
        )

    @staticmethod
    def _resolve_service_at(
        plan: MealPlan,
        slot: MealSlot,
        item: MealItem,
        *,
        preferences: TenantPreferences,
        slot_definitions: dict[str, MealSlotDefinition],
    ) -> tuple[datetime | None, list[PreparationPlanningWarning]]:
        definition = slot_definitions.get(slot.slot_code)
        if definition is None:
            return None, [
                PreparationPlanningWarning(
                    code="unknown_meal_slot",
                    message=f"Le créneau {slot.slot_code} ne possède pas d'heure de service configurée.",
                    meal_plan_uuid=plan.uuid,
                    source_meal_item_uuid=item.uuid,
                )
            ]

        target_time = item.service_time or definition.local_time
        zone = ZoneInfo(preferences.timezone)
        local_naive = datetime.combine(slot.date, target_time)
        first = local_naive.replace(tzinfo=zone, fold=0)
        second = local_naive.replace(tzinfo=zone, fold=1)

        def round_trips(value: datetime) -> bool:
            return (
                value.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
                == local_naive
            )

        valid_first = round_trips(first)
        valid_second = round_trips(second)
        if not valid_first and not valid_second:
            return None, [
                PreparationPlanningWarning(
                    code="nonexistent_local_time",
                    message=(
                        f"L'heure locale {target_time.strftime('%H:%M')} n'existe pas le {slot.date.isoformat()} "
                        f"dans le fuseau {preferences.timezone}."
                    ),
                    meal_plan_uuid=plan.uuid,
                    source_meal_item_uuid=item.uuid,
                )
            ]
        if valid_first and valid_second and first.utcoffset() != second.utcoffset():
            return None, [
                PreparationPlanningWarning(
                    code="ambiguous_local_time",
                    message=(
                        f"L'heure locale {target_time.strftime('%H:%M')} existe deux fois le {slot.date.isoformat()} "
                        f"dans le fuseau {preferences.timezone}; une validation humaine est requise."
                    ),
                    meal_plan_uuid=plan.uuid,
                    source_meal_item_uuid=item.uuid,
                )
            ]
        selected = first if valid_first else second
        return selected.astimezone(timezone.utc), []

    @staticmethod
    def _calculate_preparation_tasks(
        plan: MealPlan,
        slot: MealSlot,
        item: MealItem,
        *,
        service_at: datetime,
        now: datetime,
    ) -> tuple[list[PreparationTask], list[PreparationPlanningWarning]]:
        snapshot = item.recipe_snapshot
        assert snapshot is not None
        constraints = snapshot.preparation_constraints
        by_key = {constraint.key: constraint for constraint in constraints}
        if len(by_key) != len(constraints):
            return [], [
                PreparationPlanningWarning(
                    code="duplicate_constraint_key",
                    message="La recette contient plusieurs contraintes de préparation avec la même clé.",
                    meal_plan_uuid=plan.uuid,
                    source_meal_item_uuid=item.uuid,
                    target_meal_at=service_at,
                )
            ]

        for constraint in constraints:
            missing = sorted(set(constraint.depends_on) - set(by_key))
            if missing:
                return [], [
                    PreparationPlanningWarning(
                        code="unknown_constraint_dependency",
                        message=(
                            f"La contrainte {constraint.key} dépend de contraintes absentes: {', '.join(missing)}."
                        ),
                        meal_plan_uuid=plan.uuid,
                        source_meal_item_uuid=item.uuid,
                        source_constraint_key=constraint.key,
                        target_meal_at=service_at,
                    )
                ]

        pending = set(by_key)
        resolved: set[str] = set()
        ordered_keys: list[str] = []
        while pending:
            ready = sorted(
                key for key in pending if set(by_key[key].depends_on) <= resolved
            )
            if not ready:
                return [], [
                    PreparationPlanningWarning(
                        code="cyclic_constraint_dependencies",
                        message="Les contraintes de préparation de la recette contiennent un cycle.",
                        meal_plan_uuid=plan.uuid,
                        source_meal_item_uuid=item.uuid,
                        target_meal_at=service_at,
                    )
                ]
            ordered_keys.extend(ready)
            resolved.update(ready)
            pending -= set(ready)

        dependents: dict[str, list[str]] = {key: [] for key in by_key}
        for constraint in constraints:
            for dependency in constraint.depends_on:
                dependents[dependency].append(constraint.key)

        starts: dict[str, datetime] = {}
        headcount = MealPlanService._item_headcount(
            item, slot.headcount, snapshot.servings_default
        )
        for key in reversed(ordered_keys):
            constraint = by_key[key]
            finish = min(
                (starts[dependent] for dependent in dependents[key]), default=service_at
            )
            scale = (
                headcount / snapshot.servings_default
                if constraint.scales_with_servings
                else 1.0
            )
            duration_minutes = max(1, math.ceil(constraint.duration_minutes * scale))
            starts[key] = finish - timedelta(minutes=duration_minutes)

        tasks: list[PreparationTask] = []
        warnings: list[PreparationPlanningWarning] = []
        for key in ordered_keys:
            constraint = by_key[key]
            start_at = starts[key]
            task = MealPlanService._automatic_preparation_task(
                plan,
                item,
                constraint_key=constraint.key,
                constraint_kind=constraint.kind,
                label=constraint.label,
                kind=PreparationTaskKind.START,
                scheduled_at=start_at,
                target_meal_at=service_at,
                source_step_uuid=constraint.source_step_uuid,
                source_step_rank=constraint.source_step_rank,
                target_slot_code=slot.slot_code,
            )
            tasks.append(task)
            if constraint.reminder_lead_minutes is not None:
                reminder_at = start_at - timedelta(
                    minutes=constraint.reminder_lead_minutes
                )
                tasks.append(
                    MealPlanService._automatic_preparation_task(
                        plan,
                        item,
                        constraint_key=constraint.key,
                        constraint_kind=constraint.kind,
                        label=f"Rappel — {constraint.label}",
                        kind=PreparationTaskKind.REMINDER,
                        scheduled_at=reminder_at,
                        target_meal_at=service_at,
                        source_step_uuid=constraint.source_step_uuid,
                        source_step_rank=constraint.source_step_rank,
                        target_slot_code=slot.slot_code,
                    )
                )
            earliest_at = min(
                task.scheduled_at
                for task in tasks
                if task.source_constraint_key == constraint.key
            )
            if earliest_at < now:
                warnings.append(
                    PreparationPlanningWarning(
                        code="insufficient_lead_time",
                        message=(
                            f"Le temps disponible est insuffisant pour « {constraint.label} » avant le repas "
                            f"du {slot.date.isoformat()}."
                        ),
                        meal_plan_uuid=plan.uuid,
                        source_meal_item_uuid=item.uuid,
                        source_constraint_key=constraint.key,
                        target_meal_at=service_at,
                    )
                )
        return tasks, warnings

    @staticmethod
    def _automatic_preparation_task(
        plan: MealPlan,
        item: MealItem,
        *,
        constraint_key: str,
        constraint_kind: str,
        label: str,
        kind: PreparationTaskKind,
        scheduled_at: datetime,
        target_meal_at: datetime,
        source_step_uuid: UUID | None,
        source_step_rank: int,
        target_slot_code: SlotCode,
    ) -> PreparationTask:
        snapshot = item.recipe_snapshot
        assert snapshot is not None and item.recipe_uuid is not None
        stable_key = (
            f"preparation-task:{plan.uuid}:{item.uuid}:{item.recipe_uuid}:"
            f"{constraint_key}:{kind.value}"
        )
        return PreparationTask(
            uuid=uuid5(NAMESPACE_URL, stable_key),
            meal_plan_uuid=plan.uuid,
            label=label,
            scheduled_at=scheduled_at,
            calculated_scheduled_at=scheduled_at,
            target_meal_at=target_meal_at,
            source_meal_item_uuid=item.uuid,
            recipe_uuid=item.recipe_uuid,
            recipe_title=snapshot.title,
            recipe_version=snapshot.recipe_version,
            recipe_snapshot_taken_at=snapshot.snapshot_taken_at,
            target_slot_code=target_slot_code,
            source_step_uuid=source_step_uuid,
            source_step_rank=source_step_rank,
            source_constraint_key=constraint_key,
            source_constraint_kind=constraint_kind,
            kind=kind,
            provenance=PreparationTaskProvenance.AUTOMATIC,
        )

    @staticmethod
    def _merge_preparation_tasks(
        plan: MealPlan,
        calculated_tasks: list[PreparationTask],
    ) -> tuple[list[PreparationTask], list[PreparationPlanningWarning]]:
        existing_by_uuid = {task.uuid: task for task in plan.preparation_tasks}
        calculated_uuids = {task.uuid for task in calculated_tasks}
        merged: list[PreparationTask] = []
        warnings: list[PreparationPlanningWarning] = []

        for calculated in calculated_tasks:
            existing = existing_by_uuid.get(calculated.uuid)
            if existing is None:
                merged.append(calculated)
                continue
            if existing.status == PreparationTaskStatus.COMPLETED:
                merged.append(existing)
                if (
                    existing.calculated_scheduled_at
                    != calculated.calculated_scheduled_at
                    or existing.target_meal_at != calculated.target_meal_at
                ):
                    warnings.append(
                        PreparationPlanningWarning(
                            code="completed_task_retained",
                            message=(
                                f"La tâche terminée « {existing.label} » est conservée dans l'historique malgré "
                                "la modification du repas."
                            ),
                            meal_plan_uuid=plan.uuid,
                            source_meal_item_uuid=existing.source_meal_item_uuid,
                            source_constraint_key=existing.source_constraint_key,
                            target_meal_at=calculated.target_meal_at,
                            requires_confirmation=False,
                        )
                    )
                continue
            if existing.manual_override:
                merged.append(
                    calculated.model_copy(
                        update={
                            "scheduled_at": existing.scheduled_at,
                            "manual_override": True,
                            "status": existing.status,
                            "completed_at": existing.completed_at,
                            "cancelled_at": existing.cancelled_at,
                        }
                    )
                )
                continue
            merged.append(
                calculated.model_copy(
                    update={
                        "status": existing.status,
                        "completed_at": existing.completed_at,
                        "cancelled_at": existing.cancelled_at,
                    }
                )
            )

        for existing in plan.preparation_tasks:
            if existing.uuid in calculated_uuids:
                continue
            if existing.provenance == PreparationTaskProvenance.MANUAL:
                merged.append(existing)
            elif existing.status == PreparationTaskStatus.COMPLETED:
                merged.append(existing)
                warnings.append(
                    PreparationPlanningWarning(
                        code="completed_task_retained",
                        message=(
                            f"La tâche terminée « {existing.label} » reste disponible dans l'historique alors que "
                            "sa contrainte source n'est plus planifiée."
                        ),
                        meal_plan_uuid=plan.uuid,
                        source_meal_item_uuid=existing.source_meal_item_uuid,
                        source_constraint_key=existing.source_constraint_key,
                        target_meal_at=existing.target_meal_at,
                        requires_confirmation=False,
                    )
                )
        return sorted(
            merged, key=lambda task: (task.scheduled_at, task.label.casefold())
        ), warnings

    async def _prepare_for_save(self, plan: MealPlan) -> MealPlan:
        slots = []
        for slot in plan.slots:
            items = [await self._hydrate_item_if_needed(item) for item in slot.items]
            slots.append(slot.model_copy(update={"items": self._renumber(items)}))
        return plan.model_copy(update={"slots": slots})

    async def _hydrate_item_if_needed(self, item: MealItem) -> MealItem:
        if (
            item.item_type == MealItemType.RECIPE
            and item.recipe_uuid is not None
            and item.recipe_snapshot is None
        ):
            return item.model_copy(
                update={
                    "recipe_snapshot": await self._get_recipe_snapshot(item.recipe_uuid)
                }
            )
        if (
            item.item_type == MealItemType.INGREDIENT
            and item.ingredient_uuid is not None
        ):
            return await self._hydrate_ingredient_item(item)
        return item

    async def _input_to_item(self, item: MealItemInput, position: int) -> MealItem:
        target_position = item.position if item.position is not None else position
        snapshot = item.recipe_snapshot
        if (
            item.item_type == MealItemType.RECIPE
            and snapshot is None
            and item.recipe_uuid is not None
        ):
            snapshot = await self._get_recipe_snapshot(item.recipe_uuid)
        ingredient_name = item.ingredient_name
        ingredient_unit = item.ingredient_unit
        if item.item_type == MealItemType.INGREDIENT:
            if item.ingredient_uuid is None:
                raise InvalidMealPlanOperation(
                    "ingredient item requires ingredient_uuid"
                )
            ingredient = await self._get_ingredient_snapshot(item.ingredient_uuid)
            ingredient_name = ingredient.name
            ingredient_unit = ingredient.unit or ingredient_unit
        payload = {
            "position": target_position,
            "item_type": item.item_type,
            "headcount": item.headcount,
            "member_ids": item.member_ids,
            "recipe_uuid": item.recipe_uuid,
            "recipe_snapshot": snapshot,
            "preparation_progress": item.preparation_progress,
            "service_time": item.service_time,
            "ingredient_uuid": item.ingredient_uuid,
            "ingredient_name": ingredient_name,
            "ingredient_quantity": item.ingredient_quantity,
            "ingredient_unit": ingredient_unit,
            "note": item.note,
            "legacy_id": item.legacy_id,
        }
        if item.uuid is not None:
            payload["uuid"] = item.uuid
        return MealItem.model_validate(payload)

    @staticmethod
    def _item_headcount(
        item: MealItem, slot_headcount: int | None, fallback: int
    ) -> int:
        if item.headcount is not None:
            return item.headcount
        if slot_headcount is not None and slot_headcount > 0:
            return slot_headcount
        return fallback

    @staticmethod
    def _slot_projection_headcount(slot: MealSlot) -> int:
        if slot.headcount is not None:
            return slot.headcount
        item_headcounts = [
            item.headcount
            for item in slot.items
            if item.item_type in (MealItemType.RECIPE, MealItemType.INGREDIENT)
            and item.headcount is not None
        ]
        if not item_headcounts:
            return 0
        return max(item_headcounts)

    async def _replace_item(
        self,
        items: list[MealItem],
        item_uuid: UUID,
        item_input: MealItemInput,
    ) -> list[MealItem]:
        result: list[MealItem] = []
        found = False
        for existing in items:
            if existing.uuid == item_uuid:
                found = True
                replacement = await self._input_to_item(
                    item_input.model_copy(
                        update={"uuid": item_uuid, "position": existing.position}
                    ),
                    existing.position,
                )
                result.append(replacement)
            else:
                result.append(existing)
        if not found:
            raise InvalidMealPlanOperation(f"item {item_uuid} not found")
        return self._renumber(result)

    async def _apply_slot_operation(
        self,
        slots: list[MealSlot],
        slot_index: int,
        operation: SlotPatchOperation,
    ) -> list[MealSlot]:
        slot = slots[slot_index]
        if operation.op == "set_headcount":
            slot = slot.model_copy(
                update={
                    "headcount": operation.headcount,
                    "headcount_source": HeadcountSource.MANUAL,
                },
            )
        elif operation.op == "set_members":
            member_ids = await self._validated_slot_member_ids(operation.member_ids)
            slot = slot.model_copy(
                update={
                    "headcount": len(member_ids),
                    "headcount_source": HeadcountSource.MANUAL,
                    "member_ids": member_ids,
                },
            )
        elif operation.op == "add_item":
            if operation.item is None:
                raise InvalidMealPlanOperation("add_item requires item")
            self._assert_item_headcount(operation.item, slot)
            item = await self._input_to_item(operation.item, len(slot.items))
            slot = slot.model_copy(update={"items": [*slot.items, item]})
        elif operation.op == "update_item":
            if operation.item_uuid is None or operation.item is None:
                raise InvalidMealPlanOperation(
                    "update_item requires item_uuid and item"
                )
            self._assert_item_headcount(operation.item, slot)
            slot = slot.model_copy(
                update={
                    "items": await self._replace_item(
                        slot.items, operation.item_uuid, operation.item
                    )
                }
            )
        elif operation.op == "remove_item":
            if operation.item_uuid is None:
                raise InvalidMealPlanOperation("remove_item requires item_uuid")
            slot = slot.model_copy(
                update={
                    "items": self._renumber(
                        [
                            item
                            for item in slot.items
                            if item.uuid != operation.item_uuid
                        ]
                    )
                }
            )
        elif operation.op == "reorder_items":
            if operation.new_positions is None:
                raise InvalidMealPlanOperation("reorder_items requires new_positions")
            slot = slot.model_copy(
                update={"items": self._reorder(slot.items, operation.new_positions)}
            )
        elif operation.op == "set_preparation_progress":
            if operation.item_uuid is None or operation.preparation_progress is None:
                raise InvalidMealPlanOperation(
                    "set_preparation_progress requires item_uuid and preparation_progress",
                )
            updated_items: list[MealItem] = []
            found = False
            for item in slot.items:
                if item.uuid != operation.item_uuid:
                    updated_items.append(item)
                    continue
                found = True
                if item.item_type != MealItemType.RECIPE:
                    raise InvalidMealPlanOperation(
                        "preparation progress is only available for recipe items"
                    )
                updated_items.append(
                    item.model_copy(
                        update={"preparation_progress": operation.preparation_progress}
                    )
                )
            if not found:
                raise InvalidMealPlanOperation(f"item {operation.item_uuid} not found")
            slot = slot.model_copy(update={"items": updated_items})
        slots[slot_index] = slot
        return slots

    async def _get_recipe_snapshot(self, recipe_uuid: UUID) -> RecipeSnapshot:
        if self._recipe_client is None:
            raise InvalidMealPlanOperation("Recipe client is not configured")
        return await self._recipe_client.get_recipe_snapshot(recipe_uuid)

    async def _get_ingredient_snapshot(
        self, ingredient_uuid: UUID
    ) -> IngredientSnapshot:
        if self._recipe_client is None:
            raise InvalidMealPlanOperation("Recipe client is not configured")
        return await self._recipe_client.get_ingredient_snapshot(ingredient_uuid)

    async def _hydrate_ingredient_item(self, item: MealItem) -> MealItem:
        if item.ingredient_uuid is None:
            raise InvalidMealPlanOperation("ingredient item requires ingredient_uuid")
        try:
            ingredient = await self._get_ingredient_snapshot(item.ingredient_uuid)
        except IngredientNotFound:
            raise
        unit = ingredient.unit or item.ingredient_unit
        return item.model_copy(
            update={
                "ingredient_name": ingredient.name,
                "ingredient_unit": unit,
            },
        )

    async def _enrich_recipe_status(self, plan: MealPlan) -> MealPlan:
        recipe_client = self._recipe_client
        if recipe_client is None:
            return plan
        status_tasks: dict[UUID, asyncio.Task[dict[str, str | int | None]]] = {}

        async def status_for(recipe_uuid: UUID) -> dict[str, str | int | None]:
            task = status_tasks.get(recipe_uuid)
            if task is None:
                task = asyncio.create_task(recipe_client.get_recipe_status(recipe_uuid))
                status_tasks[recipe_uuid] = task
            return await task

        async def enrich_item(item: MealItem) -> MealItem:
            if item.item_type != MealItemType.RECIPE or item.recipe_uuid is None:
                return item
            if item.legacy_id is not None:
                return item
            try:
                status = await status_for(item.recipe_uuid)
                current_version = status.get("version")
                snapshot_version = (
                    item.recipe_snapshot.recipe_version
                    if item.recipe_snapshot
                    else None
                )
                return item.model_copy(
                    update={
                        "recipe_status": status.get("status"),
                        "recipe_modified": (
                            current_version is not None
                            and snapshot_version is not None
                            and current_version != snapshot_version
                        ),
                    },
                )
            except Exception:
                return item.model_copy(
                    update={"recipe_status": "unknown", "recipe_modified": False}
                )

        async def enrich_slot(slot: MealSlot) -> MealSlot:
            items = await asyncio.gather(*(enrich_item(item) for item in slot.items))
            return slot.model_copy(update={"items": items})

        slots = await asyncio.gather(*(enrich_slot(slot) for slot in plan.slots))
        return plan.model_copy(update={"slots": slots})

    @staticmethod
    def _with_snapshot_stale_warnings(plan: MealPlan) -> MealPlan:
        warnings = [
            warning
            for warning in plan.preparation_warnings
            if warning.code != "recipe_snapshot_stale"
        ]
        for slot in plan.slots:
            for item in slot.items:
                if item.item_type != MealItemType.RECIPE or not item.recipe_modified:
                    continue
                warnings.append(
                    PreparationPlanningWarning(
                        code="recipe_snapshot_stale",
                        message=(
                            f"La recette « {item.recipe_snapshot.title if item.recipe_snapshot else item.recipe_uuid} » "
                            "a changé depuis le calcul des préparations. Rafraîchis son snapshot avant de recalculer."
                        ),
                        meal_plan_uuid=plan.uuid,
                        source_meal_item_uuid=item.uuid,
                        target_meal_at=item.service_at,
                    )
                )
        return plan.model_copy(update={"preparation_warnings": warnings})

    async def _get_existing(self, uuid: UUID) -> MealPlan:
        existing = await super().read(_repository_uuid(uuid))
        if existing is None:
            raise MealPlanNotFound(f"MealPlan {uuid} not found")
        return existing

    async def _get_existing_school_vacation_period(
        self, uuid: UUID
    ) -> SchoolVacationPeriod:
        if self._school_vacation_period_repo is None:
            raise SchoolVacationPeriodNotFound(f"SchoolVacationPeriod {uuid} not found")
        existing = await self._school_vacation_period_repo.read(_repository_uuid(uuid))
        if existing is None:
            raise SchoolVacationPeriodNotFound(f"SchoolVacationPeriod {uuid} not found")
        return existing

    async def _get_existing_household_member(self, uuid: UUID) -> HouseholdMember:
        if self._household_member_repo is None:
            raise HouseholdMemberNotFound(f"HouseholdMember {uuid} not found")
        existing = await self._household_member_repo.find(uuid)
        if existing is None:
            raise HouseholdMemberNotFound(f"HouseholdMember {uuid} not found")
        return existing

    async def _get_existing_member_meal_routine(self, uuid: UUID) -> MemberMealRoutine:
        if self._member_meal_routine_repo is None:
            raise MemberMealRoutineNotFound(f"MemberMealRoutine {uuid} not found")
        existing = await self._member_meal_routine_repo.find(uuid)
        if existing is None:
            raise MemberMealRoutineNotFound(f"MemberMealRoutine {uuid} not found")
        return existing

    async def _normalize_member_meal_routine(
        self,
        routine: MemberMealRoutine,
        *,
        refresh_source: bool = True,
    ) -> MemberMealRoutine:
        await self._get_existing_household_member(routine.member_id)
        if routine.slot_code not in await self._meal_slot_codes():
            raise InvalidMealPlanOperation(
                "member routine references an undeclared meal slot"
            )

        if routine.source_type == MemberRoutineSourceType.RECIPE:
            if routine.recipe_uuid is None:
                raise InvalidMealPlanOperation("recipe routine requires recipe_uuid")
            snapshot = routine.recipe_snapshot
            if refresh_source or snapshot is None:
                snapshot = await self._get_recipe_snapshot(routine.recipe_uuid)
            normalized = routine.model_copy(
                update={"recipe_snapshot": snapshot, "ingredients": []}
            )
            return MemberMealRoutine.model_validate(normalized.model_dump())

        ingredients: list[MemberRoutineIngredient] = []
        for ingredient in routine.ingredients:
            if refresh_source or ingredient.name is None:
                ingredient_snapshot = await self._get_ingredient_snapshot(
                    ingredient.ingredient_uuid
                )
                ingredient = ingredient.model_copy(
                    update={
                        "name": ingredient_snapshot.name,
                        "unit": ingredient.unit or ingredient_snapshot.unit,
                    },
                )
            ingredients.append(ingredient)
        normalized = routine.model_copy(
            update={
                "recipe_uuid": None,
                "recipe_snapshot": None,
                "ingredients": ingredients,
            },
        )
        return MemberMealRoutine.model_validate(normalized.model_dump())

    @staticmethod
    def _member_routine_source_changed(
        existing: MemberMealRoutine,
        candidate: MemberMealRoutine,
    ) -> bool:
        if existing.source_type != candidate.source_type:
            return True
        if candidate.source_type == MemberRoutineSourceType.RECIPE:
            return existing.recipe_uuid != candidate.recipe_uuid
        return [item.ingredient_uuid for item in existing.ingredients] != [
            item.ingredient_uuid for item in candidate.ingredients
        ]

    @staticmethod
    def _with_preserved_member_routine_source(
        existing: MemberMealRoutine,
        candidate: MemberMealRoutine,
    ) -> MemberMealRoutine:
        if candidate.source_type == MemberRoutineSourceType.RECIPE:
            return candidate.model_copy(
                update={"recipe_snapshot": existing.recipe_snapshot}
            )
        existing_by_uuid = {item.ingredient_uuid: item for item in existing.ingredients}
        ingredients = [
            item.model_copy(
                update={
                    "name": existing_by_uuid[item.ingredient_uuid].name,
                    "unit": item.unit or existing_by_uuid[item.ingredient_uuid].unit,
                },
            )
            for item in candidate.ingredients
        ]
        return candidate.model_copy(update={"ingredients": ingredients})

    async def _active_household_member_ids(self) -> set[UUID] | None:
        if self._household_member_repo is None:
            return None
        return {member.uuid for member in await self._household_member_repo.list_all()}

    async def _validated_slot_member_ids(self, member_ids: list[UUID]) -> list[UUID]:
        deduped_member_ids = list(dict.fromkeys(member_ids))
        active_member_ids = await self._active_household_member_ids()
        if active_member_ids is None:
            return deduped_member_ids

        unknown_member_ids = [
            member_id
            for member_id in deduped_member_ids
            if member_id not in active_member_ids
        ]
        if unknown_member_ids:
            raise InvalidMealPlanOperation(
                "slot member_ids contain unknown household members"
            )
        return deduped_member_ids

    async def _normalize_household_schedule_rules(
        self,
        household_schedule_id: UUID,
        rules: list[HouseholdScheduleRule],
    ) -> list[HouseholdScheduleRule]:
        active_member_ids = await self._active_household_member_ids()
        normalized_rules: list[HouseholdScheduleRule] = []
        for rule in rules:
            updates: dict[str, object] = {
                "household_schedule_id": household_schedule_id
            }
            member_ids = list(dict.fromkeys(rule.member_ids))
            unknown_member_ids = [
                member_id
                for member_id in member_ids
                if active_member_ids is not None and member_id not in active_member_ids
            ]
            if unknown_member_ids:
                raise InvalidMealPlanOperation(
                    "household schedule rule references unknown household members"
                )
            updates["member_ids"] = member_ids
            updates["headcount"] = len(member_ids)
            normalized_rules.append(rule.model_copy(update=updates))
        return normalized_rules

    async def _assert_household_schedule_rules_are_valid(
        self, rules: list[HouseholdScheduleRule]
    ) -> None:
        slot_codes = set(await self._meal_slot_codes())
        seen: set[tuple[WeekParity, SchoolPeriodType, DayOfWeek, SlotCode]] = set()
        for rule in rules:
            if rule.meal_slot_code not in slot_codes:
                raise InvalidMealPlanOperation(
                    "household schedule rule references an undeclared meal slot"
                )
            key = (
                rule.week_parity,
                rule.school_period_type,
                rule.day_of_week,
                rule.meal_slot_code,
            )
            if key in seen:
                raise InvalidMealPlanOperation("duplicate household schedule rule")
            seen.add(key)

    async def _assert_no_confirmed_overlap(
        self,
        date_start: date,
        date_end: date,
        exclude_uuid: UUID | None = None,
    ) -> None:
        conflicts = await self._meal_plan_repo.find_overlapping_confirmed(
            date_start, date_end, exclude_uuid
        )
        if conflicts:
            raise OverlapWithConfirmedPlan([conflict.uuid for conflict in conflicts])

    @staticmethod
    def _assert_version(
        entity: MealPlan
        | TenantPreferences
        | HouseholdSchedule
        | SchoolVacationPeriod
        | HouseholdMember
        | MemberMealRoutine,
        expected_version: int,
    ) -> None:
        if entity.version != expected_version:
            raise VersionConflict(
                f"expected version {expected_version}, current version {entity.version}"
            )

    @staticmethod
    def _assert_mutable(plan: MealPlan) -> None:
        if plan.status in (MealPlanStatus.DONE, MealPlanStatus.ABANDONED):
            raise InvalidMealPlanOperation(f"{plan.status.value} plans are read-only")

    @staticmethod
    def _assert_slot_date_inside_plan(plan: MealPlan, slot_date: date) -> None:
        if not plan.date_start <= slot_date <= plan.date_end:
            raise InvalidMealPlanOperation(f"slot {slot_date} outside plan period")

    @staticmethod
    def _find_slot_index(
        slots: list[MealSlot], slot_date: date, slot_code: SlotCode
    ) -> int:
        for index, slot in enumerate(slots):
            if slot.date == slot_date and slot.slot_code == slot_code:
                return index
        raise InvalidMealPlanOperation(f"slot {slot_date} {slot_code} not found")

    @staticmethod
    def _find_slot_index_or_none(
        slots: list[MealSlot], slot_date: date, slot_code: SlotCode
    ) -> int | None:
        for index, slot in enumerate(slots):
            if slot.date == slot_date and slot.slot_code == slot_code:
                return index
        return None

    @staticmethod
    def _append_slot(
        slots: list[MealSlot], slot_date: date, slot_code: SlotCode
    ) -> int:
        slots.append(MealSlot(date=slot_date, slot_code=slot_code, headcount=None))
        return len(slots) - 1

    @staticmethod
    def _assert_global_slot_code(
        slot_code: SlotCode, slot_codes: tuple[SlotCode, ...]
    ) -> None:
        if slot_code not in slot_codes:
            raise InvalidMealPlanOperation(
                "slot_code must be declared globally before use"
            )

    @staticmethod
    def _assert_item_headcount(item: MealItemInput, slot: MealSlot) -> None:
        if item.item_type not in (MealItemType.RECIPE, MealItemType.INGREDIENT):
            return
        if item.headcount is not None:
            return
        if slot.headcount is not None and slot.headcount > 0:
            return
        raise InvalidMealPlanOperation(
            "headcount is required when adding a recipe or ingredient"
        )

    @staticmethod
    def _renumber(items: list[MealItem]) -> list[MealItem]:
        return [
            item.model_copy(update={"position": index})
            for index, item in enumerate(items)
        ]

    @staticmethod
    def _reorder(
        items: list[MealItem], new_positions: dict[UUID, int]
    ) -> list[MealItem]:
        if {item.uuid for item in items} != set(new_positions):
            raise InvalidMealPlanOperation(
                "new_positions must reference all current items"
            )
        reordered = [
            item.model_copy(update={"position": new_positions[item.uuid]})
            for item in items
        ]
        reordered.sort(key=lambda item: item.position)
        return MealPlanService._renumber(reordered)
