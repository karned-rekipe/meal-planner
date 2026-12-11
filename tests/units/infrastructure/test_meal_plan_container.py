import pytest
from application.services.meal_plan_service import MealPlanService
from arclith.infrastructure.config import (
    AppConfig,
    AdaptersSettings,
    MongoDBSettings,
    DuckDBSettings,
)
from infrastructure.containers.meal_plan_container import build_meal_plan_service
from unittest.mock import MagicMock
from domain.models.enums import MemberRoutineSourceType, MemberType
from domain.models.household_member import HouseholdMember
from domain.models.member_meal_routine import MemberMealRoutine, MemberRoutineIngredient
from uuid6 import uuid7


def _arclith(config: AppConfig, logger):
    mock = MagicMock()
    mock.config = config
    mock.logger = logger
    return mock


def test_memory_creates_service(logger):
    arclith = _arclith(AppConfig(adapters = AdaptersSettings(repository = "memory")), logger)
    service, log = build_meal_plan_service(arclith)
    assert isinstance(service, MealPlanService)
    assert log is logger


def test_mongodb_creates_service(logger):
    config = AppConfig(adapters = AdaptersSettings(
        repository = "mongodb",
        mongodb = MongoDBSettings(uri = "mongodb://localhost:27017", db_name = "test"),
    ))
    service, log = build_meal_plan_service(_arclith(config, logger))
    assert isinstance(service, MealPlanService)


def test_duckdb_creates_service(logger, tmp_path):
    config = AppConfig(adapters = AdaptersSettings(
        repository = "duckdb",
        duckdb = DuckDBSettings(path = str(tmp_path) + "/"),
    ))
    service, log = build_meal_plan_service(_arclith(config, logger))
    assert isinstance(service, MealPlanService)


async def test_duckdb_persists_member_and_routine(logger, tmp_path):
    config = AppConfig(adapters=AdaptersSettings(
        repository="duckdb",
        duckdb=DuckDBSettings(path=str(tmp_path) + "/"),
    ))
    service, _ = build_meal_plan_service(_arclith(config, logger))
    member = await service.create_household_member(
        HouseholdMember(name="Alice", member_type=MemberType.RESIDENT, color="#4A90D9"),
    )

    routine = await service.create_member_meal_routine(
        MemberMealRoutine(
            member_id=member.uuid,
            label="Fruit",
            slot_code="lunch",
            source_type=MemberRoutineSourceType.INGREDIENTS,
            ingredients=[MemberRoutineIngredient(ingredient_uuid=uuid7(), quantity=1, unit="pièce")],
        ),
    )

    assert (await service.get_member_meal_routine(routine.uuid)).member_id == member.uuid


def test_mongodb_missing_config_raises(logger):
    mock = MagicMock()
    mock.config.adapters.repository = "mongodb"
    mock.config.adapters.mongodb = None
    mock.logger = logger
    with pytest.raises(RuntimeError, match = "MongoDB"):
        build_meal_plan_service(mock)


def test_duckdb_missing_config_raises(logger):
    mock = MagicMock()
    mock.config.adapters.repository = "duckdb"
    mock.config.adapters.duckdb = None
    mock.logger = logger
    with pytest.raises(RuntimeError, match = "DuckDB"):
        build_meal_plan_service(mock)
