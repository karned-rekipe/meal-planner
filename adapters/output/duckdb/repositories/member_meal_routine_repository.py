import json
from datetime import datetime, timezone
from typing import Any
from uuid import UUID as StdUUID

from uuid6 import UUID

from arclith.adapters.output.duckdb.repository import DuckDBRepository
from domain.exceptions import VersionConflict
from domain.models.member_meal_routine import MemberMealRoutine
from domain.ports.output.member_meal_routine_repository import MemberMealRoutineRepository


class DuckDBMemberMealRoutineRepository(
    DuckDBRepository[MemberMealRoutine],
    MemberMealRoutineRepository,
):
    _JSON_FIELDS = {"days_of_week", "recipe_snapshot", "ingredients", "exceptions"}

    def __init__(self, path: str) -> None:
        super().__init__(path, MemberMealRoutine)

    def _row_to_entity(self, row: dict[str, Any]) -> MemberMealRoutine:
        payload = dict(row)
        for field in self._JSON_FIELDS:
            value = payload.get(field)
            if isinstance(value, str):
                payload[field] = json.loads(value)
        return super()._row_to_entity(payload)

    def _entity_to_row(self, entity: MemberMealRoutine) -> dict[str, Any]:
        row = super()._entity_to_row(entity)
        serialized = entity.model_dump(mode="json", exclude_computed_fields=True)
        for field in self._JSON_FIELDS:
            row[field] = json.dumps(serialized[field])
        row["member_id"] = str(entity.member_id)
        row["recipe_uuid"] = str(entity.recipe_uuid) if entity.recipe_uuid is not None else None
        return row

    async def list_all(self, member_id: StdUUID | None = None) -> list[MemberMealRoutine]:
        routines = [
            routine
            for routine in await self.find_all()
            if member_id is None or routine.member_id == member_id
        ]
        routines.sort(key=lambda routine: (routine.member_id, routine.slot_code, routine.label.casefold()))
        return routines

    async def find(self, uuid: StdUUID) -> MemberMealRoutine | None:
        routine = await self.read(UUID(str(uuid)))
        if routine is None or routine.is_deleted:
            return None
        return routine

    async def save(self, routine: MemberMealRoutine, expected_version: int) -> MemberMealRoutine:
        row = self._entity_to_row(routine)
        sets = ", ".join(f"{key} = ?" for key in row if key != "uuid")
        values = [value for key, value in row.items() if key != "uuid"]
        values.extend([str(routine.uuid), expected_version])
        updated = self._fetch(
            f"UPDATE {self._table} SET {sets} "  # nosec B608
            "WHERE uuid = ? AND version = ? AND deleted_at IS NULL RETURNING uuid",
            values,
        )
        if not updated:
            raise VersionConflict(
                f"MemberMealRoutine {routine.uuid} version mismatch: expected {expected_version}",
            )
        self._persist()
        return routine

    async def delete_with_expected(self, uuid: StdUUID, expected_version: int) -> None:
        now = datetime.now(timezone.utc).isoformat()
        deleted = self._fetch(
            f"UPDATE {self._table} "  # nosec B608
            "SET deleted_at = ?, updated_at = ?, version = ? "
            "WHERE uuid = ? AND version = ? AND deleted_at IS NULL RETURNING uuid",
            [now, now, expected_version + 1, str(uuid), expected_version],
        )
        if not deleted:
            raise VersionConflict(
                f"MemberMealRoutine {uuid} version mismatch: expected {expected_version}",
            )
        self._persist()
