import pytest
from pydantic import ValidationError

from adapters.input.schemas.meal_plan_schema import PreparationTaskUpdateSchema
from adapters.input.schemas.tenant_preferences_schema import (
    TenantPreferencesUpdateSchema,
    tenant_preferences_update_payload_to_domain,
)
from domain.models.tenant_preferences import MealSlotDefinition


def test_legacy_meal_slot_gets_a_deterministic_local_time():
    assert (
        MealSlotDefinition.model_validate(
            {
                "code": "dinner",
                "label": "Dîner",
                "position": 1,
            }
        ).local_time.isoformat()
        == "20:00:00"
    )


def test_preparation_minutes_defaults_and_bounds():
    slot = MealSlotDefinition(code="lunch", label="Déjeuner", position=0)
    assert slot.preparation_minutes == 90
    assert MealSlotDefinition(code="lunch", label="Déjeuner", position=0, preparation_minutes=0).preparation_minutes == 0
    for invalid in (-1, 1441):
        with pytest.raises(ValidationError, match="preparation_minutes"):
            MealSlotDefinition(code="lunch", label="Déjeuner", position=0, preparation_minutes=invalid)


def test_tenant_preferences_reject_invalid_iana_timezone():
    with pytest.raises(ValidationError, match="valid IANA timezone"):
        TenantPreferencesUpdateSchema(timezone="Paris")


def test_tenant_preferences_expose_explicit_localized_defaults():
    payload = TenantPreferencesUpdateSchema()
    domain = tenant_preferences_update_payload_to_domain(payload)

    assert payload.locale == "fr-FR"
    assert payload.unit_system == "metric"
    assert domain.locale == "fr-FR"
    assert domain.unit_system == "metric"


def test_tenant_preferences_reject_non_canonical_locale():
    with pytest.raises(ValidationError, match="locale"):
        TenantPreferencesUpdateSchema(locale="fr_fr")


def test_preparation_task_update_rejects_empty_or_ambiguous_payload():
    with pytest.raises(ValidationError, match="at least one"):
        PreparationTaskUpdateSchema()
    with pytest.raises(ValidationError, match="mutually exclusive"):
        PreparationTaskUpdateSchema(
            scheduled_at="2027-01-14T19:00:00Z",
            revert_to_calculated=True,
        )
