"""Tests initiaux des contrats Pydantic de Meal Planner."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from meal_planner.contracts import (
    DEFAULT_AISLE_ORDER,
    Ingredient,
    MealConstraints,
    Recipe,
    RecipeBatch,
    UserPreferences,
)


def test_user_preferences_normalizes_and_deduplicates_lists() -> None:
    prefs = UserPreferences(
        banned_ingredients=["  Coriandre ", "ENDIVES", "coriandre", ""],
        banned_dishes=["Choucroute ", "choucroute"],
    )

    assert prefs.banned_ingredients == ["coriandre", "endives"]
    assert prefs.banned_dishes == ["choucroute"]
    assert prefs.aisle_order == list(DEFAULT_AISLE_ORDER)


def test_recipe_requires_valid_fields_and_normalizes_ingredients() -> None:
    recipe = Recipe(
        title="  Dahl de lentilles corail  ",
        prep_minutes=20,
        servings=2,
        ingredients=[
            Ingredient(name=" Lentilles Corail ", quantity=200, unit="g", aisle="epicerie_salee"),
        ],
        steps=["  Faire revenir l'oignon.  ", "Cuire 15 min."],
        protein_sources=["Lentilles corail", "lentilles corail"],
        source_url="  https://example.com/dahl  ",
    )

    assert recipe.title == "Dahl de lentilles corail"
    assert recipe.ingredients[0].name == "lentilles corail"
    assert recipe.steps == ["Faire revenir l'oignon.", "Cuire 15 min."]
    assert recipe.protein_sources == ["lentilles corail"]
    assert recipe.source_url == "https://example.com/dahl"


def test_recipe_batch_rejects_empty_recipes_and_invalid_month() -> None:
    with pytest.raises(ValidationError):
        MealConstraints(month=13)

    with pytest.raises(ValidationError):
        RecipeBatch(
            generated_at=datetime.now(UTC),
            constraints=MealConstraints(month=11),
            recipes=[],
        )


@pytest.mark.parametrize("invalid_profile", [123, 45.6, True, ["ligne 1"], {"a": "b"}])
def test_user_preferences_rejects_non_str_profile_markdown_with_validation_error(
    invalid_profile: Any,
) -> None:
    with pytest.raises(ValidationError):
        UserPreferences(profile_markdown=invalid_profile)


def test_user_preferences_normalizes_profile_markdown() -> None:
    assert UserPreferences(profile_markdown="  Mon profil culinaire  ").profile_markdown == (
        "Mon profil culinaire"
    )
    assert UserPreferences.model_validate({"profile_markdown": None}).profile_markdown == ""
