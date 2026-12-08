"""Tests unitaires isolés pour l'agrégateur déterministe de courses."""

from datetime import UTC, datetime

from meal_planner.aggregator import (
    DeterministicShoppingAggregator,
    normalize_ingredient_name,
)
from meal_planner.contracts import (
    Ingredient,
    MealConstraints,
    Recipe,
    RecipeBatch,
    RecurringItem,
    ShoppingAggregator,
    ShoppingItem,
    UserPreferences,
)


def _make_recipe(title: str, ingredients: list[Ingredient]) -> Recipe:
    return Recipe(
        title=title,
        prep_minutes=20,
        servings=2,
        ingredients=ingredients,
        steps=["Mélanger et cuire."],
    )


def _make_batch(
    recipes: list[Recipe],
    *,
    leftovers: list[str] | None = None,
) -> RecipeBatch:
    return RecipeBatch(
        generated_at=datetime(2026, 11, 26, 12, 0, tzinfo=UTC),
        constraints=MealConstraints(
            recipe_count=len(recipes),
            month=11,
            leftovers=leftovers or [],
        ),
        recipes=recipes,
    )


def test_aggregator_implements_protocol() -> None:
    aggregator: ShoppingAggregator = DeterministicShoppingAggregator()
    assert isinstance(aggregator, DeterministicShoppingAggregator)


def test_normalize_ingredient_name_french_singular_plural() -> None:
    assert normalize_ingredient_name("  Tomates  ") == "tomate"
    assert normalize_ingredient_name("Oignons") == "oignon"
    assert normalize_ingredient_name("Poireaux") == "poireau"
    assert normalize_ingredient_name("Radis") == "radis"


def test_merges_identical_and_singular_plural_ingredients() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Soupe",
                [
                    Ingredient(name="  Tomate ", quantity=2, unit="piece", aisle="fruits_legumes"),
                    Ingredient(name="oignon", quantity=1, unit="piece", aisle="fruits_legumes"),
                    Ingredient(name="poireau", quantity=1, unit="piece", aisle="fruits_legumes"),
                ],
            ),
            _make_recipe(
                "Poêlée",
                [
                    Ingredient(name="tomates", quantity=3, unit="piece", aisle="fruits_legumes"),
                    Ingredient(name="Oignons", quantity=2, unit="piece", aisle="fruits_legumes"),
                    Ingredient(name="poireaux", quantity=2, unit="piece", aisle="fruits_legumes"),
                ],
            ),
        ]
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, UserPreferences())

    assert result.items == [
        ShoppingItem(name="oignon", quantity=3, unit="piece", aisle="fruits_legumes"),
        ShoppingItem(name="poireau", quantity=3, unit="piece", aisle="fruits_legumes"),
        ShoppingItem(name="tomate", quantity=5, unit="piece", aisle="fruits_legumes"),
    ]


def test_exact_mass_conversions_g_and_kg() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Plat 1",
                [
                    Ingredient(name="farine", quantity=500, unit="g", aisle="epicerie_salee"),
                    Ingredient(name="sucre", quantity=200, unit="g", aisle="epicerie_sucree"),
                ],
            ),
            _make_recipe(
                "Plat 2",
                [
                    Ingredient(name="farine", quantity=0.5, unit="kg", aisle="epicerie_salee"),
                    Ingredient(name="sucre", quantity=150, unit="g", aisle="epicerie_sucree"),
                ],
            ),
        ]
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, UserPreferences())

    assert result.items == [
        ShoppingItem(name="farine", quantity=1.0, unit="kg", aisle="epicerie_salee"),
        ShoppingItem(name="sucre", quantity=350.0, unit="g", aisle="epicerie_sucree"),
    ]


def test_exact_volume_conversions_ml_cl_l() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Recette A",
                [
                    Ingredient(name="lait", quantity=75, unit="cl", aisle="frais"),
                    Ingredient(name="crème", quantity=20, unit="cl", aisle="frais"),
                    Ingredient(name="huile d'olive", quantity=15, unit="ml", aisle="epicerie_salee"),
                ],
            ),
            _make_recipe(
                "Recette B",
                [
                    Ingredient(name="lait", quantity=250, unit="ml", aisle="frais"),
                    Ingredient(name="crème", quantity=50, unit="ml", aisle="frais"),
                    Ingredient(name="huile d'olive", quantity=10, unit="ml", aisle="epicerie_salee"),
                ],
            ),
        ]
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, UserPreferences())

    assert result.items == [
        ShoppingItem(name="crème", quantity=25.0, unit="cl", aisle="frais"),
        ShoppingItem(name="lait", quantity=1.0, unit="l", aisle="frais"),
        ShoppingItem(name="huile d'olive", quantity=25.0, unit="ml", aisle="epicerie_salee"),
    ]


def test_keeps_separate_items_for_incompatible_units() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Salade",
                [Ingredient(name="tomate", quantity=2, unit="piece", aisle="fruits_legumes")],
            ),
            _make_recipe(
                "Sauce",
                [Ingredient(name="tomates", quantity=400, unit="g", aisle="fruits_legumes")],
            ),
        ]
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, UserPreferences())

    assert len(result.items) == 2
    assert {(item.quantity, item.unit) for item in result.items} == {
        (2.0, "piece"),
        (400.0, "g"),
    }


def test_excludes_normalized_leftovers() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Poêlée",
                [
                    Ingredient(name="Poireaux", quantity=2, unit="piece", aisle="fruits_legumes"),
                    Ingredient(name="carotte", quantity=300, unit="g", aisle="fruits_legumes"),
                    Ingredient(name="riz", quantity=200, unit="g", aisle="epicerie_salee"),
                ],
            ),
        ],
        leftovers=["  poireau ", "CAROTTES"],
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, UserPreferences())

    assert result.items == [
        ShoppingItem(name="riz", quantity=200.0, unit="g", aisle="epicerie_salee"),
    ]


def test_sorts_by_custom_aisle_order_then_alphabetical() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Menu",
                [
                    Ingredient(name="courgette", quantity=2, unit="piece", aisle="fruits_legumes"),
                    Ingredient(name="aubergine", quantity=1, unit="piece", aisle="fruits_legumes"),
                    Ingredient(name="tofu", quantity=200, unit="g", aisle="frais"),
                    Ingredient(name="lentilles", quantity=250, unit="g", aisle="epicerie_salee"),
                    Ingredient(name="pain", quantity=1, unit="piece", aisle="boulangerie"),
                ],
            )
        ]
    )
    preferences = UserPreferences(
        aisle_order=["epicerie_salee", "frais", "fruits_legumes"]
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, preferences)

    assert [(item.aisle, item.name) for item in result.items] == [
        ("epicerie_salee", "lentilles"),
        ("frais", "tofu"),
        ("fruits_legumes", "aubergine"),
        ("fruits_legumes", "courgette"),
        ("boulangerie", "pain"),
    ]


def test_normalize_ingredient_name_ligatures_and_accents() -> None:
    assert normalize_ingredient_name("œufs") == "oeuf"
    assert normalize_ingredient_name("Oeufs") == "oeuf"
    assert normalize_ingredient_name("Œuf") == "oeuf"
    assert normalize_ingredient_name("cæsar") == "caesar"
    assert normalize_ingredient_name("Caesar") == "caesar"
    assert normalize_ingredient_name("Épinards") == "epinard"
    assert normalize_ingredient_name("epinards") == "epinard"
    assert normalize_ingredient_name("maïs") == "mais"
    assert normalize_ingredient_name("mais") == "mais"


def test_merges_ligatures_and_keeps_clean_display_name() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Omelette",
                [
                    Ingredient(name="oeufs", quantity=3, unit="piece", aisle="frais"),
                    Ingredient(name="sauce caesar", quantity=100, unit="ml", aisle="epicerie_salee"),
                ],
            ),
            _make_recipe(
                "Quiche",
                [
                    Ingredient(name="œufs", quantity=2, unit="piece", aisle="frais"),
                    Ingredient(name="sauce cæsar", quantity=50, unit="ml", aisle="epicerie_salee"),
                ],
            ),
        ]
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, UserPreferences())

    assert result.items == [
        ShoppingItem(name="œufs", quantity=5.0, unit="piece", aisle="frais"),
        ShoppingItem(name="sauce cæsar", quantity=15.0, unit="cl", aisle="epicerie_salee"),
    ]


def test_merges_accented_and_unaccented_ingredients_keeping_accents() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Poêlée",
                [
                    Ingredient(name="epinards", quantity=200, unit="g", aisle="fruits_legumes"),
                    Ingredient(name="mais", quantity=150, unit="g", aisle="epicerie_salee"),
                    Ingredient(name="creme fraiche", quantity=10, unit="cl", aisle="frais"),
                ],
            ),
            _make_recipe(
                "Salade",
                [
                    Ingredient(name="épinards", quantity=100, unit="g", aisle="fruits_legumes"),
                    Ingredient(name="maïs", quantity=100, unit="g", aisle="epicerie_salee"),
                    Ingredient(name="crème fraîche", quantity=15, unit="cl", aisle="frais"),
                ],
            ),
        ]
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, UserPreferences())

    assert result.items == [
        ShoppingItem(name="épinards", quantity=300.0, unit="g", aisle="fruits_legumes"),
        ShoppingItem(name="crème fraîche", quantity=25.0, unit="cl", aisle="frais"),
        ShoppingItem(name="maïs", quantity=250.0, unit="g", aisle="epicerie_salee"),
    ]


def test_excludes_leftovers_insensitive_to_ligatures_and_accents() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Quiche verte",
                [
                    Ingredient(name="œufs", quantity=4, unit="piece", aisle="frais"),
                    Ingredient(name="épinards", quantity=250, unit="g", aisle="fruits_legumes"),
                    Ingredient(name="mais", quantity=150, unit="g", aisle="epicerie_salee"),
                    Ingredient(name="tofu", quantity=200, unit="g", aisle="frais"),
                ],
            ),
        ],
        leftovers=["oeufs", "epinards", "maïs"],
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, UserPreferences())

    assert result.items == [
        ShoppingItem(name="tofu", quantity=200.0, unit="g", aisle="frais"),
    ]


def test_includes_permanent_items_automatically() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Dahl",
                [Ingredient(name="lentilles corail", quantity=200, unit="g", aisle="epicerie_salee")],
            )
        ]
    )
    preferences = UserPreferences(
        permanent_items=[
            RecurringItem(name="fromage blanc", quantity=1, unit="kg", aisle="frais"),
            RecurringItem(name="oeufs", quantity=6, unit="piece", aisle="frais"),
        ]
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, preferences)

    assert result.items == [
        ShoppingItem(name="fromage blanc", quantity=1.0, unit="kg", aisle="frais"),
        ShoppingItem(name="oeufs", quantity=6.0, unit="piece", aisle="frais"),
        ShoppingItem(name="lentilles corail", quantity=200.0, unit="g", aisle="epicerie_salee"),
    ]


def test_includes_extra_items_and_merges_with_recipes_piece_and_mass() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Quiche",
                [
                    Ingredient(name="œufs", quantity=4, unit="piece", aisle="frais"),
                    Ingredient(name="fromage blanc", quantity=500, unit="g", aisle="frais"),
                ],
            )
        ]
    )
    preferences = UserPreferences(
        permanent_items=[
            RecurringItem(name="oeufs", quantity=6, unit="piece", aisle="frais"),
            RecurringItem(name="fromage blanc", quantity=0.5, unit="kg", aisle="frais"),
        ]
    )
    extra_items = [
        RecurringItem(name="dentifrice", quantity=1, unit="piece", aisle="hygiene_maison"),
        RecurringItem(name="oeuf", quantity=2, unit="piece", aisle="frais"),
    ]

    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, preferences, extra_items=extra_items)

    assert result.items == [
        ShoppingItem(name="fromage blanc", quantity=1.0, unit="kg", aisle="frais"),
        ShoppingItem(name="œufs", quantity=12.0, unit="piece", aisle="frais"),
        ShoppingItem(name="dentifrice", quantity=1.0, unit="piece", aisle="hygiene_maison"),
    ]


def test_keeps_separate_lines_when_recurring_item_has_incompatible_dimension() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Salade",
                [Ingredient(name="tomates", quantity=400, unit="g", aisle="fruits_legumes")],
            )
        ]
    )
    preferences = UserPreferences(
        permanent_items=[
            RecurringItem(name="tomate", quantity=3, unit="piece", aisle="fruits_legumes"),
        ]
    )
    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, preferences)

    assert len(result.items) == 2
    assert {(item.quantity, item.unit) for item in result.items} == {
        (3.0, "piece"),
        (400.0, "g"),
    }


def test_does_not_filter_permanent_or_extra_items_with_leftovers() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Omelette",
                [
                    Ingredient(name="œufs", quantity=4, unit="piece", aisle="frais"),
                    Ingredient(name="huile d'olive", quantity=2, unit="cas", aisle="epicerie_salee"),
                    Ingredient(name="tofu", quantity=200, unit="g", aisle="frais"),
                ],
            )
        ],
        leftovers=["oeufs", "huile d'olive"],
    )
    preferences = UserPreferences(
        permanent_items=[
            RecurringItem(name="oeufs", quantity=6, unit="piece", aisle="frais"),
        ]
    )
    extra_items = [
        RecurringItem(name="huile d'olive", quantity=1, unit="l", aisle="epicerie_salee"),
    ]

    aggregator = DeterministicShoppingAggregator()
    result = aggregator.build_shopping_list(batch, preferences, extra_items=extra_items)

    # Les 4 œufs de la recette sont filtrés par leftovers, mais les 6 œufs permanents et
    # l'huile d'olive occasionnelle restent intégralement conservés.
    assert result.items == [
        ShoppingItem(name="oeufs", quantity=6.0, unit="piece", aisle="frais"),
        ShoppingItem(name="tofu", quantity=200.0, unit="g", aisle="frais"),
        ShoppingItem(name="huile d'olive", quantity=1.0, unit="l", aisle="epicerie_salee"),
    ]


def test_sorts_hygiene_maison_before_autre_and_respects_custom_order() -> None:
    batch = _make_batch(
        [
            _make_recipe(
                "Plat simple",
                [
                    Ingredient(name="produit divers", quantity=1, unit="piece", aisle="autre"),
                    Ingredient(name="eau pétillante", quantity=1, unit="l", aisle="boissons"),
                ],
            )
        ]
    )
    extra_items = [
        RecurringItem(name="savon", quantity=1, unit="piece", aisle="hygiene_maison"),
        RecurringItem(name="dentifrice", quantity=1, unit="piece", aisle="hygiene_maison"),
    ]

    aggregator = DeterministicShoppingAggregator()
    default_result = aggregator.build_shopping_list(
        batch,
        UserPreferences(),
        extra_items=extra_items,
    )
    assert [(item.aisle, item.name) for item in default_result.items] == [
        ("boissons", "eau pétillante"),
        ("hygiene_maison", "dentifrice"),
        ("hygiene_maison", "savon"),
        ("autre", "produit divers"),
    ]

    custom_result = aggregator.build_shopping_list(
        batch,
        UserPreferences(aisle_order=["hygiene_maison", "boissons", "autre"]),
        extra_items=extra_items,
    )
    assert [(item.aisle, item.name) for item in custom_result.items] == [
        ("hygiene_maison", "dentifrice"),
        ("hygiene_maison", "savon"),
        ("boissons", "eau pétillante"),
        ("autre", "produit divers"),
    ]
