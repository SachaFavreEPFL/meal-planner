"""Agrégateur déterministe de liste de courses à partir d'un lot de recettes."""

import math
import unicodedata
from collections import defaultdict

from meal_planner.contracts import (
    Aisle,
    Ingredient,
    RecipeBatch,
    RecurringItem,
    ShoppingItem,
    ShoppingList,
    Unit,
    UserPreferences,
)

_MASS_FACTORS_TO_G: dict[Unit, float] = {
    "g": 1.0,
    "kg": 1000.0,
}

_VOLUME_FACTORS_TO_ML: dict[Unit, float] = {
    "ml": 1.0,
    "cl": 10.0,
    "l": 1000.0,
}

# Mots invariables ou se terminant naturellement par -s/-x au singulier en français
# afin d'éviter de tronquer leur terminaison lors de la normalisation.
_INVARIABLE_TOKENS: frozenset[str] = frozenset(
    {
        "ail",
        "ananas",
        "brebis",
        "cassis",
        "couscous",
        "houmous",
        "jus",
        "mais",
        "noix",
        "panais",
        "persil",
        "pois",
        "radis",
        "riz",
        "roux",
        "salsifis",
        "sel",
    }
)


def _singularize_fr_token(token: str) -> str:
    """Normalise un mot français au singulier de façon déterministe et conservatrice."""
    if token in _INVARIABLE_TOKENS or len(token) <= 2:
        return token
    if len(token) > 3 and token.endswith(("eaux", "oux", "eux")):
        return token[:-1]
    if token.endswith("s") and not token.endswith(("ss", "us", "is", "as", "os")):
        return token[:-1]
    return token


def _fold_french_chars(text: str) -> str:
    """Unifie les ligatures françaises (œ/æ) et supprime les diacritiques Unicode (NFD)."""
    unligatured = text.replace("œ", "oe").replace("æ", "ae")
    decomposed = unicodedata.normalize("NFD", unligatured)
    return "".join(char for char in decomposed if unicodedata.category(char) != "Mn")


def normalize_ingredient_name(name: str) -> str:
    """Normalise un nom d'ingrédient pour le regroupement et la détection des restes.

    Applique : suppression des espaces superflus, mise en minuscules, unification
    des ligatures (œ/æ), suppression des accents (NFD) et tolérance simple
    singulier/pluriel en français sur chaque mot.
    """
    cleaned = _fold_french_chars(" ".join(name.split()).lower())
    if not cleaned:
        return ""
    tokens = [_singularize_fr_token(token) for token in cleaned.split(" ")]
    return " ".join(tokens)


def _unit_dimension(unit: Unit) -> str:
    """Retourne la famille de dimension d'une unité ('mass', 'volume' ou l'unité elle-même)."""
    if unit in _MASS_FACTORS_TO_G:
        return "mass"
    if unit in _VOLUME_FACTORS_TO_ML:
        return "volume"
    return unit


def _to_base_quantity(quantity: float, unit: Unit) -> float:
    """Convertit une quantité dans l'unité de base de sa dimension (g, ml ou unité native)."""
    if unit in _MASS_FACTORS_TO_G:
        return quantity * _MASS_FACTORS_TO_G[unit]
    if unit in _VOLUME_FACTORS_TO_ML:
        return quantity * _VOLUME_FACTORS_TO_ML[unit]
    return quantity


def _format_quantity_and_unit(total_base: float, dimension: str) -> tuple[float, Unit]:
    """Formate une quantité agrégée vers l'unité la plus lisible de sa dimension."""
    rounded_base = round(total_base, 6)
    if dimension == "mass":
        if rounded_base >= 1000.0:
            return round(rounded_base / 1000.0, 3), "kg"
        return round(rounded_base, 3), "g"

    if dimension == "volume":
        if rounded_base >= 1000.0:
            return round(rounded_base / 1000.0, 3), "l"
        if rounded_base >= 10.0 and math.isclose(rounded_base % 10.0, 0.0, abs_tol=1e-6):
            return round(rounded_base / 10.0, 3), "cl"
        return round(rounded_base, 3), "ml"

    # Les autres dimensions correspondent directement au nom de l'unité exacte.
    return round(rounded_base, 3), dimension  # type: ignore[return-value]


def _pick_display_name(variants: list[str]) -> str:
    """Choisit le nom d'affichage canonique parmi les variantes rencontrées.

    Privilégie la forme la plus courte (typiquement le singulier), puis à longueur
    égale une orthographe accentuée/ligaturée plutôt que la variante ASCII.
    """
    normalized_variants = [unicodedata.normalize("NFC", item) for item in variants]
    return min(
        normalized_variants,
        key=lambda item: (len(item), item.isascii(), item),
    )


def _pick_aisle(aisles: list[Aisle]) -> Aisle:
    """Sélectionne le rayon prioritaire parmi ceux des occurrences fusionnées."""
    for aisle in aisles:
        if aisle != "autre":
            return aisle
    return "autre"


class DeterministicShoppingAggregator:
    """Agrégateur de courses 100 % déterministe implémentant ``ShoppingAggregator``.

    Règles métier :
    - Normalisation des noms d'ingrédients (espaces, casse, ligatures, accents,
      singulier/pluriel français simple).
    - Conversions exactes uniquement au sein des dimensions masse (``g``/``kg``)
      et volume (``ml``/``cl``/``l``).
    - Conservation de lignes distinctes si un même ingrédient apparaît avec des unités
      incompatibles (ex. ``piece`` et ``g``), sans aucune conversion approximative.
    - Exclusion complète des ingrédients issus des recettes déclarés dans
      ``batch.constraints.leftovers`` (comparaison après normalisation identique
      à celle des ingrédients).
    - Injection des articles permanents (``preferences.permanent_items``) et
      occasionnels (``extra_items``) dans la même table de regroupement, sans
      filtrage par ``leftovers``.
    - Tri final selon ``preferences.aisle_order`` (les rayons absents sont placés en fin),
      puis par ordre alphabétique sur le nom de l'ingrédient dans chaque rayon.
    """

    def build_shopping_list(
        self,
        batch: RecipeBatch,
        preferences: UserPreferences,
        *,
        extra_items: list[RecurringItem] | None = None,
    ) -> ShoppingList:
        """Agrège, convertit, filtre les restes et trie les ingrédients d'un lot."""
        leftover_keys = {
            normalize_ingredient_name(item)
            for item in batch.constraints.leftovers
            if normalize_ingredient_name(item)
        }

        grouped: dict[tuple[str, str], list[Ingredient | RecurringItem]] = defaultdict(list)
        for recipe in batch.recipes:
            for ingredient in recipe.ingredients:
                norm_key = normalize_ingredient_name(ingredient.name)
                if norm_key in leftover_keys:
                    continue
                dimension = _unit_dimension(ingredient.unit)
                grouped[(norm_key, dimension)].append(ingredient)

        # Les articles récurrents (permanents et occasionnels) ne sont pas filtrés par leftovers.
        for recurring in (*preferences.permanent_items, *(extra_items or [])):
            norm_key = normalize_ingredient_name(recurring.name)
            dimension = _unit_dimension(recurring.unit)
            grouped[(norm_key, dimension)].append(recurring)

        items: list[ShoppingItem] = []
        for (_norm_key, dimension), occurrences in grouped.items():
            total_base = sum(
                _to_base_quantity(occ.quantity, occ.unit) for occ in occurrences
            )
            quantity, unit = _format_quantity_and_unit(total_base, dimension)
            display_name = _pick_display_name([occ.name for occ in occurrences])
            aisle = _pick_aisle([occ.aisle for occ in occurrences])
            items.append(
                ShoppingItem(
                    name=display_name,
                    quantity=quantity,
                    unit=unit,
                    aisle=aisle,
                )
            )

        aisle_rank: dict[Aisle, int] = {}
        for index, aisle in enumerate(preferences.aisle_order):
            aisle_rank.setdefault(aisle, index)
        fallback_rank = len(preferences.aisle_order)

        items.sort(
            key=lambda item: (
                aisle_rank.get(item.aisle, fallback_rank),
                item.aisle,
                normalize_ingredient_name(item.name),
                item.name,
            )
        )
        return ShoppingList(items=items)
