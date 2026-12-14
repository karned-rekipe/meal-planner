from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class RecipeSnapshotIngredient(BaseModel):
    ingredient_uuid: UUID
    name: str
    quantity: float | None = Field(default=None, ge=0)
    unit: str | None = None
    season_months: list[int] = Field(default_factory=list)
    green_score: int | None = Field(None, ge=0, le=100)
    rayon: str | None = None
    group: str | None = None
    supplier_uuid: UUID | None = None

    @field_validator("season_months", mode="before")
    @classmethod
    def check_months(cls, value: object) -> list[int]:
        if value is None:
            return []
        if isinstance(value, dict):
            months = [int(month) for month, score in value.items() if int(score) > 0]
        elif isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
            months = [int(month) for month in value]
        else:
            raise ValueError("season_months must be a collection of months or a month-score mapping")
        if any(month < 1 or month > 12 for month in months):
            raise ValueError("season_months must contain values in [1..12]")
        return sorted(set(months))


class RecipePreparationConstraintSnapshot(BaseModel):
    key: str = Field(..., min_length=1, max_length=120)
    label: str = Field(..., min_length=1, max_length=200)
    kind: str = Field(..., min_length=1, max_length=40)
    duration_type: str = Field(..., pattern="^(active|passive)$")
    duration_minutes: int = Field(..., ge=1, le=60 * 24 * 30)
    depends_on: list[str] = Field(default_factory=list)
    reminder_lead_minutes: int | None = Field(default=None, ge=1, le=60 * 24 * 30)
    scales_with_servings: bool = False
    source_step_uuid: UUID | None = None
    source_step_rank: int = Field(..., ge=1)
    source: str = Field(default="explicit", pattern="^(explicit|legacy_duration)$")


class RecipeSnapshot(BaseModel):
    recipe_uuid: UUID
    title: str
    short_description: str | None = Field(None, max_length=200)
    servings_default: int = Field(..., ge=1)
    total_duration_min: int | None = Field(None, ge=0)
    ingredients: list[RecipeSnapshotIngredient] = Field(default_factory=list)
    snapshot_taken_at: datetime
    recipe_version: int | None = Field(None, ge=1)
    preparation_constraints: list[RecipePreparationConstraintSnapshot] = Field(default_factory=list)
