from datetime import datetime, timezone
from uuid import UUID as StdUUID

from uuid6 import UUID

from arclith.adapters.output.duckdb.repository import DuckDBRepository
from domain.models.enums import MemberType
from domain.models.household_member import HouseholdMember
from domain.ports.output.household_member_repository import HouseholdMemberRepository


class DuckDBHouseholdMemberRepository(
    DuckDBRepository[HouseholdMember],
    HouseholdMemberRepository,
):
    def __init__(self, path: str) -> None:
        super().__init__(path, HouseholdMember)

    async def list_all(self) -> list[HouseholdMember]:
        members = [member for member in await self.find_all() if not member.is_deleted]
        members.sort(key=lambda member: (member.member_type != MemberType.RESIDENT, member.name.casefold()))
        return members

    async def find(self, uuid: StdUUID) -> HouseholdMember | None:
        member = await self.read(UUID(str(uuid)))
        if member is None or member.is_deleted:
            return None
        return member

    async def save(self, member: HouseholdMember) -> HouseholdMember:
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
