from contextlib import asynccontextmanager

from arclith.adapters.output.mongodb.config import MongoDBConfig
from uuid6 import uuid7

from adapters.output.mongodb.repositories.member_meal_routine_repository import (
    MongoDBMemberMealRoutineRepository,
)
from domain.models.enums import MemberRoutineSourceType
from domain.models.member_meal_routine import MemberMealRoutine, MemberRoutineIngredient


class FakeCursor:
    def __init__(self, docs):
        self.docs = list(docs)

    async def to_list(self, length=None):
        return list(self.docs)


class FakeCollection:
    def __init__(self, docs=()):
        self.docs = list(docs)
        self.calls = []

    def find(self, query):
        self.calls.append(("find", query))
        return FakeCursor(self.docs)

    async def find_one(self, query):
        self.calls.append(("find_one", query))
        return self.docs[0] if self.docs else None

    async def replace_one(self, query, document, upsert=False):
        self.calls.append(("replace_one", query, document, upsert))
        return type("Result", (), {"matched_count": 1})()

    async def update_one(self, query, update):
        self.calls.append(("update_one", query, update))
        return type("Result", (), {"matched_count": 1})()


def _routine():
    return MemberMealRoutine(
        member_id=uuid7(),
        label="Fruit",
        slot_code="lunch",
        source_type=MemberRoutineSourceType.INGREDIENTS,
        ingredients=[MemberRoutineIngredient(ingredient_uuid=uuid7(), quantity=1, unit="pièce")],
    )


async def test_mongodb_member_meal_routine_repository_round_trip_and_queries(monkeypatch, logger):
    repository = MongoDBMemberMealRoutineRepository(
        MongoDBConfig(db_name="meal-planner-test", uri="mongodb://localhost:27017"),
        logger,
    )
    routine = _routine()
    document = repository._to_doc(routine)
    collection = FakeCollection([document])

    @asynccontextmanager
    async def collection_context():
        yield collection

    monkeypatch.setattr(repository, "_collection", collection_context)

    assert repository._from_doc(document) == routine
    assert [item.uuid for item in await repository.list_all(routine.member_id)] == [routine.uuid]
    assert await repository.find(routine.uuid) == routine
    updated = routine.model_copy(update={"version": routine.version + 1})
    await repository.save(updated, routine.version)
    await repository.delete_with_expected(routine.uuid, routine.version)

    assert ("find", {"deleted_at": None, "member_id": str(routine.member_id)}) in collection.calls
    assert any(
        call[0] == "replace_one"
        and call[1]["version"] == routine.version
        and call[-1] is False
        for call in collection.calls
    )
    assert any(call[0] == "update_one" for call in collection.calls)


async def test_mongodb_member_meal_routine_repository_returns_none_for_unknown(monkeypatch, logger):
    repository = MongoDBMemberMealRoutineRepository(
        MongoDBConfig(db_name="meal-planner-test", uri="mongodb://localhost:27017"),
        logger,
    )
    collection = FakeCollection()

    @asynccontextmanager
    async def collection_context():
        yield collection

    monkeypatch.setattr(repository, "_collection", collection_context)

    assert await repository.find(uuid7()) is None
