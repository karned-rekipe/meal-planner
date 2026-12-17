from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
import hashlib
import json
from typing import Any

from pydantic import BaseModel, ValidationError

from application.services.meal_plan_service import MealPlanService
from domain.models.household_member import HouseholdMember
from domain.models.household_schedule import HouseholdSchedule, HouseholdScheduleRule
from domain.models.meal_plan import MealPlan
from domain.models.member_meal_routine import MemberMealRoutine
from domain.models.school_vacation_period import SchoolVacationPeriod
from domain.models.tenant_preferences import TenantPreferences


class HouseholdScheduleBundle(BaseModel):
    schedule: HouseholdSchedule
    rules: list[HouseholdScheduleRule]

    @property
    def uuid(self):
        return self.schedule.uuid

    @property
    def version(self):
        return self.schedule.version


@dataclass(frozen=True, slots=True)
class EntityBinding:
    name: str
    model: type[BaseModel]
    list_all: Callable[[], Awaitable[list[Any]]]
    read: Callable[[Any], Awaitable[Any | None]]
    create: Callable[[Any], Awaitable[Any]]
    update: Callable[[Any, Any], Awaitable[Any]]


class PortabilityValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class MealPlannerPortabilityService:
    schema_version = "1.0"

    def __init__(self, bindings: tuple[EntityBinding, ...]) -> None:
        self.bindings = bindings
        self._by_name = {binding.name: binding for binding in bindings}

    async def export_lines(self) -> AsyncIterator[bytes]:
        for binding in self.bindings:
            for entity in await binding.list_all():
                envelope = {
                    "type": binding.name,
                    "schema_version": self.schema_version,
                    "data": entity.model_dump(
                        mode="json", exclude_computed_fields=True
                    ),
                }
                yield (
                    json.dumps(
                        envelope, ensure_ascii=False, separators=(",", ":")
                    ).encode()
                    + b"\n"
                )

    async def object_count(self) -> int:
        count = 0
        for binding in self.bindings:
            count += len(await binding.list_all())
        return count

    async def validate(
        self,
        lines: AsyncIterator[bytes],
        *,
        expected_sha256: str,
    ) -> dict[str, Any]:
        digest = hashlib.sha256()
        counts = {binding.name: 0 for binding in self.bindings}
        collisions: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        async for raw_line in lines:
            digest.update(raw_line)
            binding, entity = self._parse_line(raw_line)
            key = (binding.name, str(entity.uuid))
            if key in seen:
                raise PortabilityValidationError(
                    "duplicate_uuid", f"UUID dupliqué : {key}"
                )
            seen.add(key)
            counts[binding.name] += 1
            existing = await binding.read(entity.uuid)
            if existing is not None and not _same_entity(existing, entity):
                collisions.append({"type": binding.name, "uuid": str(entity.uuid)})
        if digest.hexdigest() != expected_sha256:
            raise PortabilityValidationError(
                "content_checksum_invalid", "Checksum invalide"
            )
        return {
            "valid": True,
            "writes_performed": False,
            "object_count": sum(counts.values()),
            "counts": counts,
            "collisions": collisions,
            "warnings": [],
        }

    async def apply(
        self,
        lines: AsyncIterator[bytes],
        *,
        expected_sha256: str,
        strategy: str,
    ) -> dict[str, Any]:
        if strategy not in {"reject", "merge", "replace_empty_tenant"}:
            raise PortabilityValidationError(
                "collision_strategy_invalid", "Stratégie invalide"
            )
        if strategy == "replace_empty_tenant":
            for binding in self.bindings:
                if await binding.list_all():
                    raise PortabilityValidationError(
                        "tenant_not_empty",
                        "Le tenant cible n'est pas vide",
                    )
        digest = hashlib.sha256()
        result = {"created": 0, "updated": 0, "unchanged": 0}
        async for raw_line in lines:
            digest.update(raw_line)
            binding, entity = self._parse_line(raw_line)
            current = await binding.read(entity.uuid)
            if current is None:
                await binding.create(entity)
                result["created"] += 1
            elif _same_entity(current, entity):
                result["unchanged"] += 1
            elif strategy == "merge":
                await binding.update(current, entity)
                result["updated"] += 1
            else:
                raise PortabilityValidationError(
                    "uuid_collision",
                    f"Collision {binding.name}:{entity.uuid}",
                )
        if digest.hexdigest() != expected_sha256:
            raise PortabilityValidationError(
                "content_checksum_invalid", "Checksum invalide"
            )
        return {**result, "verified": True, "idempotent": True}

    def _parse_line(self, raw_line: bytes) -> tuple[EntityBinding, Any]:
        try:
            payload = json.loads(raw_line)
            if not isinstance(payload, Mapping):
                raise TypeError
            if payload.get("schema_version") != self.schema_version:
                raise PortabilityValidationError(
                    "schema_incompatible", "Version incompatible"
                )
            binding = self._by_name[str(payload["type"])]
            return binding, binding.model.model_validate(payload["data"])
        except PortabilityValidationError:
            raise
        except (
            KeyError,
            TypeError,
            ValueError,
            ValidationError,
            json.JSONDecodeError,
        ) as exc:
            raise PortabilityValidationError(
                "invalid_ndjson",
                "Flux Meal Planner invalide",
            ) from exc


def build_portability_service(
    service: MealPlanService,
) -> MealPlannerPortabilityService:
    meal_plans = service.meal_plan_repository
    preferences = _required(service.tenant_preferences_repository, "tenant preferences")
    schedules = _required(service.household_schedule_repository, "household schedule")
    members = _required(service.household_member_repository, "household members")
    routines = _required(service.member_meal_routine_repository, "member routines")
    vacations = _required(service.school_vacation_period_repository, "school vacations")

    async def list_preferences() -> list[BaseModel]:
        value = await preferences.get_singleton()
        return [value] if value else []

    async def read_preferences(uuid) -> BaseModel | None:
        value = await preferences.get_singleton()
        return value if value and value.uuid == uuid else None

    async def save_preferences(entity: BaseModel) -> BaseModel:
        return await preferences.save_singleton(
            TenantPreferences.model_validate(entity)
        )

    async def list_schedule() -> list[BaseModel]:
        schedule = await schedules.get_singleton()
        if schedule is None:
            return []
        rules = await schedules.list_rules(schedule.uuid)
        return [HouseholdScheduleBundle(schedule=schedule, rules=rules)]

    async def read_schedule(uuid) -> BaseModel | None:
        values = await list_schedule()
        return values[0] if values and values[0].uuid == uuid else None

    async def save_schedule(entity: BaseModel) -> BaseModel:
        bundle = HouseholdScheduleBundle.model_validate(entity)
        saved = await schedules.save_singleton(bundle.schedule)
        rules = await schedules.replace_rules(saved.uuid, bundle.rules)
        return HouseholdScheduleBundle(schedule=saved, rules=rules)

    async def create_routine(entity: BaseModel) -> BaseModel:
        return await routines.create(MemberMealRoutine.model_validate(entity))

    async def update_routine(current: BaseModel, entity: BaseModel) -> BaseModel:
        value = MemberMealRoutine.model_validate(entity).model_copy(
            update={"version": current.version}
        )
        return await routines.save(value, current.version)

    async def save_member(entity: BaseModel) -> BaseModel:
        return await members.save(HouseholdMember.model_validate(entity))

    async def update_repository(
        repository, current: BaseModel, entity: BaseModel
    ) -> BaseModel:
        value = entity.model_copy(update={"version": current.version})
        return await repository.update(value)

    bindings = (
        EntityBinding(
            "tenant_preferences",
            TenantPreferences,
            list_preferences,
            read_preferences,
            save_preferences,
            lambda _current, entity: save_preferences(entity),
        ),
        EntityBinding(
            "household_schedule",
            HouseholdScheduleBundle,
            list_schedule,
            read_schedule,
            save_schedule,
            lambda _current, entity: save_schedule(entity),
        ),
        EntityBinding(
            "household_member",
            HouseholdMember,
            members.list_all,
            members.find,
            save_member,
            lambda _current, entity: save_member(entity),
        ),
        EntityBinding(
            "member_meal_routine",
            MemberMealRoutine,
            routines.list_all,
            routines.find,
            create_routine,
            update_routine,
        ),
        EntityBinding(
            "school_vacation_period",
            SchoolVacationPeriod,
            vacations.find_all,
            vacations.read,
            vacations.create,
            lambda current, entity: update_repository(vacations, current, entity),
        ),
        EntityBinding(
            "meal_plan",
            MealPlan,
            meal_plans.find_all,
            meal_plans.read,
            meal_plans.create,
            lambda current, entity: update_repository(meal_plans, current, entity),
        ),
    )
    return MealPlannerPortabilityService(bindings)


def _required(value: Any | None, name: str) -> Any:
    if value is None:
        raise RuntimeError(f"Portability requires {name}")
    return value


def _same_entity(left: BaseModel, right: BaseModel) -> bool:
    ignored = {"version", "created_at", "updated_at"}
    return left.model_dump(
        mode="json", exclude=ignored, exclude_computed_fields=True
    ) == right.model_dump(
        mode="json",
        exclude=ignored,
        exclude_computed_fields=True,
    )
