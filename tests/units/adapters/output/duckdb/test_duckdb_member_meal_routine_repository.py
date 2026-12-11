from datetime import date

import pytest
from uuid6 import uuid7

from adapters.output.duckdb.repositories.member_meal_routine_repository import (
    DuckDBMemberMealRoutineRepository,
)
from domain.models.enums import DayOfWeek, MemberRoutineSourceType
from domain.exceptions import VersionConflict
from domain.models.member_meal_routine import (
    MemberMealRoutine,
    MemberRoutineIngredient,
    MemberRoutineOccurrenceException,
)


async def test_duckdb_member_meal_routine_repository_round_trip(tmp_path):
    repository = DuckDBMemberMealRoutineRepository(str(tmp_path))
    member_id = uuid7()
    routine = MemberMealRoutine(
        member_id=member_id,
        label="Fruit",
        slot_code="lunch",
        days_of_week=[DayOfWeek.MONDAY],
        source_type=MemberRoutineSourceType.INGREDIENTS,
        ingredients=[MemberRoutineIngredient(ingredient_uuid=uuid7(), quantity=1, unit="pièce")],
        exceptions=[
            MemberRoutineOccurrenceException(
                occurrence_date=date(2026, 1, 5),
                slot_code="lunch",
            ),
        ],
    )

    await repository.create(routine)

    assert await repository.find(routine.uuid) == routine
    assert [item.uuid for item in await repository.list_all(member_id)] == [routine.uuid]

    updated = routine.model_copy(update={"label": "Fruit frais", "version": 2})
    await repository.save(updated, routine.version)
    assert (await repository.find(routine.uuid)).label == "Fruit frais"

    with pytest.raises(VersionConflict):
        await repository.save(
            routine.model_copy(update={"label": "Écriture périmée", "version": updated.version}),
            routine.version,
        )

    await repository.delete_with_expected(routine.uuid, updated.version)
    assert await repository.find(routine.uuid) is None

    with pytest.raises(VersionConflict):
        await repository.save(
            updated.model_copy(update={"label": "Résurrection", "version": updated.version + 1}),
            updated.version,
        )
