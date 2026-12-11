from abc import abstractmethod
from uuid import UUID

from arclith.domain.ports.repository import Repository
from domain.models.member_meal_routine import MemberMealRoutine


class MemberMealRoutineRepository(Repository[MemberMealRoutine]):
    @abstractmethod
    async def list_all(self, member_id: UUID | None = None) -> list[MemberMealRoutine]:
        pass

    @abstractmethod
    async def find(self, uuid: UUID) -> MemberMealRoutine | None:
        pass

    @abstractmethod
    async def save(self, routine: MemberMealRoutine) -> MemberMealRoutine:
        pass

    @abstractmethod
    async def delete(self, uuid: UUID) -> None:
        pass
