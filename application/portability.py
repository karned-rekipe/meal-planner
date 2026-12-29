from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
from typing import Any
from uuid import UUID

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
    stream: Callable[[], AsyncIterator[Any]] | None = None
    count: Callable[[], Awaitable[int]] | None = None
    find_linked: Callable[[Any], Awaitable[Any | None]] | None = None
    singleton: bool = False
    same: Callable[[Any, Any], bool] | None = None


MAX_COLLISION_SAMPLES = 100


class PortabilityValidationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _collect_membership(name: str, entity: Any, seen: _SeenIdentifiers) -> None:
    if name != "household_member" or entity.membership_id is None:
        return
    if not seen.add("membership", str(entity.membership_id)):
        raise PortabilityValidationError(
            "duplicate_membership_link", "Plusieurs personnes utilisent le même compte"
        )


async def _check_target_membership(binding: EntityBinding, entity: Any) -> None:
    if binding.name != "household_member" or entity.membership_id is None:
        return
    if binding.find_linked is None:
        raise PortabilityValidationError(
            "membership_validation_unavailable", "Vérification des comptes indisponible"
        )
    linked = await binding.find_linked(entity.membership_id)
    if linked is not None and linked.uuid != entity.uuid:
        raise PortabilityValidationError(
            "duplicate_membership_link", "Ce compte est déjà lié à une autre personne"
        )


class MealPlannerPortabilityService:
    schema_version = "1.0"

    def __init__(self, bindings: tuple[EntityBinding, ...]) -> None:
        self.bindings = bindings
        self._by_name = {binding.name: binding for binding in bindings}

    async def export_lines(self, expected_count: int | None = None) -> AsyncIterator[bytes]:
        exported = 0
        for binding in self.bindings:
            async for entity in self._entities(binding):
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
                exported += 1
        if expected_count is not None and exported != expected_count:
            raise PortabilityValidationError(
                "export_changed", "Le nombre d'objets a changé pendant l'export"
            )

    async def object_count(self) -> int:
        count = 0
        for binding in self.bindings:
            count += await self._count(binding)
        return count

    @staticmethod
    async def _entities(binding: EntityBinding) -> AsyncIterator[Any]:
        if binding.stream is not None:
            async for entity in binding.stream():
                yield entity
        else:
            for entity in await binding.list_all():
                yield entity

    @staticmethod
    async def _count(binding: EntityBinding) -> int:
        if binding.count is not None:
            return await binding.count()
        return len(await binding.list_all())

    async def validate(
        self,
        lines: AsyncIterator[bytes],
        *,
        expected_sha256: str,
    ) -> dict[str, Any]:
        digest = hashlib.sha256()
        counts = {binding.name: 0 for binding in self.bindings}
        planned = {"create": 0, "update": 0, "unchanged": 0}
        identical = {binding.name: 0 for binding in self.bindings}
        target_state = hashlib.sha256()
        collisions: list[dict[str, str]] = []
        with _SeenIdentifiers() as seen:
            async for raw_line in lines:
                digest.update(raw_line)
                binding, entity = self._parse_line(raw_line)
                key = (binding.name, "singleton" if binding.singleton else str(entity.uuid))
                if not seen.add("entity:" + key[0], key[1]):
                    raise PortabilityValidationError(
                        "duplicate_uuid", f"UUID dupliqué : {key}"
                    )
                if binding.name == "meal_plan":
                    for slot in entity.slots:
                        for person_id in slot.member_ids:
                            seen.add("historical", str(person_id))
                        for item in slot.items:
                            for person_id in item.member_ids:
                                seen.add("historical", str(person_id))
                _collect_membership(binding.name, entity, seen)
                await _check_target_membership(binding, entity)
                counts[binding.name] += 1
                existing = await binding.read(entity.uuid)
                version = None if existing is None else getattr(existing, "version", None)
                if existing is not None and (type(version) is not int or version < 1):
                    raise PortabilityValidationError(
                        "target_version_invalid", "Version de la donnée cible invalide"
                    )
                target_state.update(json.dumps(
                    [binding.name, str(entity.uuid),
                     existing.model_dump(mode="json", exclude_computed_fields=True) if existing else None],
                    ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                ).encode() + b"\n")
                if existing is None:
                    planned["create"] += 1
                elif _same_bound_entity(binding, existing, entity):
                    planned["unchanged"] += 1
                    identical[binding.name] += 1
                else:
                    planned["update"] += 1
                    if len(collisions) < MAX_COLLISION_SAMPLES:
                        collisions.append({"type": binding.name, "uuid": str(entity.uuid),
                                           "target_uuid": str(existing.uuid)})
            if digest.hexdigest() != expected_sha256:
                raise PortabilityValidationError(
                    "content_checksum_invalid", "Checksum invalide"
                )
            warnings: list[str] = []
            members = self._by_name.get("household_member")
            if members is not None:
                missing = 0
                for identifier in seen.identifiers("historical"):
                    person_id = UUID(identifier)
                    if (
                        not seen.contains("entity:household_member", str(person_id))
                        and await members.read(person_id) is None
                    ):
                        missing += 1
                if missing:
                    warnings.append(
                        f"Les repas mentionnent {missing} personne(s) absente(s) "
                        "du fichier et du foyer cible. Les repas seront conservés."
                    )
            linked_memberships = list(seen.identifiers("membership"))
        target_counts = {binding.name: await self._count(binding) for binding in self.bindings}
        empty_import_ready = all(
            count <= 1 if binding.singleton else count == identical[binding.name]
            for binding in self.bindings
            for count in (target_counts[binding.name],)
        )
        return {
            "valid": True,
            "writes_performed": False,
            "object_count": sum(counts.values()),
            "counts": counts,
            "target_counts": target_counts,
            "empty_import_ready": empty_import_ready,
            "planned": planned,
            "target_state_sha256": target_state.hexdigest(),
            "collisions": collisions,
            "collision_count": planned["update"],
            "collisions_truncated": planned["update"] > len(collisions),
            "linked_membership_ids": linked_memberships,
            "warnings": ([*warnings, "La liste des conflits est limitée aux 100 premiers éléments."]
                         if planned["update"] > len(collisions) else warnings),
        }
    async def apply(
        self,
        lines: AsyncIterator[bytes] | None,
        *,
        expected_sha256: str,
        strategy: str,
        source_path: Path | None = None,
    ) -> dict[str, Any]:
        if strategy not in {"reject", "merge", "replace_empty_tenant"}:
            raise PortabilityValidationError(
                "collision_strategy_invalid", "Stratégie invalide"
            )
        if (lines is None) == (source_path is None):
            raise ValueError("Exactly one input source is required")
        result = {"created": 0, "updated": 0, "unchanged": 0}
        with source_path.open("rb") if source_path else tempfile.TemporaryFile() as spool:
            await self._index_source(lines, source_path, spool, expected_sha256)
            if strategy == "replace_empty_tenant":
                await self._require_empty_or_replay(spool)
            spool.seek(0)
            for raw_line in spool:
                binding, entity = self._parse_line(raw_line)
                current = await binding.read(entity.uuid)
                if current is None:
                    await binding.create(entity)
                    await self._verify_persisted(binding, entity)
                    result["created"] += 1
                elif _same_bound_entity(binding, current, entity):
                    result["unchanged"] += 1
                elif strategy == "merge" or (strategy == "replace_empty_tenant" and binding.singleton):
                    await binding.update(current, entity)
                    await self._verify_persisted(binding, entity)
                    result["updated"] += 1
                else:
                    raise PortabilityValidationError(
                        "uuid_collision", f"Collision {binding.name}:{entity.uuid}",
                    )
        return {**result, "verified": True, "idempotent": True}

    async def _index_source(
        self, lines: AsyncIterator[bytes] | None, source_path: Path | None,
        spool: Any, expected_sha256: str,
    ) -> None:
        digest = hashlib.sha256()
        source = _file_lines(spool) if source_path else lines
        assert source is not None
        with _SeenIdentifiers() as seen:
            async for raw_line in source:
                digest.update(raw_line)
                binding, entity = self._parse_line(raw_line)
                identifier = "singleton" if binding.singleton else str(entity.uuid)
                if not seen.add("entity:" + binding.name, identifier):
                    raise PortabilityValidationError("duplicate_uuid", "UUID dupliqué")
                _collect_membership(binding.name, entity, seen)
                await _check_target_membership(binding, entity)
                if source_path is None:
                    spool.write(raw_line)
        if digest.hexdigest() != expected_sha256:
            raise PortabilityValidationError("content_checksum_invalid", "Checksum invalide")

    async def _require_empty_or_replay(self, spool: Any) -> None:
        counts = {binding.name: await self._count(binding) for binding in self.bindings if not binding.singleton}
        matched = dict.fromkeys(counts, 0)
        spool.seek(0)
        for raw_line in spool:
            binding, entity = self._parse_line(raw_line)
            if binding.singleton or not counts[binding.name]:
                continue
            current = await binding.read(entity.uuid)
            if current is None:
                continue
            if not _same_bound_entity(binding, current, entity):
                raise PortabilityValidationError("tenant_not_empty", "Le tenant cible n'est pas vide")
            matched[binding.name] += 1
        for binding in self.bindings:
            if not binding.singleton and (matched[binding.name] != counts[binding.name]
                                           or await self._count(binding) != counts[binding.name]):
                raise PortabilityValidationError("tenant_not_empty", "Le tenant cible n'est pas vide")

    @staticmethod
    async def _verify_persisted(binding: EntityBinding, entity: Any) -> None:
        persisted = await binding.read(entity.uuid)
        if persisted is None or not _same_bound_entity(binding, persisted, entity):
            raise PortabilityValidationError(
                "persisted_mismatch",
                f"Objet importé non vérifié : {binding.name}:{entity.uuid}",
            )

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

    async def list_preferences() -> list[Any]:
        value = await preferences.get_singleton()
        return [value] if value else []

    async def read_preferences(uuid) -> Any | None:
        return await preferences.get_singleton()

    async def save_preferences(entity: Any) -> Any:
        return await preferences.save_singleton(
            TenantPreferences.model_validate(entity)
        )

    async def list_schedule() -> list[Any]:
        schedule = await schedules.get_singleton()
        if schedule is None:
            return []
        rules = await schedules.list_rules(schedule.uuid)
        return [HouseholdScheduleBundle(schedule=schedule, rules=rules)]

    async def read_schedule(uuid) -> Any | None:
        values = await list_schedule()
        return values[0] if values else None

    async def save_schedule(entity: Any) -> Any:
        bundle = HouseholdScheduleBundle.model_validate(entity)
        saved = await schedules.save_singleton(bundle.schedule)
        rules = await schedules.replace_rules(saved.uuid, bundle.rules)
        return HouseholdScheduleBundle(schedule=saved, rules=rules)

    async def create_routine(entity: Any) -> Any:
        return await routines.create(MemberMealRoutine.model_validate(entity))

    async def update_routine(current: Any, entity: Any) -> Any:
        value = MemberMealRoutine.model_validate(entity).model_copy(
            update={"version": current.version}
        )
        return await routines.save(value, current.version)

    async def save_member(entity: Any) -> Any:
        return await members.save(HouseholdMember.model_validate(entity))

    async def update_repository(repository, current: Any, entity: Any) -> Any:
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
            singleton=True,
            same=_same_preferences,
        ),
        EntityBinding(
            "household_schedule",
            HouseholdScheduleBundle,
            list_schedule,
            read_schedule,
            save_schedule,
            lambda _current, entity: save_schedule(entity),
            singleton=True,
            same=_same_schedule,
        ),
        _with_stream(
            EntityBinding(
                "household_member", HouseholdMember, members.list_all, members.find,
                save_member, lambda _current, entity: save_member(entity),
                find_linked=members.find_by_membership_id,
            ),
            members,
        ),
        _with_stream(
            EntityBinding(
                "member_meal_routine", MemberMealRoutine, routines.list_all,
                routines.find, create_routine, update_routine,
            ),
            routines,
        ),
        _with_stream(
            EntityBinding(
                "school_vacation_period", SchoolVacationPeriod, vacations.find_all,
                vacations.read, vacations.create,
                lambda current, entity: update_repository(vacations, current, entity),
            ),
            vacations,
        ),
        _with_stream(
            EntityBinding(
                "meal_plan", MealPlan, meal_plans.find_all, meal_plans.read,
                meal_plans.create,
                lambda current, entity: update_repository(meal_plans, current, entity),
            ),
            meal_plans,
        ),
    )
    return MealPlannerPortabilityService(bindings)


def _with_stream(binding: EntityBinding, repository: Any) -> EntityBinding:
    stream = getattr(repository, "stream_portability", None)
    count = getattr(repository, "count_portability", None)
    if callable(stream) and callable(count):
        return replace(binding, stream=stream, count=count)
    return binding


class _SeenIdentifiers:
    """Use a private on-disk index so duplicate detection does not grow in RAM."""

    def __enter__(self) -> _SeenIdentifiers:
        self._directory = tempfile.TemporaryDirectory(prefix="shopping-portability-index-")
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(Path(self._directory.name) / "seen.sqlite")
            connection.execute("PRAGMA journal_mode=OFF")
            connection.execute("CREATE TABLE seen (kind TEXT, identifier TEXT, PRIMARY KEY(kind, identifier))")
        except BaseException:
            if connection is not None:
                connection.close()
            self._directory.cleanup()
            raise
        assert connection is not None
        self._connection = connection
        return self

    def add(self, kind: str, identifier: str) -> bool:
        cursor = self._connection.execute(
            "INSERT OR IGNORE INTO seen VALUES (?, ?)", (kind, identifier),
        )
        return cursor.rowcount == 1

    def __exit__(self, *_: object) -> None:
        try:
            self._connection.close()
        finally:
            self._directory.cleanup()


    def contains(self, kind: str, identifier: str) -> bool:
        return self._connection.execute(
            "SELECT 1 FROM seen WHERE kind = ? AND identifier = ?", (kind, identifier),
        ).fetchone() is not None

    def identifiers(self, kind: str) -> Iterator[str]:
        for row in self._connection.execute(
            "SELECT identifier FROM seen WHERE kind = ? ORDER BY identifier", (kind,),
        ):
            yield str(row[0])


async def _file_lines(source: Any) -> AsyncIterator[bytes]:
    while line := source.readline():
        yield line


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


def _same_bound_entity(binding: EntityBinding, left: BaseModel, right: BaseModel) -> bool:
    return binding.same(left, right) if binding.same is not None else _same_entity(left, right)


def _same_preferences(left: TenantPreferences, right: TenantPreferences) -> bool:
    return _same_entity(left, right.model_copy(update={"uuid": left.uuid}))


def _same_schedule(left: HouseholdScheduleBundle, right: HouseholdScheduleBundle) -> bool:
    schedule = right.schedule.model_copy(update={"uuid": left.schedule.uuid})
    rules = [item.model_copy(update={"household_schedule_id": left.schedule.uuid})
             for item in right.rules]
    return _same_entity(left, right.model_copy(update={"schedule": schedule, "rules": rules}))
