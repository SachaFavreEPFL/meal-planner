"""Stockage JSON persistant avec écriture atomique pour les préférences et l'historique."""

import os
import tempfile
from pathlib import Path

from meal_planner.contracts import (
    HistoryEntry,
    MealHistory,
    RecipeBatch,
    UserPreferences,
)

DEFAULT_PREFERENCES_PATH = Path("data/preferences.json")
DEFAULT_PROFILE_PATH = Path("data/profile.md")
DEFAULT_HISTORY_PATH = Path("data/history.json")


def _atomic_write_text(path: Path, content: str) -> None:
    """Écrit un fichier texte de façon atomique via un fichier temporaire dans le même dossier."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        handle = os.fdopen(fd, "w", encoding="utf-8")
    except BaseException:
        os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise

    try:
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        # Nettoie le fichier temporaire pour ne laisser aucun résidu en cas d'échec.
        tmp_path.unlink(missing_ok=True)
        raise


class JsonPreferencesStore:
    """Implémentation JSON de `PreferencesStore`."""

    def __init__(
        self,
        path: Path | str = DEFAULT_PREFERENCES_PATH,
        profile_path: Path | str | None = None,
    ) -> None:
        self._path = Path(path)
        self._profile_path = (
            Path(profile_path) if profile_path is not None else self._path.parent / "profile.md"
        )

    @property
    def path(self) -> Path:
        """Chemin du fichier JSON des préférences."""
        return self._path

    @property
    def profile_path(self) -> Path:
        """Chemin du fichier Markdown de profil culinaire."""
        return self._profile_path

    def load(self) -> UserPreferences:
        """Charge les préférences (JSON + profil Markdown optionnel) ou les valeurs par défaut."""
        if self._path.exists():
            raw = self._path.read_text(encoding="utf-8")
            prefs = UserPreferences.model_validate_json(raw)
        else:
            prefs = UserPreferences()

        if self._profile_path.exists():
            profile_text = self._profile_path.read_text(encoding="utf-8").strip()
            if profile_text:
                return prefs.model_copy(update={"profile_markdown": profile_text})
        return prefs

    def save(self, preferences: UserPreferences) -> None:
        """Enregistre les préférences de manière atomique."""
        payload = preferences.model_dump_json(indent=2) + "\n"
        _atomic_write_text(self._path, payload)


class JsonHistoryStore:
    """Implémentation JSON de `HistoryStore`."""

    def __init__(self, path: Path | str = DEFAULT_HISTORY_PATH) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        """Chemin du fichier JSON de l'historique."""
        return self._path

    def load(self) -> MealHistory:
        """Charge l'historique ou retourne un historique vide si le fichier est absent."""
        if not self._path.exists():
            return MealHistory()
        raw = self._path.read_text(encoding="utf-8")
        return MealHistory.model_validate_json(raw)

    def append_batch(self, batch: RecipeBatch) -> None:
        """Ajoute un lot de recettes à l'historique et sauvegarde de manière atomique."""
        history = self.load()
        entry = HistoryEntry(
            generated_at=batch.generated_at,
            titles=[recipe.title for recipe in batch.recipes],
        )
        updated = MealHistory(entries=[*history.entries, entry])
        payload = updated.model_dump_json(indent=2) + "\n"
        _atomic_write_text(self._path, payload)

    def recent_titles(self, *, limit: int = 15) -> list[str]:
        """Retourne les titres les plus récents en premier, sans doublons."""
        if limit <= 0:
            return []
        history = self.load()
        # Tri décroissant par date, puis par ordre d'insertion en cas d'égalité.
        ordered_entries = [
            entry
            for _, entry in sorted(
                enumerate(history.entries),
                key=lambda item: (item[1].generated_at, item[0]),
                reverse=True,
            )
        ]
        result: list[str] = []
        seen: set[str] = set()
        for entry in ordered_entries:
            for title in entry.titles:
                if title not in seen:
                    seen.add(title)
                    result.append(title)
                    if len(result) >= limit:
                        return result
        return result
