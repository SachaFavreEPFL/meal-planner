"""Tests unitaires pour le lanceur CLI scripts/run.py."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from meal_planner.contracts import (
    Ingredient,
    MealConstraints,
    NutritionSummary,
    Recipe,
    RecipeBatch,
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
    assert history_store.recent_titles() == []
