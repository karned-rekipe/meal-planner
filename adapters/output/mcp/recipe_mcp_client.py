from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any
from uuid import UUID

import fastmcp
from fastmcp.client.transports import StreamableHttpTransport
from pydantic import BaseModel

from application.security.caller_identity import downstream_headers
from domain.exceptions import IngredientNotFound, RecipeNotEligible, RecipeNotFound
from domain.models.ingredient_snapshot import IngredientSnapshot
from domain.models.recipe_snapshot import (
    RecipePreparationConstraintSnapshot,
    RecipeSnapshot,
    RecipeSnapshotIngredient,
)
from domain.ports.output.recipe_client import RecipeClient


class RecipeMCPClient(RecipeClient):
    """Read Recipe through MCP while preserving the authenticated caller."""

    def __init__(self, mcp_url: str, timeout_seconds: float = 8.0) -> None:
        self._mcp_url = mcp_url
        self._timeout_seconds = timeout_seconds

    async def get_recipe_snapshot(self, recipe_uuid: UUID) -> RecipeSnapshot:
        recipe = await self._get_recipe_payload(recipe_uuid)
        status = recipe.get("status")
        ingredients = recipe.get("ingredients") or []
        if status != "active" or not ingredients:
            raise RecipeNotEligible(
                f"Recipe {recipe_uuid} is not meal-planner eligible"
            )
        description = recipe.get("description")
        short_description = (
            description[:200] if isinstance(description, str) and description else None
        )
        return RecipeSnapshot(
            recipe_uuid=recipe_uuid,
            title=str(recipe.get("name") or ""),
            short_description=short_description,
            servings_default=int(recipe.get("servings") or 1),
            total_duration_min=self._calculate_total_duration(recipe),
            ingredients=[self._ingredient_to_snapshot(item) for item in ingredients],
            snapshot_taken_at=datetime.now(timezone.utc),
            recipe_version=(
                int(recipe["version"]) if recipe.get("version") is not None else None
            ),
            preparation_constraints=self._preparation_constraints(recipe),
        )

    async def get_recipe_status(self, recipe_uuid: UUID) -> dict[str, str | int | None]:
        recipe = await self._get_recipe_payload(recipe_uuid)
        version = recipe.get("version")
        return {
            "status": str(recipe.get("status") or "unknown"),
            "version": int(version) if version is not None else None,
        }

    async def get_ingredient_snapshot(
        self, ingredient_uuid: UUID
    ) -> IngredientSnapshot:
        ingredient = await self._call("get_ingredient", {"uuid": str(ingredient_uuid)})
        if not isinstance(ingredient, dict):
            raise IngredientNotFound(f"Ingredient {ingredient_uuid} not found")
        return IngredientSnapshot(
            ingredient_uuid=ingredient_uuid,
            name=str(ingredient.get("name") or ""),
            unit=ingredient.get("unit"),
        )

    async def list_eligible_recipes(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
        search: str | None = None,
    ) -> tuple[list[dict], int]:
        data = await self._call(
            "list_recipes",
            {
                "name": search,
                "meal_planner_eligible": True,
                "status": "active",
                "offset": (page - 1) * page_size,
                "limit": page_size,
                "paginated": True,
            },
        )
        if not isinstance(data, dict):
            raise RuntimeError("Recipe returned an invalid paginated response")
        raw_items = data.get("items")
        total = data.get("total")
        if not isinstance(raw_items, list) or not isinstance(total, int):
            raise RuntimeError("Recipe returned an invalid paginated response")
        return [item for item in raw_items if isinstance(item, dict)], total

    async def _get_recipe_payload(self, recipe_uuid: UUID) -> dict[str, Any]:
        recipe = await self._call("get_recipe", {"uuid": str(recipe_uuid)})
        if not isinstance(recipe, dict):
            raise RecipeNotFound(f"Recipe {recipe_uuid} not found")
        return recipe

    async def _call(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        transport = StreamableHttpTransport(
            self._mcp_url,
            headers=downstream_headers(),
        )
        async with fastmcp.Client(transport, timeout=self._timeout_seconds) as client:
            result = await client.call_tool(
                tool_name,
                arguments,
                timeout=self._timeout_seconds,
            )
        return _result_data(result)

    @staticmethod
    def _ingredient_to_snapshot(item: dict[str, Any]) -> RecipeSnapshotIngredient:
        raw_quantity = item.get("quantity")
        raw_unit = item.get("unit")
        rayon = item.get("rayon")
        group = item.get("group")
        return RecipeSnapshotIngredient(
            ingredient_uuid=UUID(str(item["ingredient_uuid"])),
            name=str(item.get("name") or ""),
            quantity=float(raw_quantity) if raw_quantity is not None else None,
            unit=str(raw_unit).strip() or None if raw_unit is not None else None,
            season_months=item.get("season_months") or [],
            green_score=item.get("green_score"),
            rayon=rayon.get("name") if isinstance(rayon, dict) else item.get("rayon"),
            group=group.get("name") if isinstance(group, dict) else item.get("group"),
            supplier_uuid=(
                UUID(str(item["main_supplier_uuid"]))
                if item.get("main_supplier_uuid")
                else None
            ),
        )

    @staticmethod
    def _calculate_total_duration(recipe: dict[str, Any]) -> int | None:
        total = sum(
            int(step[key])
            for step in recipe.get("steps") or []
            for key in ("preparation_time", "cooking_time", "rest_time")
            if step.get(key) is not None
        )
        return total or None

    @staticmethod
    def _preparation_constraints(
        recipe: dict[str, Any],
    ) -> list[RecipePreparationConstraintSnapshot]:
        result: list[RecipePreparationConstraintSnapshot] = []
        previous_legacy_key: str | None = None
        for step in sorted(
            recipe.get("steps") or [], key=lambda item: int(item.get("rank") or 0)
        ):
            raw_step_uuid = step.get("uuid")
            step_uuid = UUID(str(raw_step_uuid)) if raw_step_uuid else None
            step_rank = int(step.get("rank") or 1)
            explicit = step.get("timing_constraints") or []
            if explicit:
                result.extend(_explicit_constraints(explicit, step_uuid, step_rank))
                continue
            legacy, previous_legacy_key = _legacy_constraints(
                step, step_uuid, step_rank, previous_legacy_key
            )
            result.extend(legacy)
        return result


def _explicit_constraints(
    constraints: list[dict[str, Any]],
    step_uuid: UUID | None,
    step_rank: int,
) -> list[RecipePreparationConstraintSnapshot]:
    return [
        RecipePreparationConstraintSnapshot(
            **constraint,
            source_step_uuid=step_uuid,
            source_step_rank=step_rank,
            source="explicit",
        )
        for constraint in constraints
    ]


def _legacy_constraints(
    step: dict[str, Any],
    step_uuid: UUID | None,
    step_rank: int,
    previous_key: str | None,
) -> tuple[list[RecipePreparationConstraintSnapshot], str | None]:
    step_name = step.get("name") or f"étape {step_rank}"
    definitions = (
        ("preparation_time", "active", "active", f"Préparer — {step_name}"),
        ("cooking_time", "cooking", "passive", f"Lancer la cuisson — {step_name}"),
        ("rest_time", "resting", "passive", f"Laisser reposer — {step_name}"),
    )
    result: list[RecipePreparationConstraintSnapshot] = []
    step_token = str(step_uuid or f"rank-{step_rank}")
    for field_name, kind, duration_type, label in definitions:
        duration = step.get(field_name)
        if duration is None or int(duration) <= 0:
            continue
        key = f"step:{step_token}:{field_name}"
        result.append(
            RecipePreparationConstraintSnapshot(
                key=key,
                label=label,
                kind=kind,
                duration_type=duration_type,
                duration_minutes=int(duration),
                depends_on=[previous_key] if previous_key else [],
                source_step_uuid=step_uuid,
                source_step_rank=step_rank,
                source="legacy_duration",
            )
        )
        previous_key = key
    return result, previous_key


def _result_data(result: Any) -> Any:
    if result.structured_content:
        payload = result.structured_content.get("result", result.structured_content)
        return _plain_data(payload)
    if result.data is not None:
        return _plain_data(result.data)
    for block in result.content:
        text = getattr(block, "text", None)
        if text:
            return json.loads(text)
    return None


def _plain_data(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return _plain_data(value.model_dump(mode="json"))
    if isinstance(value, dict):
        return {key: _plain_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_data(item) for item in value]
    return value
