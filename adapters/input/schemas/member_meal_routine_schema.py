from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from adapters.input.schemas.meal_plan_schema import (
    MemberRoutineIngredientSchema,
    MemberRoutineOccurrenceSchema,
    RecipeSnapshotSchema,
)
from arclith.adapters.input.schemas.base_schema import BaseSchema
from domain.models.enums import DayOfWeek, MemberRoutineExceptionKind, MemberRoutineSourceType, SlotCode
from domain.models.member_meal_routine import (
    MemberMealRoutine,
    MemberRoutineIngredient,
)


class MemberRoutineIngredientPayload(BaseModel):
    ingredient_uuid: UUID
    quantity: float | None = Field(default=None, gt=0)
    unit: str | None = Field(default=None, max_length=80)

    @field_validator("unit", mode="before")
    @classmethod
    def strip_unit(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        return stripped or None

    def to_domain(self) -> MemberRoutineIngredient:
        return MemberRoutineIngredient(
            ingredient_uuid=self.ingredient_uuid,
            quantity=self.quantity,
            unit=self.unit,
        )


class MemberMealRoutinePayload(BaseModel):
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
    ingredients: list[MemberRoutineIngredientPayload] = Field(default_factory=list)

    @field_validator("label", "slot_code", mode="before")
    @classmethod
    def strip_required_text(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped:
            raise ValueError("value cannot be empty")
        return stripped

    @model_validator(mode="after")
    def validate_period_and_source(self) -> "MemberMealRoutinePayload":
        if self.valid_from is not None and self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("valid_to must be greater than or equal to valid_from")
        if self.source_type == MemberRoutineSourceType.RECIPE:
            if self.recipe_uuid is None:
                raise ValueError("recipe routine requires recipe_uuid")
            if self.ingredients:
                raise ValueError("recipe routine cannot define direct ingredients")
        else:
            if self.recipe_uuid is not None:
                raise ValueError("ingredient routine cannot define a recipe")
            if not self.ingredients:
                raise ValueError("ingredient routine requires at least one ingredient")
        return self

    def to_domain(self) -> MemberMealRoutine:
        return MemberMealRoutine(
            member_id=self.member_id,
            label=self.label,
            active=self.active,
            slot_code=self.slot_code,
            days_of_week=self.days_of_week,
            valid_from=self.valid_from,
            valid_to=self.valid_to,
            repetitions=self.repetitions,
            source_type=self.source_type,
            recipe_uuid=self.recipe_uuid,
            recipe_servings_per_repetition=self.recipe_servings_per_repetition,
            ingredients=[ingredient.to_domain() for ingredient in self.ingredients],
        )


class MemberRoutineOccurrenceExceptionPayload(BaseModel):
    occurrence_date: date
    reason: str | None = Field(default=None, max_length=300)


class MemberRoutineOccurrenceExceptionSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    uuid: UUID
    occurrence_date: date
    slot_code: SlotCode
    kind: MemberRoutineExceptionKind
    reason: str | None = None
    created_at: datetime


class MemberMealRoutineSchema(BaseSchema):
    member_id: UUID
    label: str
    active: bool
    slot_code: SlotCode
    days_of_week: list[DayOfWeek] = Field(default_factory=list)
    valid_from: date | None = None
    valid_to: date | None = None
    repetitions: int
    source_type: MemberRoutineSourceType
    recipe_uuid: UUID | None = None
    recipe_servings_per_repetition: int
    recipe_snapshot: RecipeSnapshotSchema | None = None
    ingredients: list[MemberRoutineIngredientSchema] = Field(default_factory=list)
    exceptions: list[MemberRoutineOccurrenceExceptionSchema] = Field(default_factory=list)


class MemberRoutineExceptionResultSchema(BaseModel):
    routine: MemberMealRoutineSchema
    exception: MemberRoutineOccurrenceExceptionSchema


class MemberRoutinePreviewSchema(BaseModel):
    routine_uuid: UUID
    member_id: UUID
    period: dict[str, str]
    occurrences_count: int
    occurrences: list[MemberRoutineOccurrenceSchema]
    shopping_projection: dict[str, Any]
