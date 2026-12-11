from datetime import date

import pytest
from pydantic import ValidationError
from uuid6 import uuid7

from domain.models.enums import MemberRoutineSourceType
from domain.models.meal_slot import MealSlot
from domain.models.member_meal_routine import (
    MemberMealRoutine,
    MemberRoutineIngredient,
    MemberRoutineOccurrenceException,
)


def test_recipe_routine_requires_recipe_uuid():
    with pytest.raises(ValidationError, match="recipe routine requires recipe_uuid"):
        MemberMealRoutine(
            member_id=uuid7(),
            label="Cappuccino",
            slot_code="breakfast",
            source_type=MemberRoutineSourceType.RECIPE,
        )


def test_ingredient_routine_accepts_missing_quantity_for_to_check_projection():
    routine = MemberMealRoutine(
        member_id=uuid7(),
        label="Brioche et pâte à tartiner",
        slot_code="gouter",
        repetitions=3,
        source_type=MemberRoutineSourceType.INGREDIENTS,
        ingredients=[MemberRoutineIngredient(ingredient_uuid=uuid7(), unit="g")],
    )

    assert routine.ingredients[0].quantity is None


def test_generated_occurrences_are_not_part_of_persisted_slot_payloads():
    slot = MealSlot(date=date(2026, 1, 5), slot_code="breakfast")

    assert "routine_occurrences" not in slot.model_dump(mode="json")


def test_routine_rejects_invalid_period_and_cross_slot_exception():
    with pytest.raises(ValidationError, match="valid_to"):
        MemberMealRoutine(
            member_id=uuid7(),
            label="Mousse de lait",
            slot_code="breakfast",
            valid_from=date(2026, 2, 1),
            valid_to=date(2026, 1, 1),
            source_type=MemberRoutineSourceType.INGREDIENTS,
            ingredients=[MemberRoutineIngredient(ingredient_uuid=uuid7(), quantity=100, unit="ml")],
        )

    with pytest.raises(ValidationError, match="exception slot"):
        MemberMealRoutine(
            member_id=uuid7(),
            label="Mousse de lait",
            slot_code="breakfast",
            source_type=MemberRoutineSourceType.INGREDIENTS,
            ingredients=[MemberRoutineIngredient(ingredient_uuid=uuid7(), quantity=100, unit="ml")],
            exceptions=[
                MemberRoutineOccurrenceException(
                    occurrence_date=date(2026, 1, 5),
                    slot_code="gouter",
                ),
            ],
        )
