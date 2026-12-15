from datetime import datetime, timezone
from uuid import UUID as StdUUID

from uuid6 import UUID

from arclith.adapters.output.duckdb.repository import DuckDBRepository
from domain.models.enums import MemberType
from domain.models.household_member import HouseholdMember
from domain.exceptions import HouseholdMembershipAlreadyLinked
from domain.ports.output.household_member_repository import HouseholdMemberRepository


class DuckDBHouseholdMemberRepository(
    DuckDBRepository[HouseholdMember],
    HouseholdMemberRepository,
):
    def __init__(self, path: str) -> None:
        super().__init__(path, HouseholdMember)

    async def list_all(self) -> list[HouseholdMember]:
        members = [member for member in await self.find_all() if not member.is_deleted]
        members.sort(
            key=lambda member: (
                member.member_type != MemberType.RESIDENT,
                member.name.casefold(),
            )
        )
        return members

    async def find(self, uuid: StdUUID) -> HouseholdMember | None:
        member = await self.read(UUID(str(uuid)))
        if member is None or member.is_deleted:
            return None
        return member

    async def find_by_membership_id(
        self, membership_id: StdUUID
    ) -> HouseholdMember | None:
        return next(
            (
                member
                for member in await self.list_all()
                if member.membership_id == membership_id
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
        existing = await self.read(member.uuid)
        if existing is None:
            return await self.create(member)
        return await self.update(member)

    async def delete(self, uuid: StdUUID) -> None:
        member = await self.read(UUID(str(uuid)))
        if member is None or member.is_deleted:
            return
        await self.update(
            member.model_copy(
                update={
                    "deleted_at": datetime.now(timezone.utc),
                    "updated_at": datetime.now(timezone.utc),
                    "version": member.version + 1,
                },
            ),
        )
