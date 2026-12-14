import pytest
from pydantic import ValidationError

from adapters.input.schemas.meal_plan_schema import PreparationTaskUpdateSchema
from adapters.input.schemas.tenant_preferences_schema import TenantPreferencesUpdateSchema
from domain.models.tenant_preferences import MealSlotDefinition


def test_legacy_meal_slot_gets_a_deterministic_local_time():
    assert MealSlotDefinition.model_validate({
        "code": "dinner",
        "label": "Dîner",
        "position": 1,
    }).local_time.isoformat() == "20:00:00"


def test_tenant_preferences_reject_invalid_iana_timezone():
    with pytest.raises(ValidationError, match="valid IANA timezone"):
        TenantPreferencesUpdateSchema(timezone="Paris")


def test_preparation_task_update_rejects_empty_or_ambiguous_payload():
    with pytest.raises(ValidationError, match="at least one"):
        PreparationTaskUpdateSchema()
    with pytest.raises(ValidationError, match="mutually exclusive"):
        PreparationTaskUpdateSchema(
            scheduled_at="2027-01-14T19:00:00Z",
            revert_to_calculated=True,
        )
