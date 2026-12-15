from types import SimpleNamespace
from uuid import UUID

import pytest
from uuid6 import uuid7

from adapters.output.mcp.recipe_mcp_client import RecipeMCPClient
from application.security.caller_identity import (
    CallerIdentity,
    reset_current_caller_identity,
    set_current_caller_identity,
)
from domain.exceptions import IngredientNotFound, RecipeNotEligible, RecipeNotFound


def _install_client(monkeypatch, responder, captured: list[dict] | None = None) -> None:
    class Client:
        def __init__(self, transport, *, timeout):
            if captured is not None:
                captured.append(
                    {
                        "url": transport.url,
                        "headers": transport.headers,
                        "timeout": timeout,
                    }
                )

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def call_tool(self, name, arguments, *, timeout):
            if captured is not None:
                captured[-1].update({"name": name, "arguments": arguments})
            payload = responder(name, arguments)
            return SimpleNamespace(
                structured_content={"result": payload},
                data=None,
                content=[],
            )

    monkeypatch.setattr(
        "adapters.output.mcp.recipe_mcp_client.fastmcp.Client",
        Client,
    )


async def test_recipe_client_hydrates_snapshots_and_forwards_caller(monkeypatch):
    recipe_uuid = uuid7()
    ingredient_uuid = uuid7()
    supplier_uuid = uuid7()
    recipe = {
        "uuid": str(recipe_uuid),
        "name": "Soupe de saison",
        "description": "A" * 240,
        "servings": 4,
        "status": "active",
        "version": 7,
        "steps": [
            {"preparation_time": 10, "cooking_time": 20, "rest_time": None},
            {"preparation_time": 5, "cooking_time": None, "rest_time": 2},
        ],
        "ingredients": [
            {
                "ingredient_uuid": str(ingredient_uuid),
                "name": "Carotte",
                "quantity": 3,
                "unit": "pièce",
                "season_months": [1, 12],
                "green_score": 92,
                "rayon": {"name": "Fruits et légumes"},
                "group": "Légumes",
                "main_supplier_uuid": str(supplier_uuid),
            }
        ],
    }

    def responder(name, arguments):
        if name == "get_recipe":
            return recipe
        if name == "get_ingredient":
            return {"name": "Carotte", "unit": "kg"}
        if name == "list_recipes":
            assert arguments["meal_planner_eligible"] is True
            assert arguments["status"] == "active"
            assert arguments["name"] == "soupe"
            assert arguments["offset"] == 0
            assert arguments["limit"] == 10
            assert arguments["paginated"] is True
            return {"items": [recipe], "total": 1, "offset": 0, "limit": 10}
        raise AssertionError(name)

    captured: list[dict] = []
    _install_client(monkeypatch, responder, captured)
    caller_token = set_current_caller_identity(
        CallerIdentity(
            authorization="Bearer caller-token",
            tenant_id="fc880718-cfc4-57e4-b7c5-2ceaad4199af",
            request_id="request-1",
        )
    )
    try:
        client = RecipeMCPClient("http://recipe:8001/mcp")
        snapshot = await client.get_recipe_snapshot(recipe_uuid)
        status = await client.get_recipe_status(recipe_uuid)
        ingredient = await client.get_ingredient_snapshot(ingredient_uuid)
        recipes, total = await client.list_eligible_recipes(
            page=1, page_size=10, search="soupe"
        )
    finally:
        reset_current_caller_identity(caller_token)

    assert snapshot.title == "Soupe de saison"
    assert snapshot.short_description == "A" * 200
    assert snapshot.total_duration_min == 37
    assert snapshot.recipe_version == 7
    assert snapshot.ingredients[0].season_months == [1, 12]
    assert snapshot.ingredients[0].supplier_uuid == supplier_uuid
    assert status == {"status": "active", "version": 7}
    assert ingredient.name == "Carotte"
    assert recipes == [recipe]
    assert total == 1
    assert all(
        item["headers"]
        == {
            "Authorization": "Bearer caller-token",
            "X-Rekipe-Tenant-Id": "fc880718-cfc4-57e4-b7c5-2ceaad4199af",
            "X-Request-Id": "request-1",
        }
        for item in captured
    )


async def test_recipe_client_requests_a_bounded_second_page(monkeypatch):
    captured: list[dict] = []

    def responder(name, arguments):
        assert name == "list_recipes"
        return {"items": [{"name": "Recette 26"}], "total": 63}

    _install_client(monkeypatch, responder, captured)
    monkeypatch.setattr(
        "adapters.output.mcp.recipe_mcp_client.downstream_headers", lambda: {}
    )

    items, total = await RecipeMCPClient(
        "http://recipe:8001/mcp"
    ).list_eligible_recipes(page=2, page_size=25)

    assert items == [{"name": "Recette 26"}]
    assert total == 63
    assert captured[0]["arguments"]["offset"] == 25
    assert captured[0]["arguments"]["limit"] == 25
    assert captured[0]["arguments"]["paginated"] is True


@pytest.mark.parametrize(
    ("status", "ingredients"),
    [("draft", [{"ingredient_uuid": str(uuid7())}]), ("active", [])],
)
async def test_recipe_snapshot_rejects_ineligible_recipes(
    monkeypatch, status, ingredients
):
    _install_client(
        monkeypatch,
        lambda _name, _arguments: {"status": status, "ingredients": ingredients},
    )
    monkeypatch.setattr(
        "adapters.output.mcp.recipe_mcp_client.downstream_headers", lambda: {}
    )
    with pytest.raises(RecipeNotEligible):
        await RecipeMCPClient("http://recipe:8001/mcp").get_recipe_snapshot(uuid7())


@pytest.mark.parametrize("kind", ["recipe", "ingredient"])
async def test_recipe_client_classifies_missing_payloads(monkeypatch, kind):
    _install_client(monkeypatch, lambda _name, _arguments: None)
    monkeypatch.setattr(
        "adapters.output.mcp.recipe_mcp_client.downstream_headers", lambda: {}
    )
    client = RecipeMCPClient("http://recipe:8001/mcp")
    if kind == "recipe":
        with pytest.raises(RecipeNotFound):
            await client.get_recipe_status(uuid7())
    else:
        with pytest.raises(IngredientNotFound):
            await client.get_ingredient_snapshot(uuid7())


def test_ingredient_snapshot_supports_flat_catalog_fields():
    ingredient_uuid = uuid7()
    snapshot = RecipeMCPClient._ingredient_to_snapshot(
        {
            "ingredient_uuid": str(ingredient_uuid),
            "name": "Farine",
            "quantity": None,
            "unit": None,
            "rayon": "Épicerie",
            "group": "Céréales",
        }
    )
    assert snapshot.ingredient_uuid == UUID(str(ingredient_uuid))
    assert snapshot.quantity is None
    assert snapshot.rayon == "Épicerie"
    assert snapshot.supplier_uuid is None


def test_preparation_constraints_prefer_explicit_contract_and_mark_legacy_fallback():
    step_uuid = uuid7()
    constraints = RecipeMCPClient._preparation_constraints(
        {
            "steps": [
                {
                    "uuid": str(step_uuid),
                    "name": "Mariner",
                    "rank": 1,
                    "preparation_time": 30,
                    "timing_constraints": [
                        {
                            "key": "marinade",
                            "label": "Mettre à mariner",
                            "kind": "marinating",
                            "duration_type": "passive",
                            "duration_minutes": 1440,
                            "depends_on": [],
                            "reminder_lead_minutes": 240,
                            "scales_with_servings": False,
                        }
                    ],
                },
                {"name": "Cuire", "rank": 2, "cooking_time": 240},
            ]
        }
    )
    assert [(item.key, item.source) for item in constraints] == [
        ("marinade", "explicit"),
        ("step:rank-2:cooking_time", "legacy_duration"),
    ]
    assert constraints[0].source_step_uuid == step_uuid
    assert constraints[1].duration_minutes == 240
