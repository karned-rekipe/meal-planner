from datetime import time
from uuid import UUID as StdUUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from arclith.adapters.input.schemas.base_schema import BaseSchema
from domain.models.tenant_preferences import (
    MealSlotDefinition,
    TenantPreferenceExclusions,
    TenantPreferenceFavorites,
    TenantPreferences,
    UnitSystem,
)


class TenantPreferenceExclusionsSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ingredients: list[StdUUID] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)


class TenantPreferenceFavoritesSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    recipes: list[StdUUID] = Field(default_factory=list)


class MealSlotDefinitionSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str = Field(..., min_length=1, max_length=80)
    label: str = Field(..., min_length=1, max_length=80)
    position: int = Field(..., ge=0)
    local_time: time | None = None
    preparation_minutes: int | None = Field(default=None, ge=0, le=1440)


def default_meal_slot_schemas() -> list[MealSlotDefinitionSchema]:
    return [
        MealSlotDefinitionSchema(
            code="lunch", label="Déjeuner", position=0, local_time=time(12, 0)
        ),
        MealSlotDefinitionSchema(
            code="dinner", label="Dîner", position=1, local_time=time(20, 0)
        ),
    ]


class TenantPreferencesUpdateSchema(BaseModel):
    exclusions: TenantPreferenceExclusionsSchema = Field(
        default_factory=TenantPreferenceExclusionsSchema
    )
    favorites: TenantPreferenceFavoritesSchema = Field(
        default_factory=TenantPreferenceFavoritesSchema
    )
    meal_slots: list[MealSlotDefinitionSchema] = Field(
        default_factory=default_meal_slot_schemas
    )
    timezone: str = "Europe/Paris"
    locale: str = Field(default="fr-FR", pattern=r"^[a-z]{2}(?:-[A-Z]{2})?$")
    unit_system: UnitSystem = UnitSystem.metric

    @field_validator("timezone")
    @classmethod
    def timezone_must_be_iana(cls, value: str) -> str:
        normalized = value.strip()
        try:
            ZoneInfo(normalized)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("timezone must be a valid IANA timezone") from exc
        return normalized


class TenantPreferencesSchema(BaseSchema):
    exclusions: TenantPreferenceExclusionsSchema = Field(
        default_factory=TenantPreferenceExclusionsSchema
    )
    favorites: TenantPreferenceFavoritesSchema = Field(
        default_factory=TenantPreferenceFavoritesSchema
    )
    meal_slots: list[MealSlotDefinitionSchema] = Field(
        default_factory=default_meal_slot_schemas
    )
    timezone: str = "Europe/Paris"
    locale: str = "fr-FR"
    unit_system: UnitSystem = UnitSystem.metric


def tenant_preferences_update_payload_to_domain(
    payload: TenantPreferencesUpdateSchema,
) -> TenantPreferences:
    return TenantPreferences(
        exclusions=TenantPreferenceExclusions.model_validate(
            payload.exclusions.model_dump()
        ),
        favorites=TenantPreferenceFavorites.model_validate(
            payload.favorites.model_dump()
        ),
        meal_slots=[
            MealSlotDefinition.model_validate(slot.model_dump(exclude_none=True))
            for slot in sorted(payload.meal_slots, key=lambda item: item.position)
        ],
        timezone=payload.timezone,
        locale=payload.locale,
        unit_system=payload.unit_system,
    )
