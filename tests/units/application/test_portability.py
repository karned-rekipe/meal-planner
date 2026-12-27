from __future__ import annotations

from collections.abc import AsyncIterator
from hashlib import sha256
import json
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
from domain.models.enums import DayOfWeek, MemberType, SchoolPeriodType, SchoolZone, WeekParity
from domain.models.household_member import HouseholdMember
from domain.models.household_schedule import HouseholdSchedule, HouseholdScheduleRule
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


async def test_singleton_preferences_preview_replace_and_replay() -> None:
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
    result = await target_service.apply(_lines(content), expected_sha256=digest, strategy="merge")
    saved = await target.get_singleton()
    assert saved is not None and saved.uuid == target_settings.uuid and saved.timezone == "Europe/London"
    assert result["updated"] == 1 and result["verified"] is True
    replay = await target_service.apply(_lines(content), expected_sha256=digest, strategy="merge")
    assert replay["unchanged"] == 1


async def test_singleton_schedule_retains_target_id_and_remaps_rule_parent() -> None:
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
    result = await target_service.apply(_lines(content), expected_sha256=digest, strategy="merge")
    saved = await target.get_singleton()
    rules = await target.list_rules(target_schedule.uuid)
    assert saved is not None and saved.uuid == target_schedule.uuid and saved.school_zone == SchoolZone.B
    assert len(rules) == 1 and rules[0].household_schedule_id == target_schedule.uuid
    assert result["updated"] == 1 and result["verified"] is True
    replay = await target_service.apply(_lines(content), expected_sha256=digest, strategy="merge")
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
