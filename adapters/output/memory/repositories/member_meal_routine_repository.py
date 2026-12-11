from datetime import datetime, timezone
from uuid import UUID as StdUUID

from uuid6 import UUID

from arclith.adapters.output.memory.repository import InMemoryRepository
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

    async def save(self, routine: MemberMealRoutine) -> MemberMealRoutine:
        self._store[routine.uuid] = routine
        return routine

    async def delete(self, uuid: StdUUID) -> None:
        key = UUID(str(uuid))
        routine = self._store.get(key)
        if routine is None or routine.is_deleted:
            return
        self._store[key] = routine.model_copy(update={"deleted_at": datetime.now(timezone.utc)})
