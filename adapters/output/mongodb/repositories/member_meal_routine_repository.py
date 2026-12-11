from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from arclith.adapters.output.mongodb.config import MongoDBConfig
from arclith.adapters.output.mongodb.repository import MongoDBRepository
from arclith.domain.ports.logger import Logger
from domain.models.member_meal_routine import MemberMealRoutine
from domain.ports.output.member_meal_routine_repository import MemberMealRoutineRepository


class MongoDBMemberMealRoutineRepository(
    MongoDBRepository[MemberMealRoutine],
    MemberMealRoutineRepository,
):
    def __init__(self, config: MongoDBConfig, logger: Logger) -> None:
        collection_config = MongoDBConfig(
            uri=config.uri,
            db_name=config.db_name,
            collection_name="member_meal_routines",
        )
        super().__init__(collection_config, MemberMealRoutine, logger)

    def _to_doc(self, entity: MemberMealRoutine) -> dict[str, Any]:
        doc = entity.model_dump(mode="json", exclude_computed_fields=True)
        doc["_id"] = doc.pop("uuid")
        return doc

    async def list_all(self, member_id: UUID | None = None) -> list[MemberMealRoutine]:
        query: dict[str, Any] = {"deleted_at": None}
        if member_id is not None:
            query["member_id"] = str(member_id)
        async with self._collection() as col:
            docs = await col.find(query).to_list(length=None)
        routines = [self._from_doc(doc) for doc in docs]
        routines.sort(key=lambda routine: (routine.member_id, routine.slot_code, routine.label.casefold()))
        return routines

    async def find(self, uuid: UUID) -> MemberMealRoutine | None:
        async with self._collection() as col:
            doc = await col.find_one({"_id": str(uuid), "deleted_at": None})
        return self._from_doc(doc) if doc else None

    async def save(self, routine: MemberMealRoutine) -> MemberMealRoutine:
        async with self._collection() as col:
            await col.replace_one({"_id": str(routine.uuid)}, self._to_doc(routine), upsert=True)
        return routine

    async def delete(self, uuid: UUID) -> None:
        async with self._collection() as col:
            await col.update_one(
                {"_id": str(uuid), "deleted_at": None},
                {"$set": {"deleted_at": datetime.now(timezone.utc).isoformat()}},
            )
