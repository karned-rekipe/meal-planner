import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import fastmcp
import pytest

from adapters.input.fastmcp.tools import AdminMCP, MealPlanMCP
from adapters.output.http.static_recipe_client import StaticRecipeClient
from adapters.output.memory.repository import (
    InMemoryHouseholdMemberRepository,
    InMemoryHouseholdScheduleRepository,
    InMemorySchoolVacationPeriodRepository,
    InMemoryMemberMealRoutineRepository,
    InMemoryTenantPreferencesRepository,
)
from application.services.meal_plan_service import MealPlanService
from domain.models.enums import VacationPeriodSource
from domain.models.school_vacation_period import SchoolVacationPeriod
from domain.models.recipe_snapshot import (
    RecipePreparationConstraintSnapshot,
    RecipeSnapshot,
)
from tests.units.factories import DEFAULT_DATE_START, meal_plan_payload


@pytest.fixture
def mcp_app():
    return fastmcp.FastMCP("test")


class FakeSchoolVacationCalendarClient:
    async def fetch_periods(self, school_zone, date_start, date_end):
        return [
            SchoolVacationPeriod(
                source=VacationPeriodSource.OFFICIAL,
                school_zone=school_zone,
                name="Vacances officielles",
                start_date=date(2027, 2, 13),
                end_date=date(2027, 2, 28),
            )
        ]


class BourguignonRecipeClient(StaticRecipeClient):
    async def get_recipe_snapshot(self, recipe_uuid):
        return RecipeSnapshot(
            recipe_uuid=recipe_uuid,
            title="Bœuf bourguignon",
            servings_default=4,
            ingredients=[],
            snapshot_taken_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
            recipe_version=7,
            preparation_constraints=[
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
            ],
        )


@pytest.fixture
def service(repo, logger):
    return MealPlanService(
        repo,
        logger,
        recipe_client=StaticRecipeClient(),
        tenant_preferences_repository=InMemoryTenantPreferencesRepository(),
        household_member_repository=InMemoryHouseholdMemberRepository(),
        household_schedule_repository=InMemoryHouseholdScheduleRepository(),
        member_meal_routine_repository=InMemoryMemberMealRoutineRepository(),
        school_vacation_period_repository=InMemorySchoolVacationPeriodRepository(),
        school_vacation_calendar_client=FakeSchoolVacationCalendarClient(),
    )


@pytest.fixture
async def client(service, logger, mcp_app):
    with patch(
        "adapters.input.fastmcp.tools.meal_plan_tools.inject_tenant_uri",
        new=AsyncMock(),
    ):
        with patch(
            "adapters.input.fastmcp.tools.meal_plan_tools.require_auth_mcp",
            new=AsyncMock(return_value={"sub": "test-user"}),
        ):
            with patch(
                "adapters.input.fastmcp.tools.admin_tools.require_admin_mcp",
                new=AsyncMock(return_value={"sub": "test-user"}),
            ):
                with patch(
                    "adapters.input.fastmcp.tools.admin_tools.inject_tenant_uri",
                    new=AsyncMock(),
                ):
                    from infrastructure.purge_registry import PurgeRegistry

                    registry = PurgeRegistry()
                    registry.register("meal_plans", service.purge)
                    MealPlanMCP(service, logger, mcp_app)
                    AdminMCP(registry, logger, mcp_app)
                    async with fastmcp.Client(mcp_app) as c:
                        yield c


def _data(result) -> dict | list | None:
    if not result.content:
        return result.data
    return json.loads(result.content[0].text)


def _payload(name: str = "Semaine test") -> dict:
    return meal_plan_payload(name)


@pytest.fixture
async def created(client) -> dict:
    result = await client.call_tool("create_meal_plan", {"payload": _payload()})
    data = _data(result)
    assert isinstance(data, dict)
    return data


async def test_create_returns_plan(client):
    result = await client.call_tool(
        "create_meal_plan", {"payload": _payload("Semaine MCP")}
    )
    data = _data(result)
    assert data["name"] == "Semaine MCP"
    assert len(data["slots"]) == 14


async def test_preparation_mcp_tools_preview_list_update_and_reconcile(client, service):
    service._recipe_client = BourguignonRecipeClient()
    recipe_uuid = uuid4()
    preview = _data(
        await client.call_tool(
            "preview_recipe_preparation",
            {
                "payload": {
                    "recipe_uuid": str(recipe_uuid),
                    "slot_date": "2027-01-14",
                    "slot_code": "dinner",
                    "service_time": "20:00",
                    "headcount": 4,
                }
            },
        )
    )
    assert len(preview["tasks"]) == 3

    created = _data(
        await client.call_tool(
            "create_meal_plan",
            {
                "payload": {
                    "name": "Semaine bourguignon",
                    "date_start": "2027-01-14",
                    "date_end": "2027-01-14",
                }
            },
        )
    )
    created = _data(
        await client.call_tool(
            "patch_meal_plan_slots",
            {
                "uuid": created["uuid"],
                "expected_version": created["version"],
                "payload": {
                    "operations": [
                        {
                            "op": "add_item",
                            "slot_date": "2027-01-14",
                            "slot_code": "dinner",
                            "item": {
                                "item_type": "recipe",
                                "recipe_uuid": str(recipe_uuid),
                                "headcount": 4,
                            },
                        }
                    ]
                },
            },
        )
    )
    listed = _data(
        await client.call_tool(
            "list_preparation_tasks",
            {
                "date_from": "2027-01-13",
                "date_to": "2027-01-14",
            },
        )
    )
    assert len(listed) == 3

    completed = _data(
        await client.call_tool(
            "update_preparation_task",
            {
                "uuid": listed[0]["uuid"],
                "expected_version": listed[0]["plan_version"],
                "payload": {"status": "completed"},
            },
        )
    )
    assert completed["status"] == "completed"

    reconciled = _data(
        await client.call_tool(
            "reconcile_preparation_tasks",
            {
                "meal_plan_uuid": created["uuid"],
                "expected_version": completed["plan_version"],
            },
        )
    )
    assert any(
        task["status"] == "completed" for task in reconciled["preparation_tasks"]
    )


async def test_get_found(client, created):
    result = await client.call_tool("get_meal_plan", {"uuid": created["uuid"]})
    assert _data(result)["name"] == "Semaine test"


async def test_get_not_found_returns_none(client):
    result = await client.call_tool(
        "get_meal_plan", {"uuid": "01951234-5678-7abc-def0-000000000000"}
    )
    assert _data(result) is None


async def test_update_changes_name(client, created):
    payload = {
        "name": "Semaine ajustée",
        "date_start": created["date_start"],
        "date_end": created["date_end"],
        "status": created["status"],
        "slots": created["slots"],
    }
    await client.call_tool(
        "update_meal_plan",
        {
            "uuid": created["uuid"],
            "expected_version": created["version"],
            "payload": payload,
        },
    )
    result = await client.call_tool("get_meal_plan", {"uuid": created["uuid"]})
    assert _data(result)["name"] == "Semaine ajustée"


async def test_patch_headcount(client, created):
    result = await client.call_tool(
        "patch_meal_plan_slots",
        {
            "uuid": created["uuid"],
            "expected_version": created["version"],
            "payload": {
                "operations": [
                    {
                        "op": "set_headcount",
                        "slot_date": DEFAULT_DATE_START.isoformat(),
                        "slot_code": "lunch",
                        "headcount": 2,
                    }
                ]
            },
        },
    )
    slot = next(
        item
        for item in _data(result)["slots"]
        if item["date"] == DEFAULT_DATE_START.isoformat()
        and item["slot_code"] == "lunch"
    )
    assert slot["headcount"] == 2


async def test_patch_calendar_extends_perpetual_plan_without_bounded_plan_uuid(client):
    target_date = DEFAULT_DATE_START + timedelta(days=14)
    result = await client.call_tool(
        "patch_calendar",
        {
            "payload": {
                "operations": [
                    {
                        "op": "set_headcount",
                        "slot_date": target_date.isoformat(),
                        "slot_code": "lunch",
                        "headcount": 2,
                    }
                ]
            },
            "date_from": target_date.isoformat(),
            "date_to": target_date.isoformat(),
        },
    )

    data = _data(result)
    slot = next(
        item
        for item in data["slots"]
        if item["date"] == target_date.isoformat() and item["slot_code"] == "lunch"
    )
    assert slot["headcount"] == 2
    assert data["date_start"] == target_date.isoformat()
    assert data["date_end"] == target_date.isoformat()


async def test_delete_hides_meal_plan(client, created):
    await client.call_tool(
        "delete_meal_plan",
        {"uuid": created["uuid"], "expected_version": created["version"]},
    )
    result = await client.call_tool("get_meal_plan", {"uuid": created["uuid"]})
    assert _data(result) is None


async def test_list_all(client):
    await client.call_tool("create_meal_plan", {"payload": _payload("Semaine 1")})
    await client.call_tool("create_meal_plan", {"payload": _payload("Semaine 2")})
    result = await client.call_tool("list_meal_plans", {})
    assert len(_data(result)["data"]) == 2


async def test_list_filtered(client):
    await client.call_tool("create_meal_plan", {"payload": _payload("Semaine draft")})
    result = await client.call_tool("list_meal_plans", {"status": "draft"})
    items = _data(result)["data"]
    assert len(items) == 1
    assert items[0]["status"] == "draft"


async def test_transition_status(client, created):
    result = await client.call_tool(
        "transition_meal_plan_status",
        {
            "uuid": created["uuid"],
            "expected_version": created["version"],
            "target_status": "confirmed",
        },
    )
    assert _data(result)["status"] == "confirmed"


async def test_purge_returns_count(client):
    result = await client.call_tool("purge_all", {})
    data = _data(result)
    assert "purged" in data
    assert "total" in data


async def test_household_schedule_tools(client):
    member = _data(
        await client.call_tool(
            "create_household_member",
            {
                "payload": {
                    "name": "Alice",
                    "member_type": "resident",
                    "gender": "female",
                    "birth_year": 2018,
                    "color": "#4a90d9",
                },
            },
        )
    )
    current = _data(await client.call_tool("get_household_schedule", {}))
    result = await client.call_tool(
        "update_household_schedule",
        {
            "expected_version": current["version"],
            "payload": {
                "school_zone": "A",
                "rules": [
                    {
                        "week_parity": "even",
                        "school_period_type": "regular",
                        "day_of_week": "monday",
                        "meal_slot_code": "lunch",
                        "member_ids": [member["uuid"]],
                    }
                ],
            },
        },
    )

    data = _data(result)
    assert data["school_zone"] == "A"
    assert data["schedule_mode"] == "members"
    assert data["rules"][0]["headcount"] == 1
    assert data["rules"][0]["member_ids"] == [member["uuid"]]


async def test_household_member_tools(client):
    payload = {
        "name": "Aubin",
        "member_type": "resident",
        "gender": "male",
        "birth_year": 2016,
        "color": "#2E8B57",
    }
    created = _data(
        await client.call_tool(
            "create_household_member",
            {"payload": payload},
        )
    )
    replay = _data(
        await client.call_tool("create_household_member", {"payload": payload})
    )
    assert replay["uuid"] == created["uuid"]
    listed = _data(await client.call_tool("list_household_members", {}))
    assert [member["uuid"] for member in listed] == [created["uuid"]]

    updated = _data(
        await client.call_tool(
            "update_household_member",
            {
                "uuid": created["uuid"],
                "expected_version": created["version"],
                "payload": {
                    "name": "Aubin B.",
                    "member_type": "resident",
                    "gender": "male",
                    "birth_year": 2016,
                    "color": "#7C3AED",
                },
            },
        )
    )
    assert updated["name"] == "Aubin B."

    result = await client.call_tool(
        "delete_household_member",
        {"uuid": updated["uuid"], "expected_version": updated["version"]},
    )
    assert _data(result)["deleted"] is True


async def test_member_meal_routine_tools_materialize_and_reconcile(client):
    member = _data(
        await client.call_tool(
            "create_household_member",
            {
                "payload": {
                    "name": "Alice",
                    "member_type": "resident",
                    "gender": "female",
                    "birth_year": 1990,
                    "color": "#4A90D9",
                },
            },
        )
    )
    schedule = _data(await client.call_tool("get_household_schedule", {}))
    await client.call_tool(
        "update_household_schedule",
        {
            "expected_version": schedule["version"],
            "payload": {
                "school_zone": "A",
                "rules": [
                    {
                        "week_parity": "even",
                        "school_period_type": "regular",
                        "day_of_week": "monday",
                        "meal_slot_code": "lunch",
                        "member_ids": [member["uuid"]],
                    },
                ],
            },
        },
    )
    ingredient_uuid = "01951234-5678-7abc-def0-000000000123"
    created = _data(
        await client.call_tool(
            "create_member_meal_routine",
            {
                "payload": {
                    "member_id": member["uuid"],
                    "label": "Fruit",
                    "slot_code": "lunch",
                    "days_of_week": ["monday"],
                    "repetitions": 1,
                    "source_type": "ingredients",
                    "ingredients": [
                        {
                            "ingredient_uuid": ingredient_uuid,
                            "quantity": 1,
                            "unit": "pièce",
                        },
                    ],
                },
            },
        )
    )

    listed = _data(
        await client.call_tool(
            "list_member_meal_routines",
            {"member_id": member["uuid"]},
        )
    )
    calendar = _data(
        await client.call_tool(
            "get_meal_calendar",
            {"date_from": "2026-01-05", "date_to": "2026-01-05"},
        )
    )
    projection = _data(
        await client.call_tool(
            "get_calendar_shopping_projection",
            {"date_from": "2026-01-05", "date_to": "2026-01-05"},
        )
    )

    assert [routine["uuid"] for routine in listed] == [created["uuid"]]
    lunch = next(slot for slot in calendar["slots"] if slot["slot_code"] == "lunch")
    assert [item["routine_uuid"] for item in lunch["routine_occurrences"]] == [
        created["uuid"]
    ]
    assert projection["ingredients"][0]["lines"][0]["source_type"] == "member_routine"

    skipped = _data(
        await client.call_tool(
            "skip_member_routine_occurrence",
            {
                "uuid": created["uuid"],
                "expected_version": created["version"],
                "payload": {"occurrence_date": "2026-01-05", "reason": "Absent"},
            },
        )
    )
    preview = _data(
        await client.call_tool(
            "preview_member_meal_routine",
            {
                "uuid": created["uuid"],
                "date_from": "2026-01-05",
                "date_to": "2026-01-05",
            },
        )
    )
    assert preview["occurrences_count"] == 0

    restored = _data(
        await client.call_tool(
            "restore_member_routine_occurrence",
            {
                "uuid": created["uuid"],
                "occurrence_date": "2026-01-05",
                "expected_version": skipped["routine"]["version"],
            },
        )
    )
    refreshed = _data(
        await client.call_tool(
            "refresh_member_meal_routine_source",
            {"uuid": created["uuid"], "expected_version": restored["version"]},
        )
    )
    deleted = _data(
        await client.call_tool(
            "delete_member_meal_routine",
            {"uuid": created["uuid"], "expected_version": refreshed["version"]},
        )
    )
    assert deleted["deleted"] is True


async def test_school_vacation_period_tools(client):
    result = await client.call_tool(
        "create_school_vacation_period",
        {
            "payload": {
                "source": "manual",
                "school_zone": None,
                "name": "Vacances manuelles",
                "start_date": "2026-01-05",
                "end_date": "2026-01-11",
            }
        },
    )
    created = _data(result)

    list_result = await client.call_tool("list_school_vacation_periods", {})
    periods = _data(list_result)

    assert created["name"] == "Vacances manuelles"
    assert periods[0]["uuid"] == created["uuid"]

    updated_result = await client.call_tool(
        "update_school_vacation_period",
        {
            "uuid": created["uuid"],
            "expected_version": created["version"],
            "payload": {
                "source": "manual",
                "school_zone": None,
                "name": "Vacances ajustées",
                "start_date": "2026-01-06",
                "end_date": "2026-01-12",
            },
        },
    )
    updated = _data(updated_result)
    delete_result = await client.call_tool(
        "delete_school_vacation_period",
        {"uuid": created["uuid"], "expected_version": updated["version"]},
    )

    assert updated["name"] == "Vacances ajustées"
    assert _data(delete_result)["deleted"] is True


async def test_school_zone_and_official_calendar_sync_tools(client):
    current = _data(await client.call_tool("get_household_schedule", {}))
    updated = _data(
        await client.call_tool(
            "set_household_school_zone",
            {
                "expected_version": current["version"],
                "payload": {"school_zone": "C"},
            },
        )
    )
    assert updated["school_zone"] == "C"

    result = _data(
        await client.call_tool(
            "sync_official_school_vacation_periods",
            {
                "payload": {
                    "date_start": "2027-01-01",
                    "date_end": "2027-12-31",
                },
            },
        )
    )
    assert result["school_zone"] == "C"
    assert result["created"] == 1
