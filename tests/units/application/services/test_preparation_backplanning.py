from datetime import date, datetime, time, timedelta, timezone

import pytest
from uuid6 import uuid7

from adapters.output.memory.repository import InMemoryTenantPreferencesRepository
from application.services.meal_plan_service import ItemRef, MealItemInput, MealPlanService, SlotPatchOperation
from domain.models.enums import MealItemType
from domain.models.meal_item import MealItem
from domain.models.meal_plan import MealPlan
from domain.models.meal_slot import MealSlot
from domain.models.preparation_task import PreparationTaskStatus
from domain.models.recipe_snapshot import RecipePreparationConstraintSnapshot, RecipeSnapshot


def _snapshot(*, constraints: list[RecipePreparationConstraintSnapshot]) -> RecipeSnapshot:
    recipe_uuid = uuid7()
    return RecipeSnapshot(
        recipe_uuid=recipe_uuid,
        title="Bœuf bourguignon",
        servings_default=4,
        ingredients=[],
        snapshot_taken_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
        recipe_version=7,
        preparation_constraints=constraints,
    )


def _bourguignon_snapshot() -> RecipeSnapshot:
    return _snapshot(constraints=[
        RecipePreparationConstraintSnapshot(
            key="marinade",
            label="Mettre le bœuf à mariner",
            kind="marinating",
            duration_type="passive",
            duration_minutes=24 * 60,
            reminder_lead_minutes=4 * 60,
            source_step_rank=1,
        ),
        RecipePreparationConstraintSnapshot(
            key="cuisson",
            label="Lancer la cuisson",
            kind="cooking",
            duration_type="passive",
            duration_minutes=4 * 60,
            depends_on=["marinade"],
            source_step_rank=2,
        ),
    ])


def _plan(snapshot: RecipeSnapshot, *, target_date: date = date(2027, 1, 14)) -> tuple[MealPlan, MealItem]:
    item = MealItem(
        position=0,
        item_type=MealItemType.RECIPE,
        headcount=4,
        recipe_uuid=snapshot.recipe_uuid,
        recipe_snapshot=snapshot,
    )
    plan = MealPlan(
        name="Semaine test",
        date_start=target_date,
        date_end=target_date + timedelta(days=2),
        slots=[MealSlot(date=target_date, slot_code="dinner", headcount=4, items=[item])],
    )
    return plan, item


def _service(repo, logger) -> MealPlanService:
    return MealPlanService(
        repo,
        logger,
        tenant_preferences_repository=InMemoryTenantPreferencesRepository(),
    )


async def test_bourguignon_backplanning_matches_service_cooking_marinade_and_reminder(repo, logger):
    service = _service(repo, logger)
    created = await service.create(_plan(_bourguignon_snapshot())[0])

    tasks = {f"{task.source_constraint_key}:{task.kind.value}": task for task in created.preparation_tasks}

    assert tasks["cuisson:start"].scheduled_at == datetime(2027, 1, 14, 15, 0, tzinfo=timezone.utc)
    assert tasks["marinade:start"].scheduled_at == datetime(2027, 1, 13, 15, 0, tzinfo=timezone.utc)
    assert tasks["marinade:reminder"].scheduled_at == datetime(2027, 1, 13, 11, 0, tzinfo=timezone.utc)
    assert {task.target_meal_at for task in tasks.values()} == {
        datetime(2027, 1, 14, 19, 0, tzinfo=timezone.utc)
    }


async def test_reconciliation_is_idempotent_and_same_recipe_occurrences_are_independent(repo, logger):
    service = _service(repo, logger)
    snapshot = _bourguignon_snapshot()
    plan, first_item = _plan(snapshot)
    second_item = first_item.model_copy(update={"uuid": uuid7(), "position": 1})
    plan = plan.model_copy(update={
        "slots": [plan.slots[0].model_copy(update={"items": [first_item, second_item]})],
    })

    once = await service._reconcile_preparation_plan(plan, now=datetime(2027, 1, 1, tzinfo=timezone.utc))
    twice = await service._reconcile_preparation_plan(once, now=datetime(2027, 1, 1, tzinfo=timezone.utc))

    assert len(once.preparation_tasks) == 6
    assert [task.uuid for task in twice.preparation_tasks] == [task.uuid for task in once.preparation_tasks]
    assert len({task.uuid for task in once.preparation_tasks}) == 6


async def test_public_reconciliation_does_not_increment_version_when_nothing_changed(repo, logger):
    service = _service(repo, logger)
    created = await service.create(_plan(_bourguignon_snapshot())[0])

    reconciled = await service.reconcile_preparation_tasks(created.uuid, created.version)

    assert reconciled.version == created.version
    assert reconciled.preparation_tasks == created.preparation_tasks


async def test_move_recalculates_automatic_tasks_without_touching_manual_note(repo, logger):
    service = _service(repo, logger)
    snapshot = _bourguignon_snapshot()
    plan, item = _plan(snapshot)
    note = MealItem(position=1, item_type=MealItemType.NOTE, note="Acheter du pain")
    plan = plan.model_copy(update={"slots": [plan.slots[0].model_copy(update={"items": [item, note]})]})
    created = await service.create(plan)
    original_by_key = {task.uuid: task.scheduled_at for task in created.preparation_tasks}

    moved = await service.patch_slots(
        created.uuid,
        [
            SlotPatchOperation(
                op="remove_item",
                slot_date=date(2027, 1, 14),
                slot_code="dinner",
                item_uuid=item.uuid,
            ),
            SlotPatchOperation(
                op="add_item",
                slot_date=date(2027, 1, 15),
                slot_code="dinner",
                item=MealItemInput(
                    uuid=item.uuid,
                    item_type=MealItemType.RECIPE,
                    headcount=4,
                    recipe_uuid=snapshot.recipe_uuid,
                    recipe_snapshot=snapshot,
                ),
            ),
        ],
        created.version,
    )

    assert [
        entry.note
        for slot in moved.slots
        for entry in slot.items
        if entry.item_type == MealItemType.NOTE
    ] == ["Acheter du pain"]
    assert {task.uuid for task in moved.preparation_tasks} == set(original_by_key)
    assert all(task.scheduled_at == original_by_key[task.uuid] + timedelta(days=1) for task in moved.preparation_tasks)


async def test_remove_recipe_deletes_only_unfinished_automatic_tasks(repo, logger):
    service = _service(repo, logger)
    plan, item = _plan(_bourguignon_snapshot())
    note = MealItem(position=1, item_type=MealItemType.NOTE, note="Note manuelle")
    plan = plan.model_copy(update={"slots": [plan.slots[0].model_copy(update={"items": [item, note]})]})
    created = await service.create(plan)

    updated = await service.patch_slots(
        created.uuid,
        [SlotPatchOperation(
            op="remove_item",
            slot_date=date(2027, 1, 14),
            slot_code="dinner",
            item_uuid=item.uuid,
        )],
        created.version,
    )

    assert updated.preparation_tasks == []
    assert any(entry.note == "Note manuelle" for slot in updated.slots for entry in slot.items)


async def test_manual_override_is_preserved_while_calculated_time_moves(repo, logger):
    service = _service(repo, logger)
    plan, item = _plan(_bourguignon_snapshot())
    created = await service.create(plan)
    task = created.preparation_tasks[0]
    override = task.scheduled_at + timedelta(hours=2)
    overridden, overridden_version = await service.update_preparation_task(
        task.uuid,
        expected_plan_version=created.version,
        scheduled_at=override,
    )

    moved = await service.patch_slots(
        created.uuid,
        [
            SlotPatchOperation(
                op="remove_item",
                slot_date=date(2027, 1, 14),
                slot_code="dinner",
                item_uuid=item.uuid,
            ),
            SlotPatchOperation(
                op="add_item",
                slot_date=date(2027, 1, 15),
                slot_code="dinner",
                item=MealItemInput(
                    uuid=item.uuid,
                    item_type=MealItemType.RECIPE,
                    headcount=4,
                    recipe_uuid=item.recipe_uuid,
                    recipe_snapshot=item.recipe_snapshot,
                ),
            ),
        ],
        overridden_version,
    )
    moved_task = next(candidate for candidate in moved.preparation_tasks if candidate.uuid == task.uuid)

    assert overridden.manual_override is True
    assert moved_task.scheduled_at == override
    assert moved_task.calculated_scheduled_at == task.calculated_scheduled_at + timedelta(days=1)


async def test_slot_time_change_recalculates_automatic_tasks(repo, logger):
    service = _service(repo, logger)
    created = await service.create(_plan(_bourguignon_snapshot())[0])
    before = {task.uuid: task.scheduled_at for task in created.preparation_tasks}
    preferences = await service.get_tenant_preferences()
    shifted_slots = [
        slot.model_copy(update={"local_time": time(21, 0)}) if slot.code == "dinner" else slot
        for slot in preferences.meal_slots
    ]

    await service.update_tenant_preferences(
        preferences.model_copy(update={"meal_slots": shifted_slots}),
        preferences.version,
    )
    updated = await service.read(created.uuid)

    assert updated is not None
    assert {task.uuid for task in updated.preparation_tasks} == set(before)
    assert all(task.scheduled_at == before[task.uuid] + timedelta(hours=1) for task in updated.preparation_tasks)


async def test_completed_task_is_retained_when_source_disappears(repo, logger):
    service = _service(repo, logger)
    plan, item = _plan(_bourguignon_snapshot())
    created = await service.create(plan)
    task = created.preparation_tasks[0]
    completed, version = await service.update_preparation_task(
        task.uuid,
        expected_plan_version=created.version,
        status=PreparationTaskStatus.COMPLETED,
    )

    updated = await service.patch_slots(
        created.uuid,
        [SlotPatchOperation(
            op="remove_item",
            slot_date=date(2027, 1, 14),
            slot_code="dinner",
            item_uuid=item.uuid,
        )],
        version,
    )

    assert completed.completed_at is not None
    assert any(candidate.uuid == task.uuid and candidate.status == PreparationTaskStatus.COMPLETED for candidate in updated.preparation_tasks)
    assert any(warning.code == "completed_task_retained" for warning in updated.preparation_warnings)


async def test_task_status_updates_the_matching_recipe_preparation_step(repo, logger):
    service = _service(repo, logger)
    step_uuid = uuid7()
    snapshot = _snapshot(constraints=[RecipePreparationConstraintSnapshot(
        key="marinade",
        label="Préparer la marinade",
        kind="marinating",
        duration_type="passive",
        duration_minutes=12 * 60,
        reminder_lead_minutes=60,
        source_step_uuid=step_uuid,
        source_step_rank=1,
    )])
    created = await service.create(_plan(snapshot)[0])
    start_task = next(task for task in created.preparation_tasks if task.kind.value == "start")
    reminder_task = next(task for task in created.preparation_tasks if task.kind.value == "reminder")

    _, version = await service.update_preparation_task(
        start_task.uuid,
        expected_plan_version=created.version,
        status=PreparationTaskStatus.COMPLETED,
    )
    with_start_completed = await service.read(created.uuid)

    assert with_start_completed is not None
    prepared_item = next(
        item for slot in with_start_completed.slots for item in slot.items
    )
    assert prepared_item.preparation_progress is not None
    assert prepared_item.preparation_progress.completed_step_ids == [
        f"step:{step_uuid}"
    ]

    _, version = await service.update_preparation_task(
        reminder_task.uuid,
        expected_plan_version=version,
        status=PreparationTaskStatus.COMPLETED,
    )
    _, version = await service.update_preparation_task(
        start_task.uuid,
        expected_plan_version=version,
        status=PreparationTaskStatus.TODO,
    )
    with_reminder_completed = await service.read(created.uuid)

    assert with_reminder_completed is not None
    prepared_item = next(
        item for slot in with_reminder_completed.slots for item in slot.items
    )
    assert prepared_item.preparation_progress is not None
    assert prepared_item.preparation_progress.completed_step_ids == [
        f"step:{step_uuid}"
    ]

    await service.update_preparation_task(
        reminder_task.uuid,
        expected_plan_version=version,
        status=PreparationTaskStatus.TODO,
    )
    reopened = await service.read(created.uuid)

    assert reopened is not None
    prepared_item = next(item for slot in reopened.slots for item in slot.items)
    assert prepared_item.preparation_progress is not None
    assert prepared_item.preparation_progress.completed_step_ids == []


async def test_backplanning_uses_elapsed_utc_time_across_spring_dst(repo, logger):
    service = _service(repo, logger)
    snapshot = _snapshot(constraints=[RecipePreparationConstraintSnapshot(
        key="attente",
        label="Laisser reposer 24 h",
        kind="resting",
        duration_type="passive",
        duration_minutes=24 * 60,
        source_step_rank=1,
    )])
    plan, _ = _plan(snapshot, target_date=date(2027, 3, 28))

    reconciled = await service._reconcile_preparation_plan(
        plan,
        now=datetime(2027, 3, 1, tzinfo=timezone.utc),
    )
    task = reconciled.preparation_tasks[0]

    assert task.target_meal_at == datetime(2027, 3, 28, 18, 0, tzinfo=timezone.utc)
    assert task.scheduled_at == datetime(2027, 3, 27, 18, 0, tzinfo=timezone.utc)
    assert task.target_meal_at - task.scheduled_at == timedelta(hours=24)


@pytest.mark.parametrize(
    "target_date, expected_code",
    [
        (date(2027, 3, 28), "nonexistent_local_time"),
        (date(2027, 10, 31), "ambiguous_local_time"),
    ],
)
async def test_uncertain_dst_service_time_warns_without_generating_tasks(
    repo,
    logger,
    target_date,
    expected_code,
):
    service = _service(repo, logger)
    snapshot = _snapshot(constraints=[RecipePreparationConstraintSnapshot(
        key="attente",
        label="Attendre",
        kind="waiting",
        duration_type="passive",
        duration_minutes=60,
        source_step_rank=1,
    )])
    plan, item = _plan(snapshot, target_date=target_date)
    plan = plan.model_copy(update={
        "slots": [plan.slots[0].model_copy(update={
            "items": [item.model_copy(update={"service_time": time(2, 30)})],
        })],
    })

    reconciled = await service._reconcile_preparation_plan(
        plan,
        now=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )

    assert reconciled.preparation_tasks == []
    assert [warning.code for warning in reconciled.preparation_warnings] == [expected_code]


async def test_stale_recipe_snapshot_is_exposed_as_warning(repo, logger):
    class ChangedRecipeClient:
        async def get_recipe_status(self, recipe_uuid):
            return {"status": "active", "version": 8}

    service = MealPlanService(
        repo,
        logger,
        recipe_client=ChangedRecipeClient(),
        tenant_preferences_repository=InMemoryTenantPreferencesRepository(),
    )
    created = await service.create(_plan(_bourguignon_snapshot())[0])

    read = await service.read(created.uuid)

    assert read is not None
    assert any(warning.code == "recipe_snapshot_stale" for warning in read.preparation_warnings)


async def test_refreshing_modified_recipe_snapshot_recalculates_tasks(repo, logger):
    original = _bourguignon_snapshot()
    refreshed = original.model_copy(update={
        "recipe_version": 8,
        "snapshot_taken_at": datetime(2027, 1, 2, tzinfo=timezone.utc),
        "preparation_constraints": [
            constraint.model_copy(update={"duration_minutes": 5 * 60})
            if constraint.key == "cuisson"
            else constraint
            for constraint in original.preparation_constraints
        ],
    })

    class RefreshedRecipeClient:
        async def get_recipe_snapshot(self, recipe_uuid):
            assert recipe_uuid == original.recipe_uuid
            return refreshed

    service = MealPlanService(
        repo,
        logger,
        recipe_client=RefreshedRecipeClient(),
        tenant_preferences_repository=InMemoryTenantPreferencesRepository(),
    )
    plan, item = _plan(original)
    created = await service.create(plan)
    before = next(
        task
        for task in created.preparation_tasks
        if task.source_constraint_key == "cuisson" and task.kind.value == "start"
    )

    updated = await service.refresh_recipe_snapshots(
        created.uuid,
        [ItemRef(slot_date=date(2027, 1, 14), slot_code="dinner", item_uuid=item.uuid)],
        created.version,
    )
    after = next(task for task in updated.preparation_tasks if task.uuid == before.uuid)

    assert after.recipe_version == 8
    assert after.scheduled_at == before.scheduled_at - timedelta(hours=1)


async def test_invalid_constraint_graph_warns_without_generating_uncertain_tasks(repo, logger):
    service = _service(repo, logger)
    snapshot = _snapshot(constraints=[RecipePreparationConstraintSnapshot(
        key="attente",
        label="Attendre",
        kind="waiting",
        duration_type="passive",
        duration_minutes=60,
        depends_on=["absente"],
        source_step_rank=1,
    )])

    reconciled = await service._reconcile_preparation_plan(
        _plan(snapshot)[0],
        now=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )

    assert reconciled.preparation_tasks == []
    assert [warning.code for warning in reconciled.preparation_warnings] == ["unknown_constraint_dependency"]
