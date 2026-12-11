import json
from typing import Any

from arclith.adapters.output.duckdb.repository import DuckDBRepository
from domain.models.tenant_preferences import TenantPreferences
from domain.ports.output.tenant_preferences_repository import TenantPreferencesRepository


class DuckDBTenantPreferencesRepository(
    DuckDBRepository[TenantPreferences],
    TenantPreferencesRepository,
):
    _JSON_FIELDS = {"exclusions", "favorites", "meal_slots"}

    def __init__(self, path: str) -> None:
        super().__init__(path, TenantPreferences)

    def _row_to_entity(self, row: dict[str, Any]) -> TenantPreferences:
        payload = dict(row)
        for field in self._JSON_FIELDS:
            value = payload.get(field)
            if isinstance(value, str):
                payload[field] = json.loads(value)
        return super()._row_to_entity(payload)

    def _entity_to_row(self, entity: TenantPreferences) -> dict[str, Any]:
        row = super()._entity_to_row(entity)
        serialized = entity.model_dump(mode="json", exclude_computed_fields=True)
        for field in self._JSON_FIELDS:
            row[field] = json.dumps(serialized[field])
        return row

    async def get_singleton(self) -> TenantPreferences | None:
        return next((item for item in await self.find_all() if not item.is_deleted), None)

    async def save_singleton(self, preferences: TenantPreferences) -> TenantPreferences:
        current = await self.get_singleton()
        if current is None:
            return await self.create(preferences)
        return await self.update(preferences.model_copy(update={"uuid": current.uuid}))
