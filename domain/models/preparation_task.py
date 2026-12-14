from datetime import datetime
from enum import Enum
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, model_validator


class PreparationTaskStatus(str, Enum):
    TODO = "todo"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class PreparationTaskProvenance(str, Enum):
    AUTOMATIC = "automatic"
    MANUAL = "manual"


class PreparationTaskKind(str, Enum):
    START = "start"
    REMINDER = "reminder"


class PreparationTask(BaseModel):
    uuid: UUID = Field(default_factory=uuid4)
    meal_plan_uuid: UUID
    label: str = Field(..., min_length=1, max_length=240)
    scheduled_at: datetime
    calculated_scheduled_at: datetime
    target_meal_at: datetime
    source_meal_item_uuid: UUID | None = None
    recipe_uuid: UUID | None = None
    recipe_title: str | None = Field(default=None, max_length=240)
    recipe_version: int | None = Field(default=None, ge=1)
    recipe_snapshot_taken_at: datetime | None = None
    target_slot_code: str | None = Field(default=None, min_length=1, max_length=80)
    source_step_uuid: UUID | None = None
    source_step_rank: int | None = Field(default=None, ge=1)
    source_constraint_key: str | None = None
    source_constraint_kind: str | None = None
    kind: PreparationTaskKind = PreparationTaskKind.START
    provenance: PreparationTaskProvenance = PreparationTaskProvenance.AUTOMATIC
    status: PreparationTaskStatus = PreparationTaskStatus.TODO
    manual_override: bool = False
    completed_at: datetime | None = None
    cancelled_at: datetime | None = None

    @model_validator(mode="after")
    def validate_task(self) -> "PreparationTask":
        for field_name in (
            "scheduled_at",
            "calculated_scheduled_at",
            "target_meal_at",
            "recipe_snapshot_taken_at",
            "completed_at",
            "cancelled_at",
        ):
            value = getattr(self, field_name)
            if value is not None and value.utcoffset() is None:
                raise ValueError(f"{field_name} must be timezone-aware")

        if self.provenance == PreparationTaskProvenance.AUTOMATIC:
            required = {
                "source_meal_item_uuid": self.source_meal_item_uuid,
                "recipe_uuid": self.recipe_uuid,
                "recipe_title": self.recipe_title,
                "target_slot_code": self.target_slot_code,
                "source_constraint_key": self.source_constraint_key,
            }
            missing = [name for name, value in required.items() if value is None]
            if missing:
                raise ValueError(f"automatic preparation task requires {', '.join(missing)}")
        if self.status == PreparationTaskStatus.COMPLETED and self.completed_at is None:
            raise ValueError("completed preparation task requires completed_at")
        if self.status != PreparationTaskStatus.COMPLETED and self.completed_at is not None:
            raise ValueError("completed_at is only available for completed preparation tasks")
        if self.status == PreparationTaskStatus.CANCELLED and self.cancelled_at is None:
            raise ValueError("cancelled preparation task requires cancelled_at")
        if self.status != PreparationTaskStatus.CANCELLED and self.cancelled_at is not None:
            raise ValueError("cancelled_at is only available for cancelled preparation tasks")
        return self


class PreparationPlanningWarning(BaseModel):
    code: str = Field(..., min_length=1, max_length=80)
    message: str = Field(..., min_length=1, max_length=500)
    meal_plan_uuid: UUID
    source_meal_item_uuid: UUID | None = None
    source_constraint_key: str | None = None
    target_meal_at: datetime | None = None
    requires_confirmation: bool = True

    @model_validator(mode="after")
    def timestamp_is_aware(self) -> "PreparationPlanningWarning":
        if self.target_meal_at is not None and self.target_meal_at.utcoffset() is None:
            raise ValueError("target_meal_at must be timezone-aware")
        return self
