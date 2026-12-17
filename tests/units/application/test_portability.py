from __future__ import annotations

from collections.abc import AsyncIterator
from hashlib import sha256
from uuid import UUID

from pydantic import BaseModel

from application.portability import EntityBinding, MealPlannerPortabilityService


class PortableItem(BaseModel):
    uuid: UUID
    name: str
    version: int = 1


class FakeRepository:
    def __init__(self) -> None:
        self.items: dict[UUID, PortableItem] = {}

    async def list_all(self) -> list[BaseModel]:
        return list(self.items.values())

    async def read(self, uuid: UUID) -> BaseModel | None:
        return self.items.get(uuid)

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
