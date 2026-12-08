"""Tests initiaux des contrats Pydantic de Meal Planner."""

from datetime import UTC, datetime
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from meal_planner.contracts import (
    AISLE_DISPLAY_LABELS,
    DEFAULT_AISLE_ORDER,
    Aisle,
    Ingredient,
    MealConstraints,
    Recipe,
    RecipeBatch,
    RecurringItem,
    ShoppingItem,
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


def test_hygiene_maison_aisle_contract_and_order() -> None:
    assert "hygiene_maison" in get_args(Aisle)
    assert AISLE_DISPLAY_LABELS["hygiene_maison"] == "Hygiène & Maison"
    assert DEFAULT_AISLE_ORDER.index("hygiene_maison") == DEFAULT_AISLE_ORDER.index("autre") - 1

    item = ShoppingItem(name="dentifrice", quantity=1, unit="piece", aisle="hygiene_maison")
    assert item.aisle == "hygiene_maison"


def test_recurring_item_defaults_normalization_validation_and_immutability() -> None:
    minimal = RecurringItem(name="  Dentifrice   Menthe  ")
    assert minimal.name == "dentifrice menthe"
    assert minimal.quantity == 1.0
    assert minimal.unit == "piece"
    assert minimal.aisle == "autre"

    full = RecurringItem(name="Fromage Blanc", quantity=1, unit="kg", aisle="frais")
    assert full.name == "fromage blanc"
    assert full.quantity == 1.0
    assert full.unit == "kg"
    assert full.aisle == "frais"

    with pytest.raises(ValidationError):
        RecurringItem(name="   ")

    with pytest.raises(ValidationError):
        RecurringItem.model_validate({"name": 123})

    with pytest.raises(ValidationError):
        RecurringItem(name="oeufs", quantity=0)

    with pytest.raises(ValidationError):
        RecurringItem(name="oeufs", quantity=-2)

    with pytest.raises(ValidationError):
        setattr(minimal, "name", "savon")


def test_user_preferences_recurring_items_backwards_compatibility_and_loading() -> None:
    legacy = UserPreferences.model_validate(
        {
            "default_servings": 3,
            "banned_ingredients": ["coriandre"],
        }
    )
    assert legacy.permanent_items == []
    assert legacy.occasional_items == []

    loaded = UserPreferences.model_validate(
        {
            "permanent_items": [
                {"name": "  Fromage Blanc ", "quantity": 1, "unit": "kg", "aisle": "frais"},
                {"name": "Oeufs", "quantity": 6, "unit": "piece", "aisle": "frais"},
            ],
            "occasional_items": [
                {"name": "Dentifrice", "aisle": "hygiene_maison"},
            ],
        }
    )
    assert loaded.permanent_items == [
        RecurringItem(name="fromage blanc", quantity=1.0, unit="kg", aisle="frais"),
        RecurringItem(name="oeufs", quantity=6.0, unit="piece", aisle="frais"),
    ]
    assert loaded.occasional_items == [
        RecurringItem(name="dentifrice", quantity=1.0, unit="piece", aisle="hygiene_maison"),
    ]
