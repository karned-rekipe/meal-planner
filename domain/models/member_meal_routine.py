from datetime import date, datetime, timezone
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

from arclith.domain.models.entity import Entity
from domain.models.enums import (
    DayOfWeek,
    MemberRoutineExceptionKind,
    MemberRoutineSourceType,
    OccurrenceProvenance,
    SlotCode,
)
from domain.models.recipe_snapshot import RecipeSnapshot


class MemberRoutineIngredient(BaseModel):
    ingredient_uuid: UUID
    name: str | None = Field(default=None, max_length=200)
    quantity: float | None = Field(default=None, gt=0)
    unit: str | None = Field(default=None, max_length=80)

    @field_validator("name", "unit", mode="before")
    @classmethod
    def strip_optional_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        return stripped or None


class MemberRoutineOccurrenceException(BaseModel):
    uuid: UUID = Field(default_factory=uuid4)
    occurrence_date: date
    slot_code: SlotCode = Field(..., min_length=1, max_length=80)
    kind: MemberRoutineExceptionKind = MemberRoutineExceptionKind.SKIP
    reason: str | None = Field(default=None, max_length=300)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("slot_code", mode="before")
    @classmethod
    def strip_slot_code(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped:
            raise ValueError("slot_code cannot be empty")
        return stripped

    @field_validator("reason", mode="before")
    @classmethod
    def strip_reason(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        return stripped or None


class MemberMealRoutine(Entity):
    member_id: UUID
    label: str = Field(..., min_length=1, max_length=160)
    active: bool = True
    slot_code: SlotCode = Field(..., min_length=1, max_length=80)
    days_of_week: list[DayOfWeek] = Field(default_factory=list)
    valid_from: date | None = None
    valid_to: date | None = None
    repetitions: int = Field(default=1, ge=1, le=99)
    source_type: MemberRoutineSourceType
    recipe_uuid: UUID | None = None
    recipe_servings_per_repetition: int = Field(default=1, ge=1, le=99)
    recipe_snapshot: RecipeSnapshot | None = None
    ingredients: list[MemberRoutineIngredient] = Field(default_factory=list)
    exceptions: list[MemberRoutineOccurrenceException] = Field(default_factory=list)

    @field_validator("label", "slot_code", mode="before")
    @classmethod
    def strip_required_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped:
            raise ValueError("value cannot be empty")
        return stripped

    @field_validator("days_of_week", mode="after")
    @classmethod
    def deduplicate_days(cls, value: list[DayOfWeek]) -> list[DayOfWeek]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def validate_period(self) -> "MemberMealRoutine":
        if self.valid_from is not None and self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("valid_to must be greater than or equal to valid_from")
        return self

    @model_validator(mode="after")
    def validate_source(self) -> "MemberMealRoutine":
        if self.source_type == MemberRoutineSourceType.RECIPE:
            if self.recipe_uuid is None:
                raise ValueError("recipe routine requires recipe_uuid")
            if self.ingredients:
                raise ValueError("recipe routine cannot define direct ingredients")
        else:
            if self.recipe_uuid is not None or self.recipe_snapshot is not None:
                raise ValueError("ingredient routine cannot define a recipe")
            if not self.ingredients:
                raise ValueError("ingredient routine requires at least one ingredient")
        return self

    @model_validator(mode="after")
    def validate_exceptions(self) -> "MemberMealRoutine":
        exception_keys = [(item.occurrence_date, item.slot_code) for item in self.exceptions]
        if len(exception_keys) != len(set(exception_keys)):
            raise ValueError("routine exceptions must be unique by date and slot")
        if any(item.slot_code != self.slot_code for item in self.exceptions):
            raise ValueError("routine exception slot must match the routine slot")
        return self


class MemberRoutineOccurrence(BaseModel):
    uuid: UUID
    routine_uuid: UUID
    member_id: UUID
    label: str
    occurrence_date: date
    slot_code: SlotCode
    repetitions: int
    source_type: MemberRoutineSourceType
    recipe_uuid: UUID | None = None
    recipe_servings_per_repetition: int = 1
    recipe_snapshot: RecipeSnapshot | None = None
    ingredients: list[MemberRoutineIngredient] = Field(default_factory=list)
    provenance: OccurrenceProvenance = OccurrenceProvenance.GENERATED
    occurrence_key: str
