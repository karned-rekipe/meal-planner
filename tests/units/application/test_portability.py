from __future__ import annotations

from collections.abc import AsyncIterator
from hashlib import sha256
from uuid import UUID

from pydantic import BaseModel
import pytest

from application.portability import (
    EntityBinding,
    MealPlannerPortabilityService,
    PortabilityValidationError,
)
from domain.models.enums import MemberType
from domain.models.household_member import HouseholdMember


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
