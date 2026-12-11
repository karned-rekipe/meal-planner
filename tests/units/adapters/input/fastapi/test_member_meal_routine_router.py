from datetime import date

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from adapters.input.fastapi.dependencies import inject_tenant_uri
from adapters.input.fastapi.routers import MemberMealRoutineRouter
from adapters.output.http.static_recipe_client import StaticRecipeClient
from adapters.output.memory.repository import (
    InMemoryHouseholdMemberRepository,
    InMemoryHouseholdScheduleRepository,
    InMemoryMemberMealRoutineRepository,
    InMemorySchoolVacationPeriodRepository,
    InMemoryTenantPreferencesRepository,
)
from application.services.meal_plan_service import MealPlanService
from domain.models.enums import DayOfWeek, MemberType, SchoolPeriodType, WeekParity
from domain.models.household_member import HouseholdMember
from domain.models.household_schedule import HouseholdSchedule, HouseholdScheduleRule
from uuid6 import uuid7


def _etag(response) -> str:
    value = response.headers.get("etag")
    assert value
    return value


async def test_member_meal_routine_router_crud_preview_and_exception(repo, logger):
    service = MealPlanService(
        repo,
        logger,
        recipe_client=StaticRecipeClient(),
        tenant_preferences_repository=InMemoryTenantPreferencesRepository(),
        household_member_repository=InMemoryHouseholdMemberRepository(),
        household_schedule_repository=InMemoryHouseholdScheduleRepository(),
        member_meal_routine_repository=InMemoryMemberMealRoutineRepository(),
        school_vacation_period_repository=InMemorySchoolVacationPeriodRepository(),
    )
    member = await service.create_household_member(
        HouseholdMember(name="Alice", member_type=MemberType.RESIDENT, color="#4A90D9"),
    )
    schedule, _ = await service.get_household_schedule()
    await service.update_household_schedule(
        HouseholdSchedule(),
        [
            HouseholdScheduleRule(
                household_schedule_id=schedule.uuid,
                week_parity=WeekParity.EVEN,
                school_period_type=SchoolPeriodType.REGULAR,
                day_of_week=DayOfWeek.MONDAY,
                meal_slot_code="lunch",
                headcount=0,
                member_ids=[member.uuid],
            ),
        ],
        schedule.version,
    )
    ingredient_uuid = uuid7()
    payload = {
        "member_id": str(member.uuid),
        "label": "Fruit du midi",
        "slot_code": "lunch",
        "days_of_week": ["monday"],
        "repetitions": 1,
        "source_type": "ingredients",
        "ingredients": [
            {
                "ingredient_uuid": str(ingredient_uuid),
                "quantity": 1,
                "unit": "pièce",
            },
        ],
    }
    app = FastAPI()
    app.include_router(MemberMealRoutineRouter(service, logger).router)
    app.dependency_overrides[inject_tenant_uri] = lambda: None

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        invalid_recipe_response = await client.post(
            "/v1/member-meal-routines/",
            json={**payload, "source_type": "recipe", "ingredients": [], "recipe_uuid": None},
        )
        assert invalid_recipe_response.status_code == 422

        inverted_period_response = await client.post(
            "/v1/member-meal-routines/",
            json={**payload, "valid_from": "2026-02-01", "valid_to": "2026-01-01"},
        )
        assert inverted_period_response.status_code == 422

        created_response = await client.post("/v1/member-meal-routines/", json=payload)
        assert created_response.status_code == 201
        created = created_response.json()["data"]
        etag = _etag(created_response)

        list_response = await client.get(
            "/v1/member-meal-routines/",
            params={"member_id": str(member.uuid)},
        )
        assert [item["uuid"] for item in list_response.json()["data"]] == [created["uuid"]]

        preview_response = await client.get(
            f"/v1/member-meal-routines/{created['uuid']}/preview",
            params={"date_from": "2026-01-05", "date_to": "2026-01-05"},
        )
        assert preview_response.status_code == 200
        assert preview_response.json()["data"]["occurrences_count"] == 1

        skip_response = await client.post(
            f"/v1/member-meal-routines/{created['uuid']}/exceptions",
            json={"occurrence_date": "2026-01-05", "reason": "Déjeuner extérieur"},
            headers={"If-Match": etag},
        )
        assert skip_response.status_code == 201
        assert skip_response.json()["data"]["exception"]["kind"] == "skip"
        etag = _etag(skip_response)

        preview_response = await client.get(
            f"/v1/member-meal-routines/{created['uuid']}/preview",
            params={"date_from": "2026-01-05", "date_to": "2026-01-05"},
        )
        assert preview_response.json()["data"]["occurrences_count"] == 0

        restore_response = await client.delete(
            f"/v1/member-meal-routines/{created['uuid']}/exceptions/{date(2026, 1, 5).isoformat()}",
            headers={"If-Match": etag},
        )
        assert restore_response.status_code == 200
        assert restore_response.json()["data"]["exceptions"] == []
        etag = _etag(restore_response)

        update_payload = {**payload, "label": "Fruit du déjeuner", "active": False}
        update_response = await client.put(
            f"/v1/member-meal-routines/{created['uuid']}",
            json=update_payload,
            headers={"If-Match": etag},
        )
        assert update_response.status_code == 200
        assert update_response.json()["data"]["active"] is False
        etag = _etag(update_response)

        inactive_preview_response = await client.get(
            f"/v1/member-meal-routines/{created['uuid']}/preview",
            params={"date_from": "2026-01-05", "date_to": "2026-01-05"},
        )
        assert inactive_preview_response.json()["data"]["occurrences_count"] == 0

        conflict_response = await client.put(
            f"/v1/member-meal-routines/{created['uuid']}",
            json=payload,
            headers={"If-Match": 'W/"1"'},
        )
        assert conflict_response.status_code == 412

        delete_response = await client.delete(
            f"/v1/member-meal-routines/{created['uuid']}",
            headers={"If-Match": etag},
        )
        assert delete_response.status_code == 204

        missing_response = await client.get(f"/v1/member-meal-routines/{created['uuid']}")
        assert missing_response.status_code == 404
