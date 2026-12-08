"""Tests unitaires pour le lanceur CLI scripts/run.py."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from meal_planner.contracts import (
    Ingredient,
    MealConstraints,
    NutritionSummary,
    Recipe,
    RecipeBatch,
    RecurringItem,
    ShoppingItem,
    ShoppingList,
    UserPreferences,
)
from meal_planner.notifier import NotificationError
from meal_planner.storage import JsonHistoryStore, JsonPreferencesStore
from scripts import run as cli_run


class _FakePlanner:
    """Planificateur factice pour tester le CLI sans appel réseau."""

    def __init__(self) -> None:
        self.last_constraints: MealConstraints | None = None
        self.last_preferences: UserPreferences | None = None

    def generate(
        self,
        constraints: MealConstraints,
        preferences: UserPreferences,
        *,
        recent_titles: list[str] | None = None,
    ) -> RecipeBatch:
        self.last_constraints = constraints
        self.last_preferences = preferences
        return RecipeBatch(
            generated_at=datetime.now(UTC),
            constraints=constraints,
            recipes=[
                Recipe(
                    title="Dahl de lentilles corail",
                    prep_minutes=20,
                    servings=constraints.servings,
                    ingredients=[
                        Ingredient(
                            name="lentilles corail",
                            quantity=200,
                            unit="g",
                            aisle="epicerie_salee",
                        )
                    ],
                    steps=["Cuire les lentilles."],
                    protein_sources=["lentilles"],
                )
            ],
        )


def test_load_env_file_reads_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text('GEMINI_API_KEY="secret-key-123"\n', encoding="utf-8")

    loaded = cli_run.load_env_file(env_path)
    assert loaded["GEMINI_API_KEY"] == "secret-key-123"


def test_main_loads_api_key_from_env_file_and_runs_dry_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    env_path = tmp_path / ".env"
    env_path.write_text('GEMINI_API_KEY="file-gemini-key"\n', encoding="utf-8")
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    prefs_store.save(UserPreferences(vegetarian=True, gluten_free=True))
    history_store = JsonHistoryStore(tmp_path / "history.json")
    fake_planner = _FakePlanner()

    exit_code = cli_run.main(
        ["--dry-run", "--count", "2", "--use", "courgettes"],
        env_path=env_path,
        prefs_store=prefs_store,
        history_store=history_store,
        planner=fake_planner,  # type: ignore[arg-type]
    )

    assert exit_code == 0
    assert fake_planner.last_constraints is not None
    assert fake_planner.last_constraints.recipe_count == 2
    assert fake_planner.last_constraints.leftovers == ["courgettes"]
    assert fake_planner.last_constraints.vegetarian is True
    assert fake_planner.last_constraints.gluten_free is True

    stdout = capsys.readouterr().out
    assert "Dahl de lentilles corail" in stdout
    assert "Liste de courses" in stdout
    assert "file-gemini-key" not in stdout
    assert history_store.recent_titles() == ["dahl de lentilles corail"]


def test_main_fails_without_prompting_when_api_key_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    env_path = tmp_path / ".env"

    exit_code = cli_run.main(
        ["--dry-run"],
        env_path=env_path,
        prefs_store=JsonPreferencesStore(tmp_path / "preferences.json"),
        history_store=JsonHistoryStore(tmp_path / "history.json"),
    )

    assert exit_code == 1
    assert "GEMINI_API_KEY" in capsys.readouterr().err


def test_main_updates_preferences_with_ban_and_like(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    env_path = tmp_path / ".env"
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_store = JsonHistoryStore(tmp_path / "history.json")
    fake_planner = _FakePlanner()

    exit_code = cli_run.main(
        ["--non-interactive", "--dry-run", "--ban", "coriandre", "--like", "gratin"],
        env_path=env_path,
        prefs_store=prefs_store,
        history_store=history_store,
        planner=fake_planner,  # type: ignore[arg-type]
    )

    assert exit_code == 0
    saved_prefs = prefs_store.load()
    assert "coriandre" in saved_prefs.banned_ingredients
    assert "gratin" in saved_prefs.favorite_dishes


def test_main_ban_and_like_normalize_deduplicate_and_preserve_profile_markdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    env_path = tmp_path / ".env"
    prefs_path = tmp_path / "preferences.json"
    profile_path = tmp_path / "profile.md"
    profile_path.write_text("# Profil\nCuisine simple", encoding="utf-8")

    prefs_store = JsonPreferencesStore(prefs_path, profile_path=profile_path)
    prefs_store.save(
        UserPreferences(
            banned_ingredients=["coriandre"],
            banned_dishes=["coriandre"],
            favorite_dishes=["gratin"],
        )
    )
    history_store = JsonHistoryStore(tmp_path / "history.json")
    fake_planner = _FakePlanner()

    exit_code = cli_run.main(
        [
            "--non-interactive",
            "--dry-run",
            "--ban",
            "  Coriandre  ,  Poivron  ",
            "--ban",
            "POIVRON",
            "--like",
            "  Gratin , Dahl  de  lentilles ",
        ],
        env_path=env_path,
        prefs_store=prefs_store,
        history_store=history_store,
        planner=fake_planner,  # type: ignore[arg-type]
    )

    assert exit_code == 0
    assert fake_planner.last_preferences is not None
    assert fake_planner.last_preferences.profile_markdown == "# Profil\nCuisine simple"

    saved_prefs = prefs_store.load()
    assert saved_prefs.banned_ingredients == ["coriandre", "poivron"]
    assert saved_prefs.banned_dishes == ["coriandre", "poivron"]
    assert saved_prefs.favorite_dishes == ["gratin", "dahl de lentilles"]
    assert "profile_markdown" not in prefs_path.read_text(encoding="utf-8")


class _FailingNotifier:
    """Notifieur factice qui lève NotificationError lors de l'envoi."""

    def send_recipes(self, batch: RecipeBatch) -> None:
        raise NotificationError("Erreur réseau Telegram: timeout")

    def send_shopping_list(self, shopping_list: ShoppingList) -> None:
        raise AssertionError("Ne doit pas être appelé après un échec de send_recipes")

    def send_nutrition_summary(self, summary: NutritionSummary) -> None:
        return None


def test_main_handles_notification_error_without_persisting_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    env_path = tmp_path / ".env"
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_store = JsonHistoryStore(tmp_path / "history.json")
    fake_planner = _FakePlanner()

    exit_code = cli_run.main(
        ["--non-interactive"],
        env_path=env_path,
        prefs_store=prefs_store,
        history_store=history_store,
        planner=fake_planner,  # type: ignore[arg-type]
        notifier=_FailingNotifier(),
    )

    assert exit_code == 1
    assert "Erreur réseau Telegram: timeout" in capsys.readouterr().err
    assert history_store.recent_titles() == []


def test_main_missing_telegram_credentials_does_not_persist_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    env_path = tmp_path / ".env"
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_store = JsonHistoryStore(tmp_path / "history.json")
    fake_planner = _FakePlanner()

    exit_code = cli_run.main(
        ["--non-interactive"],
        env_path=env_path,
        prefs_store=prefs_store,
        history_store=history_store,
        planner=fake_planner,  # type: ignore[arg-type]
    )

    assert exit_code == 1
    assert "TELEGRAM_BOT_TOKEN" in capsys.readouterr().err
    assert fake_planner.last_constraints is None
    assert history_store.recent_titles() == []


def _make_recipe(
    title: str,
    *,
    prep_minutes: int = 20,
    servings: int = 2,
    ingredients: list[Ingredient] | None = None,
) -> Recipe:
    return Recipe(
        title=title,
        prep_minutes=prep_minutes,
        servings=servings,
        ingredients=ingredients
        or [
            Ingredient(
                name="lentilles corail",
                quantity=200,
                unit="g",
                aisle="epicerie_salee",
            )
        ],
        steps=["Cuire les ingrédients."],
        protein_sources=["lentilles"],
    )


class _ScriptedPlanner:
    """Planificateur factice retournant des lots successifs et enregistrant chaque appel."""

    def __init__(self, batches: list[list[Recipe]]) -> None:
        self._batches = list(batches)
        self.calls: list[tuple[MealConstraints, UserPreferences, list[str] | None]] = []

    def generate(
        self,
        constraints: MealConstraints,
        preferences: UserPreferences,
        *,
        recent_titles: list[str] | None = None,
    ) -> RecipeBatch:
        self.calls.append(
            (constraints, preferences, list(recent_titles) if recent_titles is not None else None)
        )
        assert self._batches, "Aucun lot factice restant pour generate()"
        recipes = self._batches.pop(0)
        return RecipeBatch(
            generated_at=datetime.now(UTC),
            constraints=constraints,
            recipes=recipes,
        )


class _RecordingNotifier:
    """Notifieur factice enregistrant les lots et listes de courses envoyés."""

    def __init__(self) -> None:
        self.batches: list[RecipeBatch] = []
        self.shopping_lists: list[ShoppingList] = []

    def send_recipes(self, batch: RecipeBatch) -> None:
        self.batches.append(batch)

    def send_shopping_list(self, shopping_list: ShoppingList) -> None:
        self.shopping_lists.append(shopping_list)

    def send_nutrition_summary(self, summary: NutritionSummary) -> None:
        return None


def _make_input_fn(answers: list[str]) -> Callable[[str], str]:
    """Retourne un input_fn déterministe qui consomme les réponses fournies."""
    iterator = iter(answers)

    def _input(_prompt: str) -> str:
        return next(iterator)

    return _input


def test_interactive_accepts_recipes_with_enter_and_o(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    monkeypatch.setattr(cli_run.sys.stdin, "isatty", lambda: True)
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_store = JsonHistoryStore(tmp_path / "history.json")
    planner = _ScriptedPlanner(
        [
            [
                _make_recipe("Curry de pois chiches"),
                _make_recipe("Gratin de courgettes"),
                _make_recipe("Risotto aux champignons"),
            ]
        ]
    )
    notifier = _RecordingNotifier()

    exit_code = cli_run.main(
        ["--count", "2", "--servings", "2", "--max-prep", "30", "--use", ""],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,
        notifier=notifier,
        input_fn=_make_input_fn(["", "o", ""]),
    )

    assert exit_code == 0
    assert len(planner.calls) == 1
    # Pré-génération unique de target_count + 5 = 7 candidats.
    assert planner.calls[0][0].recipe_count == 7
    assert len(notifier.batches) == 1
    assert notifier.batches[0].constraints.recipe_count == 2
    assert [r.title for r in notifier.batches[0].recipes] == [
        "Curry de pois chiches",
        "Gratin de courgettes",
    ]
    assert len(notifier.shopping_lists) == 1
    assert history_store.recent_titles() == [
        "curry de pois chiches",
        "gratin de courgettes",
    ]


def test_interactive_reject_with_n_uses_prefetched_pool_in_single_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    monkeypatch.setattr(cli_run.sys.stdin, "isatty", lambda: True)
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_store = JsonHistoryStore(tmp_path / "history.json")
    planner = _ScriptedPlanner(
        [
            [
                _make_recipe("Plat retenu 1"),
                _make_recipe("Plat refusé"),
                _make_recipe("Plat retenu 2"),
            ]
        ]
    )
    notifier = _RecordingNotifier()

    exit_code = cli_run.main(
        ["--count", "2", "--servings", "2", "--max-prep", "30", "--use", ""],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,
        notifier=notifier,
        input_fn=_make_input_fn(["o", "n", "", ""]),
    )

    assert exit_code == 0
    # Un seul appel au planner : aucune attente supplémentaire après un refus.
    assert len(planner.calls) == 1
    assert len(notifier.batches) == 1
    assert [r.title for r in notifier.batches[0].recipes] == [
        "Plat retenu 1",
        "Plat retenu 2",
    ]
    assert history_store.recent_titles() == ["plat retenu 1", "plat retenu 2"]
    assert prefs_store.load().banned_dishes == []


def test_interactive_enforces_max_five_rejections_on_default_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    monkeypatch.setattr(cli_run.sys.stdin, "isatty", lambda: True)
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_store = JsonHistoryStore(tmp_path / "history.json")
    pool = [_make_recipe(f"Plat {i}") for i in range(1, 11)]
    planner = _ScriptedPlanner([pool])
    notifier = _RecordingNotifier()

    # 5 refus (plats 1..5), puis tentative de 6e refus sur Plat 6 (bloquée), puis acceptation 6..10.
    answers = ["n", "n", "n", "n", "n", "n", "o", "", "", "", "", ""]
    exit_code = cli_run.main(
        ["--count", "5", "--servings", "2", "--max-prep", "30", "--use", ""],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,
        notifier=notifier,
        input_fn=_make_input_fn(answers),
    )

    assert exit_code == 0
    assert len(planner.calls) == 1
    assert planner.calls[0][0].recipe_count == 10
    assert "Quota de refus atteint" in capsys.readouterr().err
    assert [r.title for r in notifier.batches[0].recipes] == [
        "Plat 6",
        "Plat 7",
        "Plat 8",
        "Plat 9",
        "Plat 10",
    ]


def test_interactive_ban_with_b_persists_banned_dish_in_single_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    monkeypatch.setattr(cli_run.sys.stdin, "isatty", lambda: True)
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    prefs_store.save(UserPreferences(banned_ingredients=["coriandre"]))
    history_store = JsonHistoryStore(tmp_path / "history.json")
    planner = _ScriptedPlanner(
        [
            [
                _make_recipe("Soupe à l'oignon"),
                _make_recipe("Risotto aux champignons"),
            ]
        ]
    )
    notifier = _RecordingNotifier()

    exit_code = cli_run.main(
        ["--count", "1", "--servings", "2", "--max-prep", "30", "--use", ""],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,
        notifier=notifier,
        input_fn=_make_input_fn(["b", "o", ""]),
    )

    assert exit_code == 0
    assert len(planner.calls) == 1
    saved_prefs = prefs_store.load()
    assert saved_prefs.banned_dishes == ["soupe à l'oignon"]
    assert saved_prefs.banned_ingredients == ["coriandre"]

    assert len(notifier.batches) == 1
    assert [r.title for r in notifier.batches[0].recipes] == ["Risotto aux champignons"]
    assert history_store.recent_titles() == ["risotto aux champignons"]


def test_interactive_details_with_d_prints_ingredients_and_reprompts_same_recipe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    monkeypatch.setattr(cli_run.sys.stdin, "isatty", lambda: True)
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_store = JsonHistoryStore(tmp_path / "history.json")
    recipe = _make_recipe(
        "Quiche aux poireaux",
        ingredients=[
            Ingredient(name="poireaux", quantity=2, unit="piece", aisle="fruits_legumes"),
            Ingredient(name="crème fraîche", quantity=20, unit="cl", aisle="frais"),
        ],
    )
    planner = _ScriptedPlanner([[recipe]])
    notifier = _RecordingNotifier()

    exit_code = cli_run.main(
        ["--count", "1", "--servings", "2", "--max-prep", "30", "--use", ""],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,  # type: ignore[arg-type]
        notifier=notifier,
        input_fn=_make_input_fn(["d", "o", ""]),
    )

    assert exit_code == 0
    stdout = capsys.readouterr().out
    assert "Ingrédients (2 portions)" in stdout
    assert "poireaux : 2 piece" in stdout
    assert "crème fraîche : 20 cl" in stdout
    assert len(planner.calls) == 1
    assert [r.title for r in notifier.batches[0].recipes] == ["Quiche aux poireaux"]


def test_interactive_quit_with_q_cancels_without_sending_or_saving_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    monkeypatch.setattr(cli_run.sys.stdin, "isatty", lambda: True)
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_store = JsonHistoryStore(tmp_path / "history.json")
    planner = _ScriptedPlanner(
        [[_make_recipe("Plat 1"), _make_recipe("Plat 2")]]
    )
    notifier = _RecordingNotifier()

    exit_code = cli_run.main(
        ["--count", "2", "--servings", "2", "--max-prep", "30", "--use", ""],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,  # type: ignore[arg-type]
        notifier=notifier,
        input_fn=_make_input_fn(["o", "q"]),
    )

    assert exit_code == 0
    assert notifier.batches == []
    assert notifier.shopping_lists == []
    assert history_store.recent_titles() == []


def test_non_interactive_skips_recipe_validation_loop_even_on_tty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    monkeypatch.setattr(cli_run.sys.stdin, "isatty", lambda: True)
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_store = JsonHistoryStore(tmp_path / "history.json")
    planner = _ScriptedPlanner(
        [[_make_recipe("Chili sin carne"), _make_recipe("Tarte aux épinards")]]
    )
    notifier = _RecordingNotifier()

    def _forbidden_input(_prompt: str) -> str:
        raise AssertionError("input_fn ne doit pas être appelé en mode --non-interactive")

    exit_code = cli_run.main(
        ["--non-interactive", "--count", "2"],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,  # type: ignore[arg-type]
        notifier=notifier,
        input_fn=_forbidden_input,
    )

    assert exit_code == 0
    assert len(planner.calls) == 1
    assert len(notifier.batches) == 1
    assert [r.title for r in notifier.batches[0].recipes] == [
        "Chili sin carne",
        "Tarte aux épinards",
    ]
    assert history_store.recent_titles() == [
        "chili sin carne",
        "tarte aux épinards",
    ]


def test_main_returns_error_code_on_out_of_range_cli_constraints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_store = JsonHistoryStore(tmp_path / "history.json")
    fake_planner = _FakePlanner()

    exit_code = cli_run.main(
        ["--non-interactive", "--dry-run", "--count", "0"],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=fake_planner,  # type: ignore[arg-type]
    )

    assert exit_code == 1
    assert "Paramètres invalides" in capsys.readouterr().err
    assert fake_planner.last_constraints is None


def test_main_returns_error_code_on_corrupted_preferences_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    prefs_path = tmp_path / "preferences.json"
    prefs_path.write_text("{not valid json", encoding="utf-8")
    prefs_store = JsonPreferencesStore(prefs_path)
    history_store = JsonHistoryStore(tmp_path / "history.json")

    exit_code = cli_run.main(
        ["--non-interactive", "--dry-run"],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=_FakePlanner(),  # type: ignore[arg-type]
    )

    assert exit_code == 1
    assert "fichier de préférences" in capsys.readouterr().err


def test_main_returns_error_code_on_corrupted_history_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    history_path = tmp_path / "history.json"
    history_path.write_text("{not valid json", encoding="utf-8")
    history_store = JsonHistoryStore(history_path)

    exit_code = cli_run.main(
        ["--non-interactive", "--dry-run"],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=_FakePlanner(),  # type: ignore[arg-type]
    )

    assert exit_code == 1
    assert "fichier d'historique" in capsys.readouterr().err


def test_interactive_occasional_items_prompts_yes_no_default_and_reprompts_on_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    monkeypatch.setattr(cli_run.sys.stdin, "isatty", lambda: True)
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    prefs_store.save(
        UserPreferences(
            permanent_items=[
                RecurringItem(name="fromage blanc", quantity=1, unit="kg", aisle="frais"),
            ],
            occasional_items=[
                RecurringItem(name="dentifrice", quantity=1, unit="piece", aisle="hygiene_maison"),
                RecurringItem(name="savon", quantity=2, unit="piece", aisle="hygiene_maison"),
                RecurringItem(name="papier toilette", quantity=1, unit="piece", aisle="hygiene_maison"),
                RecurringItem(name="liquide vaisselle", quantity=1, unit="l", aisle="hygiene_maison"),
                RecurringItem(name="lessive", quantity=1, unit="l", aisle="hygiene_maison"),
                RecurringItem(name="éponges", quantity=1, unit="piece", aisle="hygiene_maison"),
                RecurringItem(name="sacs poubelle", quantity=1, unit="piece", aisle="hygiene_maison"),
            ],
        )
    )
    history_store = JsonHistoryStore(tmp_path / "history.json")
    planner = _ScriptedPlanner([[_make_recipe("Dahl de lentilles")]])
    notifier = _RecordingNotifier()

    prompts_seen: list[str] = []
    answers = iter(
        [
            "o",  # valider la recette
            "peut-etre",  # saisie invalide sur dentifrice -> réinvite
            "o",  # dentifrice -> oui
            "OUI",  # savon -> oui
            "y",  # papier toilette -> oui
            "Yes",  # liquide vaisselle -> oui
            "",  # lessive -> défaut Non
            "n",  # éponges -> non
            "NON",  # sacs poubelle -> non
            "",  # Appuyez sur Entrée pour quitter
        ]
    )

    def _recording_input(prompt: str) -> str:
        prompts_seen.append(prompt)
        return next(answers)

    exit_code = cli_run.main(
        ["--count", "1", "--servings", "2", "--max-prep", "30", "--use", ""],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,  # type: ignore[arg-type]
        notifier=notifier,
        input_fn=_recording_input,
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "=== Meal Planner — Articles occasionnels ===" in captured.out
    assert captured.err.strip() != ""
    assert any(
        'dentifrice' in prompt and "Hygiène & Maison" in prompt and "[o/N]" in prompt
        for prompt in prompts_seen
    )

    assert len(notifier.shopping_lists) == 1
    item_names = {item.name for item in notifier.shopping_lists[0].items}
    assert {
        "lentilles corail",
        "fromage blanc",
        "dentifrice",
        "savon",
        "papier toilette",
        "liquide vaisselle",
    } <= item_names
    assert "lessive" not in item_names
    assert "éponges" not in item_names
    assert "sacs poubelle" not in item_names


def test_non_interactive_without_include_occasional_adds_permanent_items_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    monkeypatch.setattr(cli_run.sys.stdin, "isatty", lambda: True)
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    prefs_store.save(
        UserPreferences(
            permanent_items=[
                RecurringItem(name="oeufs", quantity=6, unit="piece", aisle="frais"),
            ],
            occasional_items=[
                RecurringItem(name="dentifrice", quantity=1, unit="piece", aisle="hygiene_maison"),
            ],
        )
    )
    history_store = JsonHistoryStore(tmp_path / "history.json")
    planner = _ScriptedPlanner([[_make_recipe("Dahl de lentilles")]])
    notifier = _RecordingNotifier()

    def _forbidden_input(_prompt: str) -> str:
        raise AssertionError("input_fn ne doit pas être appelé en mode --non-interactive")

    exit_code = cli_run.main(
        ["--non-interactive", "--count", "1"],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,  # type: ignore[arg-type]
        notifier=notifier,
        input_fn=_forbidden_input,
    )

    assert exit_code == 0
    assert len(notifier.shopping_lists) == 1
    assert notifier.shopping_lists[0].items == [
        ShoppingItem(name="oeufs", quantity=6.0, unit="piece", aisle="frais"),
        ShoppingItem(name="lentilles corail", quantity=200.0, unit="g", aisle="epicerie_salee"),
    ]


def test_non_interactive_include_occasional_csv_normalizes_and_warns_on_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    prefs_store.save(
        UserPreferences(
            occasional_items=[
                RecurringItem(name="dentifrice", quantity=1, unit="piece", aisle="hygiene_maison"),
                RecurringItem(name="éponges", quantity=2, unit="piece", aisle="hygiene_maison"),
                RecurringItem(name="papier toilette", quantity=1, unit="piece", aisle="hygiene_maison"),
            ],
        )
    )
    history_store = JsonHistoryStore(tmp_path / "history.json")
    planner = _ScriptedPlanner([[_make_recipe("Dahl de lentilles")]])
    notifier = _RecordingNotifier()

    exit_code = cli_run.main(
        [
            "--non-interactive",
            "--count",
            "1",
            "--include-occasional",
            "  Dentifrices , eponge , article_inconnu  ",
        ],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,  # type: ignore[arg-type]
        notifier=notifier,
    )

    assert exit_code == 0
    stderr = capsys.readouterr().err
    assert "article_inconnu" in stderr

    assert len(notifier.shopping_lists) == 1
    assert notifier.shopping_lists[0].items == [
        ShoppingItem(name="lentilles corail", quantity=200.0, unit="g", aisle="epicerie_salee"),
        ShoppingItem(name="dentifrice", quantity=1.0, unit="piece", aisle="hygiene_maison"),
        ShoppingItem(name="éponges", quantity=2.0, unit="piece", aisle="hygiene_maison"),
    ]


def test_non_interactive_include_occasional_repeatable_passes_extra_items_to_aggregator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "already-set")
    dentifrice = RecurringItem(name="dentifrice", quantity=1, unit="piece", aisle="hygiene_maison")
    savon = RecurringItem(name="savon", quantity=2, unit="piece", aisle="hygiene_maison")
    prefs_store = JsonPreferencesStore(tmp_path / "preferences.json")
    prefs_store.save(
        UserPreferences(
            occasional_items=[dentifrice, savon],
        )
    )
    history_store = JsonHistoryStore(tmp_path / "history.json")
    planner = _ScriptedPlanner([[_make_recipe("Dahl de lentilles")]])
    notifier = _RecordingNotifier()

    captured_extra_items: list[list[RecurringItem] | None] = []
    original_build = cli_run.DeterministicShoppingAggregator.build_shopping_list

    def _spy_build(
        self: cli_run.DeterministicShoppingAggregator,
        batch: RecipeBatch,
        preferences: UserPreferences,
        *,
        extra_items: list[RecurringItem] | None = None,
    ) -> ShoppingList:
        captured_extra_items.append(extra_items)
        return original_build(self, batch, preferences, extra_items=extra_items)

    monkeypatch.setattr(
        cli_run.DeterministicShoppingAggregator,
        "build_shopping_list",
        _spy_build,
    )

    exit_code = cli_run.main(
        [
            "--non-interactive",
            "--count",
            "1",
            "--include-occasional",
            "dentifrice",
            "--include-occasional",
            "savon",
        ],
        env_path=tmp_path / ".env",
        prefs_store=prefs_store,
        history_store=history_store,
        planner=planner,  # type: ignore[arg-type]
        notifier=notifier,
    )

    assert exit_code == 0
    assert captured_extra_items == [[dentifrice, savon]]
    assert len(notifier.shopping_lists) == 1
    assert notifier.shopping_lists[0].items == [
        ShoppingItem(name="lentilles corail", quantity=200.0, unit="g", aisle="epicerie_salee"),
        ShoppingItem(name="dentifrice", quantity=1.0, unit="piece", aisle="hygiene_maison"),
        ShoppingItem(name="savon", quantity=2.0, unit="piece", aisle="hygiene_maison"),
    ]
