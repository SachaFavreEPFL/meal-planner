"""Contrats de données (Pydantic) et interfaces (Protocol) de Meal Planner."""

from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

Aisle = Literal[
    "fruits_legumes",
    "frais",
    "epicerie_salee",
    "epicerie_sucree",
    "boulangerie",
    "surgeles",
    "boissons",
    "hygiene_maison",
    "autre",
]

DEFAULT_AISLE_ORDER: tuple[Aisle, ...] = (
    "fruits_legumes",
    "boulangerie",
    "frais",
    "epicerie_salee",
    "epicerie_sucree",
    "surgeles",
    "boissons",
    "hygiene_maison",
    "autre",
)

AISLE_DISPLAY_LABELS: dict[Aisle, str] = {
    "fruits_legumes": "Fruits & Légumes",
    "boulangerie": "Boulangerie",
    "frais": "Frais & Crèmerie",
    "epicerie_salee": "Épicerie salée",
    "epicerie_sucree": "Épicerie sucrée",
    "surgeles": "Surgelés",
    "boissons": "Boissons",
    "hygiene_maison": "Hygiène & Maison",
    "autre": "Autre",
}

Unit = Literal["g", "kg", "ml", "cl", "l", "piece", "cas", "cac", "pincee"]


def _normalize_text_list(values: Any) -> list[str]:
    """Normalise une liste de chaînes (trim, minuscules, déduplication en conservant l'ordre)."""
    if values is None:
        return []
    if not isinstance(values, list):
        raise ValueError("Une liste de chaînes de caractères est attendue.")
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        if not isinstance(item, str):
            raise ValueError("Chaque élément doit être une chaîne de caractères.")
        cleaned = " ".join(item.split()).lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def _require_non_empty_str(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Une chaîne de caractères non vide est attendue.")
    cleaned = " ".join(value.split())
    if not cleaned:
        raise ValueError("Ce champ ne peut pas être vide.")
    return cleaned


class Ingredient(BaseModel):
    """Ingrédient quantifié et rattaché à un rayon de supermarché."""

    model_config = ConfigDict(frozen=True)

    name: str
    quantity: float = Field(gt=0)
    unit: Unit
    aisle: Aisle = "autre"

    @field_validator("name", mode="before")
    @classmethod
    def _normalize_name(cls, value: Any) -> str:
        return _require_non_empty_str(value).lower()


class Recipe(BaseModel):
    """Recette structurée indépendante d'un jour de la semaine."""

    model_config = ConfigDict(frozen=True)

    title: str
    prep_minutes: int = Field(ge=1, le=240)
    servings: int = Field(ge=1, le=20)
    ingredients: list[Ingredient] = Field(min_length=1)
    steps: list[str] = Field(min_length=1)
    protein_sources: list[str] = Field(default_factory=list)
    source_url: str | None = None
    tags: list[str] = Field(default_factory=list)

    @field_validator("title", mode="before")
    @classmethod
    def _validate_title(cls, value: Any) -> str:
        return _require_non_empty_str(value)

    @field_validator("steps", mode="before")
    @classmethod
    def _validate_steps(cls, value: Any) -> list[str]:
        if not isinstance(value, list) or not value:
            raise ValueError("Au moins une étape de préparation est requise.")
        cleaned = [_require_non_empty_str(step) for step in value]
        return cleaned

    @field_validator("protein_sources", "tags", mode="before")
    @classmethod
    def _validate_tags(cls, value: Any) -> list[str]:
        return _normalize_text_list(value)

    @field_validator("source_url", mode="before")
    @classmethod
    def _validate_source_url(cls, value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("source_url doit être une chaîne de caractères.")
        cleaned = value.strip()
        return cleaned or None


class MealConstraints(BaseModel):
    """Paramètres d'une génération de lot de recettes."""

    model_config = ConfigDict(frozen=True)

    recipe_count: int = Field(default=5, ge=1, le=14)
    servings: int = Field(default=2, ge=1, le=20)
    max_prep_minutes: int = Field(default=30, ge=5, le=240)
    month: int = Field(ge=1, le=12)
    region: str = "France métropolitaine"
    leftovers: list[str] = Field(default_factory=list)
    vegetarian: bool = False
    gluten_free: bool = False

    @field_validator("region", mode="before")
    @classmethod
    def _validate_region(cls, value: Any) -> str:
        return _require_non_empty_str(value)

    @field_validator("leftovers", mode="before")
    @classmethod
    def _validate_leftovers(cls, value: Any) -> list[str]:
        return _normalize_text_list(value)


class RecurringItem(BaseModel):
    """Article récurrent (permanent ou occasionnel) à inclure dans les courses."""

    model_config = ConfigDict(frozen=True)

    name: str
    quantity: float = Field(default=1.0, gt=0)
    unit: Unit = "piece"
    aisle: Aisle = "autre"

    @field_validator("name", mode="before")
    @classmethod
    def _normalize_name(cls, value: Any) -> str:
        return _require_non_empty_str(value).lower()


class UserPreferences(BaseModel):
    """Préférences durables et exclusions alimentaires de l'utilisateur."""

    model_config = ConfigDict(frozen=True)

    default_servings: int = Field(default=2, ge=1, le=20)
    default_max_prep_minutes: int = Field(default=30, ge=5, le=240)
    region: str = "France métropolitaine"
    vegetarian: bool = False
    gluten_free: bool = False
    dietary_notes: list[str] = Field(default_factory=list)
    banned_ingredients: list[str] = Field(default_factory=list)
    banned_dishes: list[str] = Field(default_factory=list)
    favorite_dishes: list[str] = Field(default_factory=list)
    aisle_order: list[Aisle] = Field(default_factory=lambda: list(DEFAULT_AISLE_ORDER))
    permanent_items: list[RecurringItem] = Field(default_factory=list)
    occasional_items: list[RecurringItem] = Field(default_factory=list)
    profile_markdown: str = Field(default="", exclude=True)

    @field_validator("region", mode="before")
    @classmethod
    def _validate_region(cls, value: Any) -> str:
        return _require_non_empty_str(value)

    @field_validator("profile_markdown", mode="before")
    @classmethod
    def _validate_profile_markdown(cls, value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("profile_markdown doit être une chaîne de caractères.")
        return value.strip()

    @field_validator(
        "dietary_notes",
        "banned_ingredients",
        "banned_dishes",
        "favorite_dishes",
        mode="before",
    )
    @classmethod
    def _normalize_lists(cls, value: Any) -> list[str]:
        return _normalize_text_list(value)


class HistoryEntry(BaseModel):
    """Entrée d'historique d'un lot de recettes déjà généré."""

    model_config = ConfigDict(frozen=True)

    generated_at: datetime
    titles: list[str] = Field(default_factory=list)

    @field_validator("titles", mode="before")
    @classmethod
    def _normalize_titles(cls, value: Any) -> list[str]:
        return _normalize_text_list(value)


class MealHistory(BaseModel):
    """Historique complet des lots générés pour éviter les répétitions."""

    model_config = ConfigDict(frozen=True)

    entries: list[HistoryEntry] = Field(default_factory=list)


class RecipeBatch(BaseModel):
    """Lot de recettes générées pour la semaine (sans affectation à un jour précis)."""

    model_config = ConfigDict(frozen=True)

    generated_at: datetime
    constraints: MealConstraints
    recipes: list[Recipe] = Field(min_length=1)


class ShoppingItem(BaseModel):
    """Ligne agrégée dans la liste de courses."""

    model_config = ConfigDict(frozen=True)

    name: str
    quantity: float = Field(gt=0)
    unit: Unit
    aisle: Aisle = "autre"

    @field_validator("name", mode="before")
    @classmethod
    def _normalize_name(cls, value: Any) -> str:
        return _require_non_empty_str(value).lower()


class ShoppingList(BaseModel):
    """Liste de courses finale triée par rayon."""

    model_config = ConfigDict(frozen=True)

    items: list[ShoppingItem] = Field(default_factory=list)


class NutritionSummary(BaseModel):
    """Bilan nutritionnel estimé sur le lot de recettes (3e message)."""

    model_config = ConfigDict(frozen=True)

    avg_kcal_per_serving: float = Field(ge=0)
    avg_protein_g: float = Field(ge=0)
    avg_carbs_g: float = Field(ge=0)
    avg_fat_g: float = Field(ge=0)
    avg_fiber_g: float = Field(ge=0)
    protein_sources_breakdown: dict[str, int] = Field(default_factory=dict)
    highlights: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PreferencesStore(Protocol):
    """Contrat de lecture/écriture des préférences utilisateur."""

    def load(self) -> UserPreferences: ...
    def save(self, preferences: UserPreferences) -> None: ...


class HistoryStore(Protocol):
    """Contrat de lecture/écriture de l'historique des recettes."""

    def load(self) -> MealHistory: ...
    def append_batch(self, batch: RecipeBatch) -> None: ...
    def recent_titles(self, *, limit: int = 15) -> list[str]: ...


class RecipePlanner(Protocol):
    """Contrat de génération d'un lot de recettes végétariennes de saison."""

    def generate(
        self,
        constraints: MealConstraints,
        preferences: UserPreferences,
        *,
        recent_titles: list[str] | None = None,
    ) -> RecipeBatch: ...


class ShoppingAggregator(Protocol):
    """Contrat d'agrégation et de tri par rayon des ingrédients."""

    def build_shopping_list(
        self,
        batch: RecipeBatch,
        preferences: UserPreferences,
        *,
        extra_items: list[RecurringItem] | None = None,
    ) -> ShoppingList: ...


class NutritionAnalyzer(Protocol):
    """Contrat d'analyse nutritionnelle d'un lot de recettes."""

    def analyze(self, batch: RecipeBatch) -> NutritionSummary: ...


class BatchNotifier(Protocol):
    """Contrat d'envoi des messages distincts (recettes, courses, nutrition)."""

    def send_recipes(self, batch: RecipeBatch) -> None: ...
    def send_shopping_list(self, shopping_list: ShoppingList) -> None: ...
    def send_nutrition_summary(self, summary: NutritionSummary) -> None: ...
