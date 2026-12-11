from datetime import datetime, timezone
from uuid import UUID as StdUUID

from uuid6 import UUID

from arclith.adapters.output.memory.repository import InMemoryRepository
from domain.exceptions import VersionConflict
from domain.models.member_meal_routine import MemberMealRoutine
from domain.ports.output.member_meal_routine_repository import MemberMealRoutineRepository


class InMemoryMemberMealRoutineRepository(
    InMemoryRepository[MemberMealRoutine],
    MemberMealRoutineRepository,
):
    async def list_all(self, member_id: StdUUID | None = None) -> list[MemberMealRoutine]:
        routines = [
            routine
            for routine in self._store.values()
            if not routine.is_deleted and (member_id is None or routine.member_id == member_id)
        ]
        routines.sort(key=lambda routine: (routine.member_id, routine.slot_code, routine.label.casefold()))
        return routines

    async def find(self, uuid: StdUUID) -> MemberMealRoutine | None:
        routine = self._store.get(UUID(str(uuid)))
        if routine is None or routine.is_deleted:
            return None
        return routine

    async def save(self, routine: MemberMealRoutine, expected_version: int) -> MemberMealRoutine:
        existing = self._store.get(routine.uuid)
        if existing is None or existing.is_deleted or existing.version != expected_version:
            raise VersionConflict(
                f"MemberMealRoutine {routine.uuid} version mismatch: expected {expected_version}",
            )
        self._store[routine.uuid] = routine
        return routine

    async def delete_with_expected(self, uuid: StdUUID, expected_version: int) -> None:
        key = UUID(str(uuid))
        routine = self._store.get(key)
        if routine is None or routine.is_deleted or routine.version != expected_version:
            raise VersionConflict(
                f"MemberMealRoutine {uuid} version mismatch: expected {expected_version}",
            )
        self._store[key] = routine.model_copy(
            update={
                "deleted_at": datetime.now(timezone.utc),
                "updated_at": datetime.now(timezone.utc),
                "version": routine.version + 1,
            },
        )
