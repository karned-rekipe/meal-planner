from __future__ import annotations

from collections.abc import AsyncIterator
import asyncio
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

from pydantic import BaseModel
import pytest

from application.portability import (
    EntityBinding,
    MealPlannerPortabilityService,
    PortabilityValidationError,
    build_portability_service,
)
from adapters.output.memory.repositories.household_schedule_repository import InMemoryHouseholdScheduleRepository
from adapters.output.memory.repositories.tenant_preferences_repository import InMemoryTenantPreferencesRepository
from domain.models.enums import DayOfWeek, MealItemType, MemberType, SchoolPeriodType, SchoolZone, WeekParity
from domain.models.household_member import HouseholdMember
from domain.models.household_schedule import HouseholdSchedule, HouseholdScheduleRule
from domain.models.meal_item import MealItem
from domain.models.meal_plan import MealPlan
from domain.models.meal_slot import MealSlot
from domain.models.tenant_preferences import TenantPreferences


class PortableItem(BaseModel):
    uuid: UUID
    name: str
    version: int = 1


class FakeRepository:
    def __init__(self) -> None:
        self.items: dict[UUID, PortableItem] = {}
        self.streamed = 0

    async def list_all(self) -> list[BaseModel]:
        return list(self.items.values())

    async def stream_portability(self) -> AsyncIterator[BaseModel]:
        for item in self.items.values():
            self.streamed += 1
            yield item

    async def count_portability(self) -> int:
        return len(self.items)

    async def read(self, uuid: UUID) -> BaseModel | None:
        return self.items.get(uuid)

    async def find_linked(self, membership_id: UUID) -> BaseModel | None:
        return next((item for item in self.items.values()
                     if getattr(item, "membership_id", None) == membership_id), None)

    async def create(self, entity: BaseModel) -> BaseModel:
        item = PortableItem.model_validate(entity)
        self.items[item.uuid] = item
        return item

    async def update(self, current: BaseModel, entity: BaseModel) -> BaseModel:
        del current
        item = PortableItem.model_validate(entity)
        self.items[item.uuid] = item
        return item


async def _lines(content: bytes) -> AsyncIterator[bytes]:
    for line in content.splitlines(keepends=True):
        yield line


async def test_historical_people_missing_from_archive_and_target_are_reported_and_preserved() -> None:
    class ModelRepository(FakeRepository):
        async def create(self, entity: BaseModel) -> BaseModel:
            self.items[entity.uuid] = entity
            return entity

    source_members, source_plans = ModelRepository(), ModelRepository()
    target_members, target_plans = ModelRepository(), ModelRepository()
    source_person = HouseholdMember(name="A", member_type=MemberType.RESIDENT, color="#123456")
    target_person = HouseholdMember(name="B", member_type=MemberType.RESIDENT, color="#234567")
    missing_person = UUID(int=444)
    source_members.items[source_person.uuid] = source_person
    target_members.items[target_person.uuid] = target_person
    plan = MealPlan(
        name="Historique", date_start=date(2026, 1, 1), date_end=date(2026, 1, 1),
        slots=[MealSlot(date=date(2026, 1, 1), slot_code="lunch",
                        member_ids=[source_person.uuid, target_person.uuid, missing_person],
                        items=[MealItem(position=0, item_type=MealItemType.NOTE,
                                        note="Repas", member_ids=[missing_person])])],
    )
    source_plans.items[plan.uuid] = plan

    def bindings(members: ModelRepository, plans: ModelRepository) -> tuple[EntityBinding, ...]:
        return (
            EntityBinding("household_member", HouseholdMember, members.list_all, members.read,
                          members.create, members.update, find_linked=members.find_linked),
            EntityBinding("meal_plan", MealPlan, plans.list_all, plans.read, plans.create, plans.update),
        )

    source = MealPlannerPortabilityService(bindings(source_members, source_plans))
    target = MealPlannerPortabilityService(bindings(target_members, target_plans))
    content = b"".join([line async for line in source.export_lines()])
    digest = sha256(content).hexdigest()
    preview = await target.validate(_lines(content), expected_sha256=digest)
    assert preview["writes_performed"] is False
    assert len(preview["warnings"]) == 1 and "1 personne(s)" in preview["warnings"][0]
    assert not target_plans.items
    result = await target.apply(_lines(content), expected_sha256=digest, strategy="merge")
    assert result["verified"] is True
    persisted = target_plans.items[plan.uuid]
    assert persisted.slots[0].member_ids == plan.slots[0].member_ids
    assert persisted.slots[0].items[0].member_ids == [missing_person]
    assert sha256(content).hexdigest() == digest

    target_members.items[missing_person] = HouseholdMember(
        uuid=missing_person, name="C", member_type=MemberType.RESIDENT, color="#345678",
    )
    preview = await target.validate(_lines(content), expected_sha256=digest)
    assert preview["warnings"] == []


def _singletons(preferences, schedules) -> MealPlannerPortabilityService:
    unused = MagicMock()
    return build_portability_service(SimpleNamespace(
        tenant_preferences_repository=preferences,
        household_schedule_repository=schedules,
        household_member_repository=unused,
        member_meal_routine_repository=unused,
        school_vacation_period_repository=unused,
        meal_plan_repository=unused,
    ))


@pytest.mark.parametrize("strategy", ["merge", "replace_empty_tenant"])
async def test_singleton_preferences_preview_replace_and_replay(strategy: str) -> None:
    source, target = InMemoryTenantPreferencesRepository(), InMemoryTenantPreferencesRepository()
    source_settings = TenantPreferences(timezone="Europe/London")
    target_settings = TenantPreferences(timezone="Europe/Paris")
    await source.save_singleton(source_settings)
    await target.save_singleton(target_settings)
    exporter = _singletons(source, InMemoryHouseholdScheduleRepository())
    importer = _singletons(target, InMemoryHouseholdScheduleRepository())
    source_binding = exporter._by_name["tenant_preferences"]
    target_binding = importer._by_name["tenant_preferences"]
    source_service = MealPlannerPortabilityService((source_binding,))
    target_service = MealPlannerPortabilityService((target_binding,))
    content = b"".join([line async for line in source_service.export_lines()])
    digest = sha256(content).hexdigest()
    preview = await target_service.validate(_lines(content), expected_sha256=digest)
    assert preview["planned"] == {"create": 0, "update": 1, "unchanged": 0}
    assert preview["empty_import_ready"] is True
    assert preview["collisions"][0]["target_uuid"] == str(target_settings.uuid)
    assert await target.get_singleton() == target_settings
    await target.save_singleton(target_settings.model_copy(update={"timezone": "Europe/Madrid"}))
    edited = await target_service.validate(_lines(content), expected_sha256=digest)
    assert edited["target_state_sha256"] != preview["target_state_sha256"]
    await target.save_singleton(target_settings)
    await target.delete(target_settings.uuid)
    replacement = target_settings.model_copy(update={"uuid": UUID(int=900)})
    await target.save_singleton(replacement)
    changed = await target_service.validate(_lines(content), expected_sha256=digest)
    assert changed["target_state_sha256"] != preview["target_state_sha256"]
    await target.delete(replacement.uuid)
    await target.save_singleton(target_settings)
    with pytest.raises(PortabilityValidationError, match="Collision"):
        await target_service.apply(_lines(content), expected_sha256=digest, strategy="reject")
    assert await target.get_singleton() == target_settings
    result = await target_service.apply(_lines(content), expected_sha256=digest, strategy=strategy)
    saved = await target.get_singleton()
    assert saved is not None and saved.uuid == target_settings.uuid and saved.timezone == "Europe/London"
    assert result["updated"] == 1 and result["verified"] is True
    replay = await target_service.apply(_lines(content), expected_sha256=digest, strategy=strategy)
    assert replay["unchanged"] == 1


@pytest.mark.parametrize("strategy", ["merge", "replace_empty_tenant"])
async def test_singleton_schedule_retains_target_id_and_remaps_rule_parent(strategy: str) -> None:
    source, target = InMemoryHouseholdScheduleRepository(), InMemoryHouseholdScheduleRepository()
    source_schedule = HouseholdSchedule(school_zone=SchoolZone.B)
    target_schedule = HouseholdSchedule(school_zone=SchoolZone.A)
    await source.save_singleton(source_schedule)
    await target.save_singleton(target_schedule)
    rule = HouseholdScheduleRule(household_schedule_id=source_schedule.uuid,
                                 week_parity=WeekParity.EVEN, school_period_type=SchoolPeriodType.REGULAR,
                                 day_of_week=DayOfWeek.MONDAY, meal_slot_code="lunch",
                                 headcount=1, member_ids=[UUID(int=123)])
    await source.replace_rules(source_schedule.uuid, [rule])
    exporter = _singletons(InMemoryTenantPreferencesRepository(), source)
    importer = _singletons(InMemoryTenantPreferencesRepository(), target)
    source_service = MealPlannerPortabilityService((exporter._by_name["household_schedule"],))
    target_service = MealPlannerPortabilityService((importer._by_name["household_schedule"],))
    content = b"".join([line async for line in source_service.export_lines()])
    digest = sha256(content).hexdigest()
    preview = await target_service.validate(_lines(content), expected_sha256=digest)
    assert preview["planned"]["update"] == 1
    result = await target_service.apply(_lines(content), expected_sha256=digest, strategy=strategy)
    saved = await target.get_singleton()
    rules = await target.list_rules(target_schedule.uuid)
    assert saved is not None and saved.uuid == target_schedule.uuid and saved.school_zone == SchoolZone.B
    assert len(rules) == 1 and rules[0].household_schedule_id == target_schedule.uuid
    assert result["updated"] == 1 and result["verified"] is True
    replay = await target_service.apply(_lines(content), expected_sha256=digest, strategy=strategy)
    assert replay["unchanged"] == 1


async def test_multiple_singleton_documents_are_refused_in_preview() -> None:
    source = InMemoryTenantPreferencesRepository()
    await source.save_singleton(TenantPreferences())
    service = _singletons(source, InMemoryHouseholdScheduleRepository())
    singleton = MealPlannerPortabilityService((service._by_name["tenant_preferences"],))
    content = b"".join([line async for line in singleton.export_lines()])
    second = json.loads(content)
    second["data"]["uuid"] = str(UUID(int=999))
    content += (json.dumps(second) + "\n").encode()
    with pytest.raises(PortabilityValidationError) as error:
        await singleton.validate(_lines(content), expected_sha256=sha256(content).hexdigest())
    assert error.value.code == "duplicate_uuid"


@pytest.mark.parametrize("use_file", [False, True])
async def test_empty_tenant_import_resumes_an_identical_subset(tmp_path, use_file: bool) -> None:
    source, target = FakeRepository(), FakeRepository()
    first = PortableItem(uuid=UUID(int=101), name="premier")
    second = PortableItem(uuid=UUID(int=102), name="second")
    source.items.update({first.uuid: first, second.uuid: second})
    target.items[first.uuid] = first
    exporter = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, source.list_all, source.read, source.create, source.update),))
    importer = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, target.list_all, target.read, target.create, target.update),))
    content = b"".join([line async for line in exporter.export_lines()])
    digest = sha256(content).hexdigest()
    source_path = tmp_path / "source.ndjson"
    source_path.write_bytes(content)
    async def apply():
        return await importer.apply(None if use_file else _lines(content),
                                    source_path=source_path if use_file else None,
                                    expected_sha256=digest, strategy="replace_empty_tenant")
    resumed = await apply()
    assert resumed["created"] == 1 and resumed["unchanged"] == 1 and resumed["verified"] is True
    assert target.items == source.items
    replay = await apply()
    assert replay["created"] == 0 and replay["unchanged"] == 2


async def test_empty_tenant_conflict_is_refused_before_updating_settings() -> None:
    source_p, target_p = InMemoryTenantPreferencesRepository(), InMemoryTenantPreferencesRepository()
    source_settings = TenantPreferences(timezone="Europe/London")
    target_settings = TenantPreferences(timezone="Europe/Paris")
    await source_p.save_singleton(source_settings)
    await target_p.save_singleton(target_settings)
    source, target = FakeRepository(), FakeRepository()
    incoming = PortableItem(uuid=UUID(int=101), name="source")
    foreign = PortableItem(uuid=UUID(int=102), name="existant")
    source.items[incoming.uuid] = incoming
    target.items[foreign.uuid] = foreign
    source_bindings = (_singletons(source_p, InMemoryHouseholdScheduleRepository())._by_name["tenant_preferences"],
                       EntityBinding("item", PortableItem, source.list_all, source.read, source.create, source.update))
    target_bindings = (_singletons(target_p, InMemoryHouseholdScheduleRepository())._by_name["tenant_preferences"],
                       EntityBinding("item", PortableItem, target.list_all, target.read, target.create, target.update))
    exporter, importer = MealPlannerPortabilityService(source_bindings), MealPlannerPortabilityService(target_bindings)
    content = b"".join([line async for line in exporter.export_lines()])
    with pytest.raises(PortabilityValidationError) as error:
        await importer.apply(_lines(content), expected_sha256=sha256(content).hexdigest(),
                             strategy="replace_empty_tenant")
    assert error.value.code == "tenant_not_empty"
    assert await target_p.get_singleton() == target_settings
    assert target.items == {foreign.uuid: foreign}


async def test_apply_checks_checksum_and_duplicate_ids_before_writes() -> None:
    source, target = FakeRepository(), FakeRepository()
    item = PortableItem(uuid=UUID(int=101), name="test")
    source.items[item.uuid] = item
    exporter = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, source.list_all, source.read, source.create, source.update),))
    importer = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, target.list_all, target.read, target.create, target.update),))
    content = b"".join([line async for line in exporter.export_lines()])
    with pytest.raises(PortabilityValidationError) as error:
        await importer.apply(_lines(content), expected_sha256="0" * 64, strategy="merge")
    assert error.value.code == "content_checksum_invalid" and not target.items
    duplicate = content + content
    with pytest.raises(PortabilityValidationError) as error:
        await importer.apply(_lines(duplicate), expected_sha256=sha256(duplicate).hexdigest(), strategy="merge")
    assert error.value.code == "duplicate_uuid" and not target.items


@pytest.mark.parametrize("mode", ["validate", "apply"])
async def test_temporary_index_is_removed_on_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    target = FakeRepository()
    service = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, target.list_all, target.read, target.create, target.update),))
    item = PortableItem(uuid=UUID(int=101), name="test")
    content = (b'{"type":"item","schema_version":"1.0","data":'
               + item.model_dump_json().encode() + b"}\n")

    async def interrupted() -> AsyncIterator[bytes]:
        yield content
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        if mode == "validate":
            await service.validate(interrupted(), expected_sha256=sha256(content).hexdigest())
        else:
            await service.apply(interrupted(), expected_sha256=sha256(content).hexdigest(), strategy="merge")
    assert not list(tmp_path.iterdir())
    assert target.items == {}


async def test_validation_detects_duplicate_at_end_of_large_stream() -> None:
    target = FakeRepository()
    service = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, target.list_all, target.read, target.create, target.update),))

    def line(number: int) -> bytes:
        item = PortableItem(uuid=UUID(int=number + 1), name="test")
        return (b'{"type":"item","schema_version":"1.0","data":'
                + item.model_dump_json().encode() + b"}\n")

    async def stream() -> AsyncIterator[bytes]:
        for number in range(10_000):
            yield line(number)
        yield line(0)

    with pytest.raises(PortabilityValidationError) as error:
        await service.validate(stream(), expected_sha256="0" * 64)
    assert error.value.code == "duplicate_uuid"
    assert target.items == {}


async def test_preview_inventories_linked_memberships_and_rejects_duplicates() -> None:
    source, target = FakeRepository(), FakeRepository()
    membership_id = UUID("019b2e68-0000-7000-8000-000000000086")
    first = HouseholdMember(name="A", member_type=MemberType.RESIDENT,
                            color="#123456", membership_id=membership_id)
    second = HouseholdMember(name="B", member_type=MemberType.RESIDENT,
                             color="#234567", membership_id=membership_id)
    source.items[first.uuid] = first  # type: ignore[assignment]
    exporter = MealPlannerPortabilityService((EntityBinding(
        "household_member", HouseholdMember, source.list_all, source.read, source.create, source.update,
    ),))
    importer = MealPlannerPortabilityService((EntityBinding(
        "household_member", HouseholdMember, target.list_all, target.read, target.create, target.update,
        find_linked=target.find_linked,
    ),))
    content = b"".join([line async for line in exporter.export_lines()])
    result = await importer.validate(_lines(content), expected_sha256=sha256(content).hexdigest())
    assert result["linked_membership_ids"] == [str(membership_id)]
    assert result["writes_performed"] is False and not target.items
    source.items[second.uuid] = second  # type: ignore[assignment]
    content = b"".join([line async for line in exporter.export_lines()])
    with pytest.raises(PortabilityValidationError) as error:
        await importer.validate(_lines(content), expected_sha256=sha256(content).hexdigest())
    assert error.value.code == "duplicate_membership_link" and not target.items


async def test_preview_rejects_membership_already_linked_to_another_target_person() -> None:
    source, target = FakeRepository(), FakeRepository()
    membership_id = UUID("019b2e68-0000-7000-8000-000000000086")
    incoming = HouseholdMember(name="A", member_type=MemberType.RESIDENT,
                               color="#123456", membership_id=membership_id)
    occupant = HouseholdMember(name="B", member_type=MemberType.RESIDENT,
                               color="#234567", membership_id=membership_id)
    source.items[incoming.uuid] = incoming  # type: ignore[assignment]
    target.items[occupant.uuid] = occupant  # type: ignore[assignment]
    exporter = MealPlannerPortabilityService((EntityBinding(
        "household_member", HouseholdMember, source.list_all, source.read, source.create, source.update,
    ),))
    importer = MealPlannerPortabilityService((EntityBinding(
        "household_member", HouseholdMember, target.list_all, target.read, target.create, target.update,
        find_linked=target.find_linked,
    ),))
    content = b"".join([line async for line in exporter.export_lines()])
    before = dict(target.items)
    with pytest.raises(PortabilityValidationError) as error:
        await importer.validate(_lines(content), expected_sha256=sha256(content).hexdigest())
    assert error.value.code == "duplicate_membership_link"
    assert target.items == before

    target.items.clear()
    target.items[incoming.uuid] = incoming  # type: ignore[assignment]
    report = await importer.validate(_lines(content), expected_sha256=sha256(content).hexdigest())
    assert report["linked_membership_ids"] == [str(membership_id)]
    assert report["planned"]["unchanged"] == 1


async def test_preview_requires_link_lookup_when_membership_is_present() -> None:
    target = FakeRepository()
    incoming = HouseholdMember(name="A", member_type=MemberType.RESIDENT,
                               color="#123456", membership_id=UUID(int=86))
    target.items[incoming.uuid] = incoming  # type: ignore[assignment]
    service = MealPlannerPortabilityService((EntityBinding(
        "household_member", HouseholdMember, target.list_all, target.read, target.create, target.update,
    ),))
    content = b"".join([line async for line in service.export_lines()])
    with pytest.raises(PortabilityValidationError) as error:
        await service.validate(_lines(content), expected_sha256=sha256(content).hexdigest())
    assert error.value.code == "membership_validation_unavailable"


@pytest.mark.parametrize("existing", [False, True])
async def test_import_rejects_an_unpersisted_change(existing: bool) -> None:
    class SilentFailureRepository(FakeRepository):
        async def create(self, entity: BaseModel) -> BaseModel:
            return entity

        async def update(self, current: BaseModel, entity: BaseModel) -> BaseModel:
            return entity

    source = FakeRepository()
    target = SilentFailureRepository()
    item = PortableItem(uuid=UUID(int=86), name="imported")
    source.items[item.uuid] = item
    if existing:
        target.items[item.uuid] = item.model_copy(update={"name": "old"})
    exporter = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, source.list_all, source.read, source.create, source.update,
    ),))
    importer = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, target.list_all, target.read, target.create, target.update,
    ),))
    content = b"".join([line async for line in exporter.export_lines()])

    with pytest.raises(PortabilityValidationError) as error:
        await importer.apply(_lines(content), expected_sha256=sha256(content).hexdigest(),
                             strategy="merge")

    assert error.value.code == "persisted_mismatch"


async def test_export_streams_without_loading_all() -> None:
    source = FakeRepository()
    for number in range(250):
        item = PortableItem(uuid=UUID(int=number + 1), name=f"item-{number}")
        source.items[item.uuid] = item
    exporter = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, source.list_all, source.read, source.create, source.update,
        source.stream_portability, source.count_portability,
    ),))

    assert await exporter.object_count() == 250
    stream = exporter.export_lines(expected_count=250)
    assert b'"name":"item-0"' in await anext(stream)
    assert source.streamed == 1
    assert len([line async for line in stream]) == 249


async def test_export_fails_if_object_count_changes() -> None:
    source = FakeRepository()
    item = PortableItem(uuid=UUID(int=1), name="item")
    source.items[item.uuid] = item
    exporter = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, source.list_all, source.read, source.create, source.update,
        source.stream_portability, source.count_portability,
    ),))
    with pytest.raises(PortabilityValidationError, match="changé"):
        _ = [line async for line in exporter.export_lines(expected_count=2)]


async def test_export_import_replay_does_not_duplicate_planning_objects() -> None:
    source = FakeRepository()
    target = FakeRepository()
    item = PortableItem(
        uuid=UUID("019b2e68-0000-7000-8000-000000000086"),
        name="portable",
    )
    source.items[item.uuid] = item
    exporter = MealPlannerPortabilityService(
        (
            EntityBinding(
                "item",
                PortableItem,
                source.list_all,
                source.read,
                source.create,
                source.update,
            ),
        )
    )
    importer = MealPlannerPortabilityService(
        (
            EntityBinding(
                "item",
                PortableItem,
                target.list_all,
                target.read,
                target.create,
                target.update,
            ),
        )
    )
    content = b"".join([line async for line in exporter.export_lines()])
    digest = sha256(content).hexdigest()

    dry_run = await importer.validate(_lines(content), expected_sha256=digest)
    first = await importer.apply(
        _lines(content), expected_sha256=digest, strategy="merge"
    )
    replay = await importer.apply(
        _lines(content), expected_sha256=digest, strategy="merge"
    )

    assert dry_run["writes_performed"] is False
    assert first["created"] == 1
    assert replay["unchanged"] == 1
    assert list(target.items.values()) == [item]


async def test_dry_run_counts_creations_updates_and_unchanged_without_writes() -> None:
    source, target = FakeRepository(), FakeRepository()
    exporter = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, source.list_all, source.read, source.create, source.update,
    ),))
    importer = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, target.list_all, target.read, target.create, target.update,
    ),))
    created = PortableItem(uuid=UUID(int=101), name="new")
    updated = PortableItem(uuid=UUID(int=102), name="updated")
    unchanged = PortableItem(uuid=UUID(int=103), name="same")
    source.items.update({item.uuid: item for item in (created, updated, unchanged)})
    target.items[updated.uuid] = updated.model_copy(update={"name": "old"})
    target.items[unchanged.uuid] = unchanged
    before = dict(target.items)
    content = b"".join([line async for line in exporter.export_lines()])
    digest = sha256(content).hexdigest()

    report = await importer.validate(_lines(content), expected_sha256=digest)
    assert report["planned"] == {"create": 1, "update": 1, "unchanged": 1}
    assert target.items == before
    target.items[updated.uuid] = target.items[updated.uuid].model_copy(update={"version": 2})
    changed = await importer.validate(_lines(content), expected_sha256=digest)
    assert changed["planned"] == report["planned"]
    assert changed["target_state_sha256"] != report["target_state_sha256"]
    target.items[updated.uuid] = before[updated.uuid]
    result = await importer.apply(_lines(content), expected_sha256=digest, strategy="merge")
    assert (result["created"], result["updated"], result["unchanged"]) == (1, 1, 1)
    replay = await importer.validate(_lines(content), expected_sha256=digest)
    assert replay["planned"] == {"create": 0, "update": 0, "unchanged": 3}


@pytest.mark.parametrize("state,ready", [("empty", True), ("partial", True), ("foreign", False), ("changed", False)])
async def test_empty_import_preview_detects_existing_target_data(state: str, ready: bool) -> None:
    source, target = FakeRepository(), FakeRepository()
    first = PortableItem(uuid=UUID(int=101), name="premier")
    second = PortableItem(uuid=UUID(int=102), name="second")
    source.items.update({first.uuid: first, second.uuid: second})
    if state == "partial":
        target.items[first.uuid] = first
    elif state == "foreign":
        foreign = PortableItem(uuid=UUID(int=103), name="autre")
        target.items[foreign.uuid] = foreign
    elif state == "changed":
        target.items[first.uuid] = first.model_copy(update={"name": "modifié"})
    exporter = MealPlannerPortabilityService((EntityBinding("item", PortableItem, source.list_all, source.read, source.create, source.update),))
    importer = MealPlannerPortabilityService((EntityBinding("item", PortableItem, target.list_all, target.read, target.create, target.update),))
    content = b"".join([line async for line in exporter.export_lines()])
    original = dict(target.items)

    report = await importer.validate(_lines(content), expected_sha256=sha256(content).hexdigest())

    assert report["empty_import_ready"] is ready
    assert report["target_counts"] == {"item": len(original)}
    assert target.items == original


@pytest.mark.parametrize("count", [0, 100, 101, 250])
async def test_collision_report_is_bounded_and_complete(count: int) -> None:
    source, target = FakeRepository(), FakeRepository()
    for number in range(count):
        item = PortableItem(uuid=UUID(int=number + 1), name=f"new-{number}")
        source.items[item.uuid] = item
        target.items[item.uuid] = item.model_copy(update={"name": f"old-{number}"})
    exporter = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, source.list_all, source.read, source.create, source.update),))
    importer = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, target.list_all, target.read, target.create, target.update),))
    content = b"".join([line async for line in exporter.export_lines()])
    before = dict(target.items)
    report = await importer.validate(_lines(content), expected_sha256=sha256(content).hexdigest())
    assert report["collision_count"] == report["planned"]["update"] == count
    assert len(report["collisions"]) == min(count, 100)
    assert report["collisions_truncated"] is (count > 100)
    assert bool(report["warnings"]) is (count > 100)
    assert target.items == before
    if count > 100:
        last = UUID(int=count)
        target.items[last] = target.items[last].model_copy(update={"version": 2})
        changed = await importer.validate(_lines(content), expected_sha256=sha256(content).hexdigest())
        assert changed["target_state_sha256"] != report["target_state_sha256"]


async def test_ten_thousand_collisions_do_not_accumulate_in_python_memory() -> None:
    import tracemalloc
    target = FakeRepository()
    count = 10_000
    for number in range(count):
        item = PortableItem(uuid=UUID(int=number + 1), name="old")
        target.items[item.uuid] = item
    importer = MealPlannerPortabilityService((EntityBinding(
        "item", PortableItem, target.list_all, target.read, target.create, target.update),))

    def line(number: int) -> bytes:
        item = PortableItem(uuid=UUID(int=number + 1), name="new")
        return (b'{"type":"item","schema_version":"1.0","data":'
                + item.model_dump_json().encode() + b"}\n")

    digest = sha256()
    for number in range(count):
        digest.update(line(number))

    async def stream() -> AsyncIterator[bytes]:
        for number in range(count):
            yield line(number)

    tracemalloc.start()
    try:
        report = await importer.validate(stream(), expected_sha256=digest.hexdigest())
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert report["collision_count"] == count and len(report["collisions"]) == 100
    assert report["collisions_truncated"] is True
    assert peak < 8 * 1024 * 1024
