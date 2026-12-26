from collections.abc import AsyncIterator
from typing import Any, Generic, TypeVar

from arclith.adapters.output.mongodb.repository import MongoDBRepository
from arclith.domain.models.entity import Entity

T = TypeVar("T", bound=Entity)


class PortabilityMongoRepository(MongoDBRepository[T], Generic[T]):
    """Stream active entities without aggregating a collection into one BSON result."""

    def _portability_filter(self) -> dict[str, Any]:
        return {"deleted_at": None}

    async def stream_portability(self) -> AsyncIterator[T]:
        async with self._collection() as collection:
            cursor = collection.find(self._portability_filter()).sort("_id", 1).batch_size(100)
            async for document in cursor:
                yield self._from_doc(document)

    async def count_portability(self) -> int:
        async with self._collection() as collection:
            return await collection.count_documents(self._portability_filter())
