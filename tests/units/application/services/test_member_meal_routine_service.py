from datetime import date, datetime, timezone

import pytest
from uuid6 import uuid7

from adapters.output.memory.repository import (
    InMemoryHouseholdMemberRepository,
    InMemoryHouseholdScheduleRepository,
    InMemoryMealPlanRepository,
    InMemoryMemberMealRoutineRepository,
    InMemorySchoolVacationPeriodRepository,
    InMemoryTenantPreferencesRepository,
)
from application.services.meal_plan_service import MealPlanService, SlotPatchOperation
from domain.exceptions import InvalidMealPlanOperation
from domain.models.enums import (
    DayOfWeek,
    MealItemType,
    MemberRoutineSourceType,
    MemberType,
    SchoolPeriodType,
    SchoolZone,
    VacationPeriodSource,
    WeekParity,
)
from domain.models.household_member import HouseholdMember
from domain.models.household_schedule import HouseholdSchedule, HouseholdScheduleRule
from domain.models.ingredient_snapshot import IngredientSnapshot
from domain.models.meal_item import MealItem
from domain.models.meal_slot import MealSlot
from domain.models.member_meal_routine import MemberMealRoutine, MemberRoutineIngredient
from domain.models.recipe_snapshot import RecipeSnapshot, RecipeSnapshotIngredient
from domain.models.school_vacation_period import SchoolVacationPeriod
from domain.models.tenant_preferences import MealSlotDefinition
from domain.ports.output.recipe_client import RecipeClient
from tests.units.factories import meal_plan as build_meal_plan


PERIOD_START = date(2026, 1, 5)
PERIOD_END = date(2026, 1, 11)


class RoutineRecipeClient(RecipeClient):
    def __init__(self) -> None:
        self.milk_uuid = uuid7()
        self.nutella_uuid = uuid7()
        self.cappuccino_uuid = uuid7()
        self.fail_recipe_reads = False
        self.missing_recipe_values = False

    async def get_recipe_snapshot(self, recipe_uuid):
        if self.fail_recipe_reads:
            raise AssertionError("recipe snapshot must not be refreshed for a metadata-only update")
        return RecipeSnapshot(
            recipe_uuid=recipe_uuid,
            title="Cappuccino",
            servings_default=1,
            ingredients=[
                RecipeSnapshotIngredient(
                    ingredient_uuid=self.milk_uuid,
                    name="Lait",
                    quantity=None if self.missing_recipe_values else 166.67,
                    unit=None if self.missing_recipe_values else "ml",
                ),
            ],
            snapshot_taken_at=datetime.now(timezone.utc),
            recipe_version=1,
        )

    async def get_recipe_status(self, recipe_uuid):
        return {"status": "active", "version": 1}

    async def get_ingredient_snapshot(self, ingredient_uuid):
        return IngredientSnapshot(
            ingredient_uuid=ingredient_uuid,
            name="Nutella" if ingredient_uuid == self.nutella_uuid else "Lait",
            unit="g" if ingredient_uuid == self.nutella_uuid else "ml",
        )

    async def list_eligible_recipes(self, *, page=1, page_size=50, search=None):
        return [], 0


@pytest.fixture
def recipe_client():
    return RoutineRecipeClient()


@pytest.fixture
def routine_service(logger, recipe_client):
    return MealPlanService(
        InMemoryMealPlanRepository(),
        logger,
        recipe_client=recipe_client,
        tenant_preferences_repository=InMemoryTenantPreferencesRepository(),
        household_member_repository=InMemoryHouseholdMemberRepository(),
        household_schedule_repository=InMemoryHouseholdScheduleRepository(),
        member_meal_routine_repository=InMemoryMemberMealRoutineRepository(),
        school_vacation_period_repository=InMemorySchoolVacationPeriodRepository(),
    )


async def _configure_breakfast(
    service: MealPlanService,
    members: list[HouseholdMember],
    *,
    school_period_type: SchoolPeriodType = SchoolPeriodType.REGULAR,
    week_parity: WeekParity = WeekParity.EVEN,
) -> None:
    preferences = await service.get_tenant_preferences()
    await service.update_tenant_preferences(
        preferences.model_copy(
            update={
                "meal_slots": [
                    MealSlotDefinition(code="breakfast", label="Petit déjeuner", position=0),
                    MealSlotDefinition(code="lunch", label="Déjeuner", position=1),
                    MealSlotDefinition(code="dinner", label="Dîner", position=2),
                    MealSlotDefinition(code="gouter", label="Goûter", position=3),
                ],
            },
        ),
        preferences.version,
    )
    schedule, _ = await service.get_household_schedule()
    rules = [
        HouseholdScheduleRule(
            household_schedule_id=schedule.uuid,
            week_parity=week_parity,
            school_period_type=school_period_type,
            day_of_week=day,
            meal_slot_code="breakfast",
            headcount=0,
            member_ids=[member.uuid for member in members],
        )
        for day in DayOfWeek
    ]
    await service.update_household_schedule(
        HouseholdSchedule(school_zone=SchoolZone.A),
        rules,
        schedule.version,
    )


async def _member(service: MealPlanService, name: str, member_type=MemberType.RESIDENT):
    return await service.create_household_member(
        HouseholdMember(name=name, member_type=member_type, color="#2E8B57"),
    )


async def _cappuccino_routine(service, recipe_client, member, *, label="Cappuccino"):
    return await service.create_member_meal_routine(
        MemberMealRoutine(
            member_id=member.uuid,
            label=label,
            slot_code="breakfast",
            repetitions=3,
            source_type=MemberRoutineSourceType.RECIPE,
            recipe_uuid=recipe_client.cappuccino_uuid,
        ),
    )


async def test_two_present_members_generate_42_cappuccinos_and_about_seven_litres(
    routine_service,
    recipe_client,
):
    adult_a = await _member(routine_service, "Adulte A")
    adult_b = await _member(routine_service, "Adulte B")
    absent_child = await _member(routine_service, "Enfant absent")
    await _configure_breakfast(routine_service, [adult_a, adult_b])
    await _cappuccino_routine(routine_service, recipe_client, adult_a)
    await _cappuccino_routine(routine_service, recipe_client, adult_b)
    await _cappuccino_routine(routine_service, recipe_client, absent_child, label="Mousse absente")

    first = await routine_service.get_calendar(PERIOD_START, PERIOD_END)
    second = await routine_service.get_calendar(PERIOD_START, PERIOD_END)
    occurrences = [
        occurrence
        for slot in first.slots
        for occurrence in slot.routine_occurrences
    ]
    second_occurrence_ids = [
        occurrence.uuid
        for slot in second.slots
        for occurrence in slot.routine_occurrences
    ]
    projection = await routine_service.build_calendar_shopping_projection(PERIOD_START, PERIOD_END)
    milk = next(item for item in projection["ingredients"] if item["ingredient_uuid"] == str(recipe_client.milk_uuid))

    assert len(occurrences) == 14
    assert [occurrence.uuid for occurrence in occurrences] == second_occurrence_ids
    assert sum(line["occurrence_count"] for line in milk["lines"]) == 42
    assert milk["aggregated"]["unit"] == "cl"
    assert milk["aggregated"]["quantity"] == pytest.approx(700.014)
    assert {line["member_id"] for line in milk["lines"]} == {str(adult_a.uuid), str(adult_b.uuid)}


async def test_presence_change_and_local_exception_reconcile_only_generated_occurrences(
    routine_service,
    recipe_client,
):
    adult_a = await _member(routine_service, "Adulte A")
    adult_b = await _member(routine_service, "Adulte B")
    await _configure_breakfast(routine_service, [adult_a, adult_b])
    routine_a = await _cappuccino_routine(routine_service, recipe_client, adult_a)
    await _cappuccino_routine(routine_service, recipe_client, adult_b)

    skipped_routine, exception = await routine_service.skip_member_routine_occurrence(
        routine_a.uuid,
        date(2026, 1, 6),
        routine_a.version,
        "Pas de cappuccino mardi",
    )
    skipped = await routine_service.get_calendar(PERIOD_START, PERIOD_END)

    assert exception.occurrence_date == date(2026, 1, 6)
    assert len([item for slot in skipped.slots for item in slot.routine_occurrences]) == 13

    restored = await routine_service.restore_member_routine_occurrence(
        skipped_routine.uuid,
        date(2026, 1, 6),
        skipped_routine.version,
    )
    assert restored.exceptions == []

    schedule, rules = await routine_service.get_household_schedule()
    tuesday_rule = next(rule for rule in rules if rule.day_of_week == DayOfWeek.TUESDAY)
    updated_rules = [
        rule.model_copy(update={"member_ids": [adult_a.uuid], "headcount": 1})
        if rule.uuid == tuesday_rule.uuid
        else rule
        for rule in rules
    ]
    await routine_service.update_household_schedule(schedule, updated_rules, schedule.version)
    reconciled = await routine_service.get_calendar(PERIOD_START, PERIOD_END)
    tuesday = next(
        slot
        for slot in reconciled.slots
        if slot.date == date(2026, 1, 6) and slot.slot_code == "breakfast"
    )

    assert [item.member_id for item in tuesday.routine_occurrences] == [adult_a.uuid]


async def test_missing_direct_quantity_is_to_check_and_never_estimated(routine_service, recipe_client):
    child = await _member(routine_service, "Enfant")
    await _configure_breakfast(routine_service, [child])
    routine = await routine_service.create_member_meal_routine(
        MemberMealRoutine(
            member_id=child.uuid,
            label="Nutella",
            slot_code="breakfast",
            repetitions=3,
            source_type=MemberRoutineSourceType.INGREDIENTS,
            ingredients=[MemberRoutineIngredient(ingredient_uuid=recipe_client.nutella_uuid)],
        ),
    )

    projection = await routine_service.build_calendar_shopping_projection(PERIOD_START, PERIOD_END)

    assert all(item["ingredient_uuid"] != str(recipe_client.nutella_uuid) for item in projection["ingredients"])
    assert projection["warnings"] == [
        {
            "code": "missing_quantity",
            "status": "to_check",
            "ingredient_uuid": str(recipe_client.nutella_uuid),
            "routine_uuid": str(routine.uuid),
            "member_id": str(child.uuid),
            "details": "La quantité doit être renseignée explicitement pour cette routine.",
        },
    ]


async def test_projection_preserves_manual_and_routine_provenance_without_silent_deduplication(
    routine_service,
    recipe_client,
):
    adult = await _member(routine_service, "Adulte")
    await _configure_breakfast(routine_service, [adult])
    routine = await _cappuccino_routine(routine_service, recipe_client, adult)
    manual_recipe_uuid = uuid7()
    manual_item = MealItem(
        position=0,
        item_type=MealItemType.RECIPE,
        headcount=1,
        recipe_uuid=manual_recipe_uuid,
        recipe_snapshot=RecipeSnapshot(
            recipe_uuid=manual_recipe_uuid,
            title="Café manuel",
            servings_default=1,
            ingredients=[
                RecipeSnapshotIngredient(
                    ingredient_uuid=recipe_client.milk_uuid,
                    name="Lait",
                    quantity=10,
                    unit="cl",
                ),
            ],
            snapshot_taken_at=datetime.now(timezone.utc),
        ),
    )
    plan = await routine_service.create(
        build_meal_plan(
            date_start=PERIOD_START,
            date_end=PERIOD_START,
            slots=[
                MealSlot(
                    date=PERIOD_START,
                    slot_code="breakfast",
                    member_ids=[adult.uuid],
                    headcount=1,
                    items=[manual_item],
                ),
            ],
        ),
    )

    first = await routine_service.build_shopping_projection(plan.uuid)
    second = await routine_service.build_shopping_projection(plan.uuid)
    milk = next(item for item in first["ingredients"] if item["ingredient_uuid"] == str(recipe_client.milk_uuid))

    assert first["ingredients"] == second["ingredients"]
    assert {line["source_type"] for line in milk["lines"]} == {"recipe", "member_routine"}
    assert next(line for line in milk["lines"] if line["source_type"] == "member_routine")["routine_uuid"] == str(routine.uuid)

    await routine_service.delete_member_meal_routine(routine.uuid, routine.version)
    after_delete = await routine_service.build_shopping_projection(plan.uuid)
    milk_after_delete = next(
        item
        for item in after_delete["ingredients"]
        if item["ingredient_uuid"] == str(recipe_client.milk_uuid)
    )
    assert [line["source_type"] for line in milk_after_delete["lines"]] == ["recipe"]


async def test_incompatible_routine_units_keep_separate_totals_and_warning(routine_service, recipe_client):
    adult = await _member(routine_service, "Adulte")
    await _configure_breakfast(routine_service, [adult])
    for unit in ("g", "pièce"):
        await routine_service.create_member_meal_routine(
            MemberMealRoutine(
                member_id=adult.uuid,
                label=f"Nutella {unit}",
                slot_code="breakfast",
                source_type=MemberRoutineSourceType.INGREDIENTS,
                ingredients=[
                    MemberRoutineIngredient(
                        ingredient_uuid=recipe_client.nutella_uuid,
                        quantity=1,
                        unit=unit,
                    ),
                ],
            ),
        )

    projection = await routine_service.build_calendar_shopping_projection(PERIOD_START, PERIOD_START)

    assert {item["aggregated"]["unit"] for item in projection["ingredients"]} == {"g", "pièce"}
    assert projection["warnings"] == [
        {
            "code": "unit_mismatch",
            "ingredient_uuid": str(recipe_client.nutella_uuid),
            "details": "g vs pièce",
        },
    ]


async def test_vacation_parity_and_recurring_guest_use_existing_presence_rules(routine_service, recipe_client):
    guest = await _member(routine_service, "Invité", MemberType.RECURRING_GUEST)
    await _configure_breakfast(
        routine_service,
        [guest],
        school_period_type=SchoolPeriodType.VACATION,
        week_parity=WeekParity.ODD,
    )
    await routine_service.create_school_vacation_period(
        SchoolVacationPeriod(
            source=VacationPeriodSource.MANUAL,
            name="Vacances",
            start_date=date(2026, 1, 12),
            end_date=date(2026, 1, 18),
        ),
    )
    await _cappuccino_routine(routine_service, recipe_client, guest)

    regular_even = await routine_service.get_calendar(PERIOD_START, PERIOD_START)
    vacation_odd = await routine_service.get_calendar(date(2026, 1, 12), date(2026, 1, 12))

    assert [item for slot in regular_even.slots for item in slot.routine_occurrences] == []
    assert len([item for slot in vacation_odd.slots for item in slot.routine_occurrences]) == 1


async def test_metadata_update_preserves_snapshot_and_slot_change_clears_exceptions(
    routine_service,
    recipe_client,
):
    adult = await _member(routine_service, "Adulte")
    await _configure_breakfast(routine_service, [adult])
    routine = await _cappuccino_routine(routine_service, recipe_client, adult)
    skipped, _ = await routine_service.skip_member_routine_occurrence(
        routine.uuid,
        PERIOD_START,
        routine.version,
    )
    recipe_client.fail_recipe_reads = True

    updated = await routine_service.update_member_meal_routine(
        skipped.uuid,
        skipped.model_copy(update={"label": "Cappuccino renommé", "slot_code": "lunch"}),
        skipped.version,
    )

    assert updated.label == "Cappuccino renommé"
    assert updated.recipe_snapshot == routine.recipe_snapshot
    assert updated.exceptions == []


async def test_preview_uses_manual_presence_override_and_rejects_unbounded_range(
    routine_service,
    recipe_client,
):
    adult = await _member(routine_service, "Adulte")
    await _configure_breakfast(routine_service, [])
    routine = await _cappuccino_routine(routine_service, recipe_client, adult)
    await routine_service.patch_calendar(
        [
            SlotPatchOperation(
                op="set_members",
                slot_date=PERIOD_START,
                slot_code="breakfast",
                member_ids=[adult.uuid],
            ),
        ],
        date_start=PERIOD_START,
        date_end=PERIOD_START,
    )

    preview = await routine_service.preview_member_meal_routine(
        routine.uuid,
        PERIOD_START,
        PERIOD_START,
    )
    assert preview["occurrences_count"] == 1

    routine_service._max_calendar_days = 7
    with pytest.raises(InvalidMealPlanOperation, match="cannot exceed 7 days"):
        await routine_service.preview_member_meal_routine(
            routine.uuid,
            PERIOD_START,
            PERIOD_START.replace(day=12),
        )
    with pytest.raises(InvalidMealPlanOperation, match="cannot exceed 7 days"):
        await routine_service.get_calendar(PERIOD_START, PERIOD_START.replace(day=12))


async def test_deleted_member_routine_is_not_materialized(routine_service, recipe_client):
    adult = await _member(routine_service, "Adulte")
    await _configure_breakfast(routine_service, [adult])
    await _cappuccino_routine(routine_service, recipe_client, adult)

    await routine_service.delete_household_member(adult.uuid, adult.version)
    calendar = await routine_service.get_calendar(PERIOD_START, PERIOD_START)

    assert [item for slot in calendar.slots for item in slot.routine_occurrences] == []


async def test_incomplete_recipe_ingredient_is_excluded_with_warning(
    routine_service,
    recipe_client,
):
    adult = await _member(routine_service, "Adulte")
    await _configure_breakfast(routine_service, [adult])
    recipe_client.missing_recipe_values = True
    routine = await _cappuccino_routine(routine_service, recipe_client, adult)

    projection = await routine_service.build_calendar_shopping_projection(PERIOD_START, PERIOD_START)

    assert projection["ingredients"] == []
    assert projection["warnings"] == [
        {
            "code": "missing_quantity",
            "status": "to_check",
            "ingredient_uuid": str(recipe_client.milk_uuid),
            "routine_uuid": str(routine.uuid),
            "member_id": str(adult.uuid),
            "details": "La recette contient un ingrédient incomplet, exclu de la projection.",
        },
    ]
