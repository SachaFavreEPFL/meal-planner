#!/usr/bin/env python3
"""Lanceur CLI interactif et automatique de Meal Planner."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
VENV_PYTHON = ROOT / ".venv" / "bin" / "python"
SRC_DIR = ROOT / "src"
DEFAULT_ENV_PATH = ROOT / ".env"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from meal_planner.aggregator import (  # noqa: E402
    DeterministicShoppingAggregator,
    normalize_ingredient_name,
)
from meal_planner.contracts import (  # noqa: E402
    AISLE_DISPLAY_LABELS,
    BatchNotifier,
    MealConstraints,
    Recipe,
    RecipeBatch,
    RecipePlanner,
    RecurringItem,
    UserPreferences,
)
from meal_planner.notifier import (  # noqa: E402
    MarkdownBatchNotifier,
    NotificationError,
    TelegramBatchNotifier,
)
from meal_planner.planner import GeminiRecipePlanner, PlannerError  # noqa: E402
from meal_planner.storage import JsonHistoryStore, JsonPreferencesStore  # noqa: E402

LOGGER = logging.getLogger("meal_planner.cli")


def _reexec_in_venv_if_needed() -> None:
    """Relance le script dans le `.venv` du projet si exécuté avec un autre interpréteur."""
    if VENV_PYTHON.exists() and Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
        os.execv(str(VENV_PYTHON), [str(VENV_PYTHON), __file__, *sys.argv[1:]])


def load_env_file(env_path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Charge les variables d'un fichier `.env` dans `os.environ` sans écraser l'existant."""
    loaded: dict[str, str] = {}
    if not env_path.exists():
        return loaded

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not key:
            continue
        loaded[key] = value
        os.environ.setdefault(key, value)
    return loaded


def _require_api_key(env_var: str, *, env_path: Path = DEFAULT_ENV_PATH) -> str:
    """Récupère une clé API depuis l'environnement ou `.env` sans jamais la demander en CLI."""
    current = os.environ.get(env_var, "").strip()
    if current:
        return current

    raise RuntimeError(
        f"Clé {env_var} manquante. Ajoutez `{env_var}=\"...\"` dans `{env_path}` "
        "(fichier non suivi par git) ou dans vos variables d'environnement."
    )


def _prompt_int(
    label: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
    input_fn: Callable[[str], str],
) -> int:
    """Demande un entier à l'utilisateur avec valeur par défaut et bornes."""
    while True:
        raw = input_fn(f"{label} [{default}] : ").strip()
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            print(f"Veuillez saisir un nombre entier entre {minimum} et {maximum}.", file=sys.stderr)
            continue
        if minimum <= value <= maximum:
            return value
        print(f"La valeur doit être comprise entre {minimum} et {maximum}.", file=sys.stderr)


def _prompt_text(
    label: str,
    default: str = "",
    *,
    input_fn: Callable[[str], str],
) -> str:
    """Demande un texte libre avec valeur par défaut optionnelle."""
    suffix = f" [{default}]" if default else ""
    raw = input_fn(f"{label}{suffix} : ").strip()
    return raw if raw else default


def _format_validation_error(exc: ValidationError) -> str:
    """Formate une `ValidationError` Pydantic en message lisible sans traceback."""
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(segment) for segment in err.get("loc", ()))
        msg = str(err.get("msg", "valeur invalide"))
        parts.append(f"{loc} : {msg}" if loc else msg)
    return "; ".join(parts) if parts else str(exc)


def _parse_csv_items(raw: str | None) -> list[str]:
    """Découpe une chaîne séparée par des virgules en liste nettoyée."""
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def _apply_preference_updates(
    prefs_store: JsonPreferencesStore,
    *,
    ban_items: list[str],
    like_items: list[str],
) -> UserPreferences:
    """Applique les ajouts `--ban` et `--like` et sauvegarde `preferences.json`."""
    prefs = prefs_store.load()
    if not ban_items and not like_items:
        return prefs

    updated = UserPreferences.model_validate(
        {
            **prefs.model_dump(),
            "profile_markdown": prefs.profile_markdown,
            "banned_ingredients": [*prefs.banned_ingredients, *ban_items],
            "banned_dishes": [*prefs.banned_dishes, *ban_items],
            "favorite_dishes": [*prefs.favorite_dishes, *like_items],
        }
    )
    prefs_store.save(updated)
    return updated


def _format_quantity(quantity: float) -> str:
    """Formate une quantité numérique sans `.0` superflu."""
    return str(int(quantity)) if quantity.is_integer() else f"{quantity:g}"


_MAX_INTERACTIVE_REJECTIONS = 5
_MAX_POOL_SIZE = 14  # Borne supérieure de MealConstraints.recipe_count


def _select_recipes_interactively(
    *,
    constraints: MealConstraints,
    prefs: UserPreferences,
    prefs_store: JsonPreferencesStore,
    history_store: JsonHistoryStore,
    planner: RecipePlanner,
    input_fn: Callable[[str], str],
) -> tuple[RecipeBatch, UserPreferences] | None:
    """Pré-génère un pool de plats en un seul appel puis valide plat par plat (5 refus max)."""
    target_count = constraints.recipe_count
    pool_size = min(target_count + _MAX_INTERACTIVE_REJECTIONS, _MAX_POOL_SIZE)
    pool_constraints = constraints.model_copy(update={"recipe_count": pool_size})
    current_prefs = prefs

    print("=== Meal Planner — Validation des recettes ===")
    print(f"Génération de {pool_size} propositions en cours...")
    LOGGER.info("Pré-génération de %d recette(s) candidate(s)...", pool_size)
    candidate_batch = planner.generate(
        pool_constraints,
        current_prefs,
        recent_titles=history_store.recent_titles(),
    )
    candidates = candidate_batch.recipes
    if len(candidates) < target_count:
        raise PlannerError(
            f"Le générateur n'a retourné que {len(candidates)} recette(s) "
            f"pour {target_count} demandée(s)."
        )

    max_rejections = len(candidates) - target_count
    accepted: list[Recipe] = []
    rejections = 0

    for recipe in candidates:
        if len(accepted) >= target_count:
            break
        remaining_rejections = max_rejections - rejections
        print(
            f"[{len(accepted)}/{target_count} retenus | "
            f"{remaining_rejections} refus restant(s)] "
            f"{recipe.title} ({recipe.prep_minutes} min)"
        )
        prompt = (
            "Action [Entrée/o=garder, n=refuser, b=bannir, d=détails, q=quitter] : "
            if remaining_rejections > 0
            else "Action [Entrée/o=garder, d=détails, q=quitter — 0 refus restant] : "
        )
        while True:
            choice = input_fn(prompt).strip().lower()
            if choice in ("", "o"):
                accepted.append(recipe)
                break
            if choice in ("n", "b") and remaining_rejections <= 0:
                print(
                    "Quota de refus atteint (0 refus restant) : "
                    "gardez ce plat (Entrée/o), consultez les détails (d) ou quittez (q).",
                    file=sys.stderr,
                )
                continue
            if choice == "n":
                rejections += 1
                break
            if choice == "b":
                rejections += 1
                current_prefs = UserPreferences.model_validate(
                    {
                        **current_prefs.model_dump(),
                        "profile_markdown": current_prefs.profile_markdown,
                        "banned_dishes": [*current_prefs.banned_dishes, recipe.title],
                    }
                )
                prefs_store.save(current_prefs)
                print(f"Plat banni définitivement : {recipe.title}")
                break
            if choice == "d":
                print(f"Ingrédients ({recipe.servings} portions) :")
                for ingredient in recipe.ingredients:
                    qty = _format_quantity(ingredient.quantity)
                    print(f"  - {ingredient.name} : {qty} {ingredient.unit}")
                continue
            if choice == "q":
                print("Sélection annulée. Aucun message envoyé.")
                return None
            print(
                "Saisie invalide. Touches valides : Entrée/o (garder), n (refuser), "
                "b (bannir), d (détails), q (quitter).",
                file=sys.stderr,
            )

    final_batch = RecipeBatch(
        generated_at=datetime.now(UTC),
        constraints=constraints,
        recipes=accepted,
    )
    return final_batch, current_prefs


def _select_occasional_items_interactively(
    occasional_items: list[RecurringItem],
    *,
    input_fn: Callable[[str], str],
) -> list[RecurringItem]:
    """Propose chaque article occasionnel un par un en mode interactif ([o/N])."""
    if not occasional_items:
        return []

    print("=== Meal Planner — Articles occasionnels ===")
    selected: list[RecurringItem] = []
    for item in occasional_items:
        qty = _format_quantity(item.quantity)
        aisle_label = AISLE_DISPLAY_LABELS.get(item.aisle, item.aisle)
        prompt = f'Ajouter "{item.name}" ({qty} {item.unit}, {aisle_label}) ? [o/N] : '
        while True:
            choice = input_fn(prompt).strip().lower()
            if choice in ("o", "oui", "y", "yes"):
                selected.append(item)
                break
            if choice in ("", "n", "non"):
                break
            print(
                "Saisie invalide. Répondez par o/oui (ajouter) ou Entrée/n/non (ignorer).",
                file=sys.stderr,
            )
    return selected


def _resolve_occasional_items_from_cli(
    occasional_items: list[RecurringItem],
    requested_names: list[str],
) -> list[RecurringItem]:
    """Résout les noms passés via `--include-occasional` par correspondance normalisée."""
    by_normalized_name: dict[str, list[tuple[int, RecurringItem]]] = {}
    for index, item in enumerate(occasional_items):
        norm_key = normalize_ingredient_name(item.name)
        by_normalized_name.setdefault(norm_key, []).append((index, item))

    selected: list[RecurringItem] = []
    selected_indices: set[int] = set()
    for requested in requested_names:
        norm_requested = normalize_ingredient_name(requested)
        matches = by_normalized_name.get(norm_requested)
        if not matches:
            print(
                f'Avertissement : article occasionnel inconnu "{requested}" (ignoré).',
                file=sys.stderr,
            )
            continue
        for index, item in matches:
            if index not in selected_indices:
                selected_indices.add(index)
                selected.append(item)
    return selected


def build_parser() -> argparse.ArgumentParser:
    """Construit le parseur d'arguments CLI conforme à `SPEC.md`."""
    parser = argparse.ArgumentParser(
        description="Génère un lot de recettes végétariennes de saison et la liste de courses."
    )
    parser.add_argument("--count", type=int, default=None, help="Nombre de recettes à générer.")
    parser.add_argument("--servings", type=int, default=None, help="Nombre de couverts.")
    parser.add_argument(
        "--max-prep",
        type=int,
        default=None,
        help="Temps maximal de préparation en minutes.",
    )
    parser.add_argument(
        "--use",
        type=str,
        default=None,
        help="Restes / ingrédients à écouler (séparés par des virgules).",
    )
    parser.add_argument(
        "--include-occasional",
        action="append",
        default=[],
        help="Articles occasionnels à inclure (séparés par des virgules ou répétable).",
    )
    parser.add_argument(
        "--ban",
        action="append",
        default=[],
        help="Ajoute un plat ou ingrédient banni aux préférences persistantes.",
    )
    parser.add_argument(
        "--like",
        action="append",
        default=[],
        help="Ajoute un plat favori aux préférences persistantes.",
    )
    parser.add_argument(
        "--nutrition",
        action="store_true",
        help="Active le bilan nutritionnel (si disponible).",
    )
    parser.add_argument(
        "--dry-run",
        "--markdown",
        dest="dry_run",
        action="store_true",
        help="Affiche en Markdown sans envoyer sur Telegram.",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Chemin d'export Markdown optionnel (ex. data/dernier_lot.md).",
    )
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Désactive les questions interactives et utilise les options/défauts.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Active les logs détaillés sur stderr.",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    env_path: Path = DEFAULT_ENV_PATH,
    prefs_store: JsonPreferencesStore | None = None,
    history_store: JsonHistoryStore | None = None,
    planner: RecipePlanner | None = None,
    notifier: BatchNotifier | None = None,
    input_fn: Callable[[str], str] = input,
) -> int:
    """Point d'entrée principal du CLI `meal_planner`."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )

    load_env_file(env_path)
    interactive = not args.non_interactive and sys.stdin.isatty()

    resolved_prefs_store = prefs_store or JsonPreferencesStore()
    resolved_history_store = history_store or JsonHistoryStore()

    ban_items = [item for raw in args.ban for item in _parse_csv_items(raw)]
    like_items = [item for raw in args.like for item in _parse_csv_items(raw)]
    try:
        prefs = _apply_preference_updates(
            resolved_prefs_store,
            ban_items=ban_items,
            like_items=like_items,
        )
    except ValidationError as exc:
        print(
            f"Erreur dans le fichier de préférences ({resolved_prefs_store.path}) : "
            f"{_format_validation_error(exc)}",
            file=sys.stderr,
        )
        return 1

    try:
        api_key = _require_api_key("GEMINI_API_KEY", env_path=env_path)
    except RuntimeError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1

    use_dry_run = bool(args.dry_run)
    resolved_notifier: BatchNotifier
    if notifier is not None:
        resolved_notifier = notifier
    elif use_dry_run:
        resolved_notifier = MarkdownBatchNotifier(
            stream=sys.stdout,
            output_path=args.output,
        )
    else:
        # Vérification avant l'appel Gemini pour ne pas consommer de tokens si Telegram est mal configuré.
        try:
            bot_token = _require_api_key("TELEGRAM_BOT_TOKEN", env_path=env_path)
            chat_id = _require_api_key("TELEGRAM_CHAT_ID", env_path=env_path)
        except RuntimeError as exc:
            print(f"Erreur Telegram : {exc}", file=sys.stderr)
            return 1
        resolved_notifier = TelegramBatchNotifier(bot_token=bot_token, chat_id=chat_id)

    recipe_count = args.count if args.count is not None else 5
    servings = args.servings if args.servings is not None else prefs.default_servings
    max_prep = args.max_prep if args.max_prep is not None else prefs.default_max_prep_minutes
    leftovers = _parse_csv_items(args.use)

    if interactive:
        print("=== Meal Planner — Configuration du lot ===")
        if args.count is None:
            recipe_count = _prompt_int(
                "Nombre de recettes", recipe_count, minimum=1, maximum=14, input_fn=input_fn
            )
        if args.servings is None:
            servings = _prompt_int(
                "Nombre de portions", servings, minimum=1, maximum=20, input_fn=input_fn
            )
        if args.max_prep is None:
            max_prep = _prompt_int(
                "Temps max de préparation (min)",
                max_prep,
                minimum=5,
                maximum=240,
                input_fn=input_fn,
            )
        if args.use is None:
            raw_leftovers = _prompt_text(
                "Restes à écouler (séparés par des virgules, optionnel)",
                "",
                input_fn=input_fn,
            )
            leftovers = _parse_csv_items(raw_leftovers)

    try:
        constraints = MealConstraints(
            recipe_count=recipe_count,
            servings=servings,
            max_prep_minutes=max_prep,
            month=datetime.now().month,
            region=prefs.region,
            leftovers=leftovers,
            vegetarian=prefs.vegetarian,
            gluten_free=prefs.gluten_free,
        )
    except ValidationError as exc:
        print(
            f"Paramètres invalides : {_format_validation_error(exc)}",
            file=sys.stderr,
        )
        return 1

    resolved_planner = planner or GeminiRecipePlanner(api_key=api_key)

    try:
        if interactive:
            selection = _select_recipes_interactively(
                constraints=constraints,
                prefs=prefs,
                prefs_store=resolved_prefs_store,
                history_store=resolved_history_store,
                planner=resolved_planner,
                input_fn=input_fn,
            )
            if selection is None:
                return 0
            batch, prefs = selection
        else:
            LOGGER.info("Génération de %d recettes en cours...", constraints.recipe_count)
            batch = resolved_planner.generate(
                constraints,
                prefs,
                recent_titles=resolved_history_store.recent_titles(),
            )
    except PlannerError as exc:
        print(f"Échec de génération des recettes : {exc}", file=sys.stderr)
        return 1
    except ValidationError as exc:
        print(
            f"Erreur dans le fichier d'historique ({resolved_history_store.path}) : "
            f"{_format_validation_error(exc)}",
            file=sys.stderr,
        )
        return 1

    if args.include_occasional:
        requested_occasional = [
            item for raw in args.include_occasional for item in _parse_csv_items(raw)
        ]
        selected_occasional_items = _resolve_occasional_items_from_cli(
            prefs.occasional_items,
            requested_occasional,
        )
    elif interactive:
        selected_occasional_items = _select_occasional_items_interactively(
            prefs.occasional_items,
            input_fn=input_fn,
        )
    else:
        selected_occasional_items = []

    shopping_list = DeterministicShoppingAggregator().build_shopping_list(
        batch,
        prefs,
        extra_items=selected_occasional_items,
    )

    try:
        resolved_notifier.send_recipes(batch)
        resolved_notifier.send_shopping_list(shopping_list)
    except NotificationError as exc:
        print(f"Échec d'envoi des notifications : {exc}", file=sys.stderr)
        return 1

    try:
        resolved_history_store.append_batch(batch)
    except ValidationError as exc:
        print(
            f"Erreur dans le fichier d'historique ({resolved_history_store.path}) : "
            f"{_format_validation_error(exc)}",
            file=sys.stderr,
        )
        return 1

    if args.nutrition:
        print(
            "Info : le module nutritionnel (src/meal_planner/nutrition.py) n'est pas encore implémenté.",
            file=sys.stderr,
        )

    if interactive:
        _prompt_text("Appuyez sur Entrée pour quitter", "", input_fn=input_fn)

    return 0


if __name__ == "__main__":
    _reexec_in_venv_if_needed()
    raise SystemExit(main())
