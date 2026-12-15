from datetime import datetime, timezone
from uuid import UUID as StdUUID

from arclith.adapters.output.memory.repository import InMemoryRepository
from domain.models.enums import MemberType
from domain.models.household_member import HouseholdMember
from domain.exceptions import HouseholdMembershipAlreadyLinked
from domain.ports.output.household_member_repository import HouseholdMemberRepository
from uuid6 import UUID


class InMemoryHouseholdMemberRepository(
    InMemoryRepository[HouseholdMember],
    HouseholdMemberRepository,
):
    async def list_all(self) -> list[HouseholdMember]:
        members = [member for member in self._store.values() if not member.is_deleted]
        members.sort(
            key=lambda member: (
                member.member_type != MemberType.RESIDENT,
                member.name.casefold(),
            )
        )
        return members

    async def find(self, uuid: StdUUID) -> HouseholdMember | None:
        key = UUID(str(uuid))
        member = self._store.get(key)
        if member is None or member.is_deleted:
            return None
        return member

    async def find_by_membership_id(
        self, membership_id: StdUUID
    ) -> HouseholdMember | None:
        return next(
            (
                member
                for member in self._store.values()
                if not member.is_deleted and member.membership_id == membership_id
            ),
            None,
        )

    async def save(self, member: HouseholdMember) -> HouseholdMember:
        if member.membership_id is not None:
            linked = await self.find_by_membership_id(member.membership_id)
            if linked is not None and linked.uuid != member.uuid:
                raise HouseholdMembershipAlreadyLinked(
                    "Ce membership est déjà lié à une personne du foyer"
                )
        self._store[member.uuid] = member
        return member

    async def delete(self, uuid: StdUUID) -> None:
        key = UUID(str(uuid))
        member = self._store.get(key)
        if member is None or member.is_deleted:
            return
        self._store[key] = member.model_copy(
            update={"deleted_at": datetime.now(timezone.utc)}
        )
