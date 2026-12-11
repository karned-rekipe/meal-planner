import pytest

from adapters.output.memory.repository import InMemoryMemberMealRoutineRepository
from domain.exceptions import VersionConflict
from domain.models.enums import MemberRoutineSourceType
from domain.models.member_meal_routine import MemberMealRoutine, MemberRoutineIngredient
from uuid6 import uuid7


async def test_member_meal_routine_repository_filters_and_soft_deletes():
    repository = InMemoryMemberMealRoutineRepository()
    member_a = uuid7()
    member_b = uuid7()
    first = MemberMealRoutine(
        member_id=member_a,
        label="Fruit",
        slot_code="lunch",
        source_type=MemberRoutineSourceType.INGREDIENTS,
        ingredients=[MemberRoutineIngredient(ingredient_uuid=uuid7(), quantity=1, unit="pièce")],
    )
    second = first.model_copy(update={"uuid": uuid7(), "member_id": member_b, "label": "Yaourt"})

    await repository.create(first)
    await repository.create(second)

    assert [routine.uuid for routine in await repository.list_all(member_a)] == [first.uuid]
    assert await repository.find(first.uuid) == first

    await repository.delete_with_expected(first.uuid, first.version)

    assert await repository.find(first.uuid) is None
    assert [routine.uuid for routine in await repository.list_all()] == [second.uuid]

    with pytest.raises(VersionConflict):
        await repository.save(first.model_copy(update={"version": first.version + 1}), first.version)
