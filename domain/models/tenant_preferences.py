from datetime import time
from enum import StrEnum
import re
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

from arclith.domain.models.entity import Entity


_LOCALE = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")


class UnitSystem(StrEnum):
    metric = "metric"
    imperial = "imperial"


class MealSlotDefinition(BaseModel):
    code: str = Field(..., min_length=1, max_length=80)
    label: str = Field(..., min_length=1, max_length=80)
    position: int = Field(..., ge=0)
    local_time: time = time(12, 0)
    preparation_minutes: int = Field(default=90, ge=0, le=1440)

    @model_validator(mode="before")
    @classmethod
    def migrate_missing_local_time(cls, value: object) -> object:
        if not isinstance(value, dict) or value.get("local_time") is not None:
            return value
        migrated = dict(value)
        code = str(migrated.get("code") or "").strip().casefold()
        migrated["local_time"] = {
            "breakfast": "08:00",
            "lunch": "12:00",
            "snack": "16:00",
            "dinner": "20:00",
        }.get(code, "12:00")
        return migrated

    @field_validator("code", "label", mode="before")
    @classmethod
    def strip_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped:
            raise ValueError("meal slot code and label cannot be empty")
        return stripped


def default_meal_slots() -> list[MealSlotDefinition]:
    return [
        MealSlotDefinition(
            code="lunch", label="Déjeuner", position=0, local_time=time(12, 0)
        ),
        MealSlotDefinition(
            code="dinner", label="Dîner", position=1, local_time=time(20, 0)
        ),
    ]


class TenantPreferenceExclusions(BaseModel):
    ingredients: list[UUID] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)


class TenantPreferenceFavorites(BaseModel):
    recipes: list[UUID] = Field(default_factory=list)


class TenantPreferences(Entity):
    exclusions: TenantPreferenceExclusions = Field(
        default_factory=TenantPreferenceExclusions
    )
    favorites: TenantPreferenceFavorites = Field(
        default_factory=TenantPreferenceFavorites
    )
    meal_slots: list[MealSlotDefinition] = Field(default_factory=default_meal_slots)
    timezone: str = "Europe/Paris"
    locale: str = "fr-FR"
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

    @field_validator("locale")
    @classmethod
    def locale_must_be_canonical(cls, value: str) -> str:
        normalized = value.strip()
        if not _LOCALE.fullmatch(normalized):
            raise ValueError("locale must use a canonical language-region tag")
        return normalized

    @model_validator(mode="after")
    def meal_slots_must_be_unique(self) -> "TenantPreferences":
        codes = [slot.code for slot in self.meal_slots]
        if not codes:
            raise ValueError("tenant preferences require at least one meal slot")
        normalized_codes = [code.casefold() for code in codes]
        if len(normalized_codes) != len(set(normalized_codes)):
            raise ValueError("meal slot codes must be unique")
        return self
