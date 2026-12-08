"""Tests unitaires pour `meal_planner.storage`."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from meal_planner.contracts import (
    Ingredient,
    MealConstraints,
    Recipe,
    RecipeBatch,
    RecurringItem,
    UserPreferences,
)
from meal_planner.storage import (
    DEFAULT_HISTORY_PATH,
    DEFAULT_PREFERENCES_PATH,
    JsonHistoryStore,
    JsonPreferencesStore,
)


def _make_recipe(title: str) -> Recipe:
    return Recipe(
        title=title,
        prep_minutes=20,
        servings=2,
        ingredients=[
            Ingredient(
                name="lentilles corail",
                quantity=200,
                unit="g",
                aisle="epicerie_salee",
            )
        ],
        steps=["Cuire les lentilles."],
    )


def _make_batch(generated_at: datetime, titles: list[str]) -> RecipeBatch:
    return RecipeBatch(
        generated_at=generated_at,
        constraints=MealConstraints(
            recipe_count=len(titles),
            servings=2,
            max_prep_minutes=30,
            month=11,
        ),
        recipes=[_make_recipe(title) for title in titles],
    )


def test_default_paths() -> None:
    assert JsonPreferencesStore().path == DEFAULT_PREFERENCES_PATH
    assert JsonHistoryStore().path == DEFAULT_HISTORY_PATH


def test_preferences_load_missing_returns_default(tmp_path: Path) -> None:
    store = JsonPreferencesStore(tmp_path / "missing" / "preferences.json")
    prefs = store.load()
    assert prefs == UserPreferences()


def test_preferences_save_and_load_roundtrip(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "preferences.json"
    store = JsonPreferencesStore(str(target))
    prefs = UserPreferences(
        default_servings=4,
        default_max_prep_minutes=45,
        dietary_notes=["sans arachides"],
        banned_ingredients=["coriandre"],
        banned_dishes=["endives au gratin"],
        favorite_dishes=["dahl de lentilles"],
        aisle_order=["fruits_legumes", "frais", "autre"],
    )

    store.save(prefs)
    loaded = store.load()

    assert loaded == prefs
    assert list(target.parent.iterdir()) == [target]


def test_preferences_atomic_write_cleans_temp_file_on_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "preferences.json"
    store = JsonPreferencesStore(target)
    initial = UserPreferences(default_servings=2)
    store.save(initial)

    def _fail_replace(src: Path | str, dst: Path | str) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr("meal_planner.storage.os.replace", _fail_replace)

    with pytest.raises(OSError, match="simulated replace failure"):
        store.save(UserPreferences(default_servings=6))

    assert store.load() == initial
    assert list(tmp_path.iterdir()) == [target]


def test_history_load_missing_returns_empty(tmp_path: Path) -> None:
    store = JsonHistoryStore(tmp_path / "history.json")
    history = store.load()
    assert history.entries == []
    assert store.recent_titles() == []


def test_history_append_batch_and_recent_titles_order_and_dedup(tmp_path: Path) -> None:
    target = tmp_path / "data" / "history.json"
    store = JsonHistoryStore(target)

    older = _make_batch(
        datetime(2026, 10, 1, 12, 0, tzinfo=UTC),
        ["Dahl de lentilles", "Quiche aux poireaux"],
    )
    newer = _make_batch(
        datetime(2026, 10, 15, 12, 0, tzinfo=UTC),
        ["Chili sin carne", "Dahl de lentilles", "Risotto aux champignons"],
    )
    middle = _make_batch(
        datetime(2026, 10, 8, 12, 0, tzinfo=UTC),
        ["Shakshuka", "Quiche aux poireaux"],
    )

    # Insertion volontairement hors ordre chronologique pour vérifier le tri par date.
    store.append_batch(older)
    store.append_batch(newer)
    store.append_batch(middle)

    history = store.load()
    assert len(history.entries) == 3
    assert list(target.parent.iterdir()) == [target]

    assert store.recent_titles(limit=15) == [
        "chili sin carne",
        "dahl de lentilles",
        "risotto aux champignons",
        "shakshuka",
        "quiche aux poireaux",
    ]
    assert store.recent_titles(limit=2) == [
        "chili sin carne",
        "dahl de lentilles",
    ]
    assert store.recent_titles(limit=0) == []


def test_history_atomic_write_cleans_temp_file_on_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "history.json"
    store = JsonHistoryStore(target)
    batch1 = _make_batch(datetime(2026, 11, 1, 10, 0, tzinfo=UTC), ["Soupe de potimarron"])
    store.append_batch(batch1)

    def _fail_replace(src: Path | str, dst: Path | str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("meal_planner.storage.os.replace", _fail_replace)

    batch2 = _make_batch(datetime(2026, 11, 8, 10, 0, tzinfo=UTC), ["Gratin dauphinois"])
    with pytest.raises(OSError, match="disk full"):
        store.append_batch(batch2)

    assert store.recent_titles() == ["soupe de potimarron"]
    assert list(tmp_path.iterdir()) == [target]


def test_preferences_loads_optional_profile_markdown_and_excludes_from_json(
    tmp_path: Path,
) -> None:
    prefs_path = tmp_path / "preferences.json"
    profile_path = tmp_path / "profile.md"
    profile_path.write_text("  - Matériel : four, mixeur\n  - Cuisine méditerranéenne  \n", encoding="utf-8")

    store = JsonPreferencesStore(prefs_path, profile_path=profile_path)
    store.save(UserPreferences(vegetarian=True, gluten_free=True, region="Suisse romande"))

    assert "profile_markdown" not in prefs_path.read_text(encoding="utf-8")

    loaded = store.load()
    assert loaded.vegetarian is True
    assert loaded.gluten_free is True
    assert loaded.region == "Suisse romande"
    assert loaded.profile_markdown == "- Matériel : four, mixeur\n  - Cuisine méditerranéenne"


def test_preferences_save_and_load_preserves_recurring_items(tmp_path: Path) -> None:
    target = tmp_path / "preferences.json"
    store = JsonPreferencesStore(target)
    prefs = UserPreferences(
        permanent_items=[
            RecurringItem(name="fromage blanc", quantity=1, unit="kg", aisle="frais"),
            RecurringItem(name="oeufs", quantity=6, unit="piece", aisle="frais"),
        ],
        occasional_items=[
            RecurringItem(name="dentifrice", quantity=1, unit="piece", aisle="hygiene_maison"),
            RecurringItem(name="huile d'olive", quantity=75, unit="cl", aisle="epicerie_salee"),
        ],
    )

    store.save(prefs)
    loaded = store.load()

    assert loaded == prefs
    assert list(tmp_path.iterdir()) == [target]


def test_preferences_load_legacy_json_without_recurring_items(tmp_path: Path) -> None:
    target = tmp_path / "preferences.json"
    legacy_payload = {
        "default_servings": 4,
        "default_max_prep_minutes": 35,
        "region": "France métropolitaine",
        "vegetarian": True,
        "gluten_free": False,
        "dietary_notes": ["bio"],
        "banned_ingredients": ["coriandre"],
        "banned_dishes": [],
        "favorite_dishes": ["dahl"],
        "aisle_order": ["fruits_legumes", "frais", "autre"],
    }
    target.write_text(json.dumps(legacy_payload, indent=2), encoding="utf-8")

    store = JsonPreferencesStore(target)
    loaded = store.load()

    assert loaded.default_servings == 4
    assert loaded.vegetarian is True
    assert loaded.banned_ingredients == ["coriandre"]
    assert loaded.permanent_items == []
    assert loaded.occasional_items == []
