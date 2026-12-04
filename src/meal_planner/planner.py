"""Générateur de lots de recettes végétariennes de saison via l'API Gemini."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from meal_planner.aggregator import _fold_french_chars, _singularize_fr_token
from meal_planner.contracts import MealConstraints, Recipe, RecipeBatch, UserPreferences

_GEMINI_ENDPOINT_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_MAX_NETWORK_RETRIES = 2
DEFAULT_BACKOFF_SECONDS = 1.0
_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})

_logger = logging.getLogger(__name__)

_FRENCH_MONTHS: dict[int, str] = {
    1: "janvier",
    2: "février",
    3: "mars",
    4: "avril",
    5: "mai",
    6: "juin",
    7: "juillet",
    8: "août",
    9: "septembre",
    10: "octobre",
    11: "novembre",
    12: "décembre",
}

_NON_VEGETARIAN_TERMS: tuple[str, ...] = (
    # Viandes et volailles
    "viande",
    "bœuf",
    "boeuf",
    "steak",
    "bifteck",
    "entrecôte",
    "entrecote",
    "bavette",
    "rumsteck",
    "viande hachée",
    "steak haché",
    "bœuf haché",
    "boeuf hache",
    "veau",
    "fond de veau",
    "porc",
    "échine",
    "côtelette",
    "cotelette",
    "filet mignon",
    "agneau",
    "gigot",
    "mouton",
    "lapin",
    "canard",
    "magret",
    "confit de canard",
    "graisse de canard",
    "poulet",
    "poule",
    "volaille",
    "dinde",
    "dindonneau",
    "pintade",
    "caille",
    "pigeon",
    "oie",
    "foie gras",
    "gibier",
    "chevreuil",
    "sanglier",
    "biche",
    # Charcuterie
    "charcuterie",
    "jambon",
    "lardon",
    "lardons",
    "lard",
    "bacon",
    "pancetta",
    "guanciale",
    "chorizo",
    "saucisse",
    "saucisses",
    "saucisson",
    "merguez",
    "chipolata",
    "boudin",
    "andouille",
    "andouillette",
    "rillettes",
    "mortadelle",
    "salami",
    "coppa",
    "bresaola",
    "knacki",
    "saindoux",
    # Poissons et fruits de mer
    "poisson",
    "saumon",
    "thon",
    "cabillaud",
    "morue",
    "colin",
    "merlu",
    "lieu",
    "truite",
    "sardine",
    "sardines",
    "maquereau",
    "hareng",
    "anchois",
    "dorade",
    "daurade",
    "bar",
    "loup de mer",
    "sole",
    "turbot",
    "lotte",
    "raie",
    "rouget",
    "espadon",
    "flétan",
    "fletan",
    "églefin",
    "eglefin",
    "haddock",
    "pangasius",
    "tilapia",
    "perche",
    "brochet",
    "sandre",
    "carpe",
    "anguille",
    "surimi",
    "tarama",
    "caviar",
    "œufs de lump",
    "oeufs de lump",
    "crevette",
    "crevettes",
    "gambas",
    "langoustine",
    "homard",
    "langouste",
    "crabe",
    "tourteau",
    "araignée de mer",
    "écrevisse",
    "ecrevisse",
    "moule",
    "moules",
    "huître",
    "huîtres",
    "huitre",
    "huitres",
    "saint-jacques",
    "pétoncle",
    "petoncle",
    "palourde",
    "bulot",
    "bigorneau",
    "calamar",
    "calamars",
    "encornet",
    "seiche",
    "poulpe",
    "fruits de mer",
    # Dérivés animaux non végétariens
    "gélatine",
    "gelatine",
    "bouillon de bœuf",
    "bouillon de boeuf",
    "bouillon de poulet",
    "bouillon de volaille",
    "fond de volaille",
    "nuoc-mâm",
    "nuoc mam",
    "sauce poisson",
    "sauce huître",
    "sauce huitre",
)

def _normalize_for_matching(text: str) -> str:
    """Normalise un texte (casse, ligatures, accents, singulier/pluriel) pour la détection de termes."""
    folded = _fold_french_chars(" ".join(text.split()).lower())
    return re.sub(r"\w+", lambda m: _singularize_fr_token(m.group(0)), folded)


def _build_terms_pattern(terms: Sequence[str]) -> re.Pattern[str] | None:
    """Compile une regex sur termes normalisés avec frontières de mots."""
    cleaned = [
        normalized
        for term in terms
        if (normalized := _normalize_for_matching(term))
    ]
    if not cleaned:
        return None
    escaped = "|".join(
        re.escape(term) for term in sorted(set(cleaned), key=len, reverse=True)
    )
    return re.compile(rf"(?<!\w)(?:{escaped})(?!\w)")


def _compile_required_terms_pattern(terms: Sequence[str]) -> re.Pattern[str]:
    """Compile une regex non vide sur termes normalisés."""
    pattern = _build_terms_pattern(terms)
    if pattern is None:
        raise ValueError("La liste de termes ne peut pas être vide.")
    return pattern


# Frontières de mots sur texte normalisé pour gérer accents, ligatures et pluriels
# sans faux positifs (ex. « poireau » vs « porc »).
_NON_VEGETARIAN_PATTERN: re.Pattern[str] = _compile_required_terms_pattern(_NON_VEGETARIAN_TERMS)
# « pâté » / « pâtés » gardent l'accent aigu pour ne pas confondre avec « pâte(s) ».
_NON_VEGETARIAN_ACCENTED_PATTERN = re.compile(r"(?<!\w)p[aâ]tés?(?!\w)", re.IGNORECASE)

_GLUTEN_TERMS: tuple[str, ...] = (
    # Céréales contenant du gluten
    "blé",
    "ble",
    "froment",
    "épeautre",
    "epeautre",
    "petit épeautre",
    "petit epeautre",
    "kamut",
    "seigle",
    "orge",
    "malt",
    "triticale",
    "boulgour",
    "bulgur",
    "couscous",
    "semoule",
    "semoule de blé",
    "semoule de ble",
    "ébly",
    "ebly",
    "freekeh",
    # Farines, pains, pâtes et panures classiques
    "farine de blé",
    "farine de ble",
    "farine t45",
    "farine t55",
    "farine t65",
    "farine t80",
    "farine complète",
    "farine complete",
    "farine blanche",
    "farine fluide",
    "chapelure",
    "panko",
    "croûtons",
    "croutons",
    "pain",
    "baguette",
    "pain de mie",
    "pain complet",
    "pain pita",
    "pita",
    "naan",
    "tortilla de blé",
    "tortilla de ble",
    "wrap",
    "wraps",
    "brioche",
    "pâte feuilletée",
    "pate feuilletee",
    "pâte brisée",
    "pate brisee",
    "pâte sablée",
    "pate sablee",
    "pâte à pizza",
    "pate a pizza",
    "pâte à tarte",
    "pate a tarte",
    "spaghetti",
    "spaghettis",
    "penne",
    "tagliatelle",
    "tagliatelles",
    "fusilli",
    "macaroni",
    "macaronis",
    "lasagne",
    "lasagnes",
    "ravioli",
    "raviolis",
    "gnocchi",
    "gnocchis",
    "nouilles de blé",
    "nouilles de ble",
    "nouilles udon",
    "udon",
    "ramen",
    "soba",
    "orzo",
    "coquillettes",
    "farfalle",
    "rigatoni",
    "linguine",
    "vermicelles de blé",
    "vermicelles de ble",
    # Protéines et condiments contenant du gluten
    "seitan",
    "sauce soja",
    "bière",
    "biere",
)

_GLUTEN_PATTERN: re.Pattern[str] = _compile_required_terms_pattern(_GLUTEN_TERMS)
# « pâtes » reste vérifié au pluriel uniquement pour éviter de bloquer « pâte de curry/miso ».
_GLUTEN_PASTA_PATTERN = re.compile(r"(?<!\w)pates(?!\w)")

# Expressions explicitement sans gluten à ne pas rejeter comme faux positifs.
_GLUTEN_FREE_EXEMPT_PATTERN = re.compile(r"\bsans\s+gluten\b", re.IGNORECASE)
_BUCKWHEAT_PATTERN = re.compile(r"\bbl[eé]\s+noir\b", re.IGNORECASE)

_RECIPE_BATCH_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "recipes": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "title": {"type": "STRING"},
                    "prep_minutes": {"type": "INTEGER"},
                    "servings": {"type": "INTEGER"},
                    "ingredients": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "name": {"type": "STRING"},
                                "quantity": {"type": "NUMBER"},
                                "unit": {
                                    "type": "STRING",
                                    "enum": [
                                        "g",
                                        "kg",
                                        "ml",
                                        "cl",
                                        "l",
                                        "piece",
                                        "cas",
                                        "cac",
                                        "pincee",
                                    ],
                                },
                                "aisle": {
                                    "type": "STRING",
                                    "enum": [
                                        "fruits_legumes",
                                        "frais",
                                        "epicerie_salee",
                                        "epicerie_sucree",
                                        "boulangerie",
                                        "surgeles",
                                        "boissons",
                                        "autre",
                                    ],
                                },
                            },
                            "required": ["name", "quantity", "unit", "aisle"],
                        },
                    },
                    "steps": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                    "protein_sources": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                    "source_url": {"type": "STRING", "nullable": True},
                    "tags": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                },
                "required": [
                    "title",
                    "prep_minutes",
                    "servings",
                    "ingredients",
                    "steps",
                    "protein_sources",
                    "tags",
                ],
            },
        },
    },
    "required": ["recipes"],
}


class PlannerError(RuntimeError):
    """Erreur lors de la génération ou validation d'un lot de recettes."""


def _sanitize_secret(message: str, secret: str | None) -> str:
    """Masque toute occurrence de la clé API dans un message d'erreur."""
    if not secret:
        return message
    return message.replace(secret, "[REDACTED]")


def _extract_grounding_urls(candidate: dict[str, Any]) -> list[str]:
    """Extrait les URLs web uniques depuis `groundingMetadata.groundingChunks`."""
    metadata = candidate.get("groundingMetadata")
    if not isinstance(metadata, dict):
        return []
    chunks = metadata.get("groundingChunks")
    if not isinstance(chunks, list):
        return []

    urls: list[str] = []
    seen: set[str] = set()
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        web = chunk.get("web")
        if not isinstance(web, dict):
            continue
        uri = web.get("uri")
        if isinstance(uri, str):
            cleaned = uri.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                urls.append(cleaned)
    return urls


def _find_non_vegetarian_violations(recipes: list[Recipe]) -> list[str]:
    """Retourne les mentions non-végétariennes détectées dans les recettes."""
    violations: list[str] = []
    for recipe in recipes:
        fields: list[str] = [
            recipe.title,
            *(ingredient.name for ingredient in recipe.ingredients),
            *recipe.tags,
            *recipe.protein_sources,
        ]
        for text in fields:
            match = _NON_VEGETARIAN_ACCENTED_PATTERN.search(text) or _NON_VEGETARIAN_PATTERN.search(
                _normalize_for_matching(text)
            )
            if match:
                violations.append(f"{recipe.title}: « {match.group(0)} » dans « {text} »")
    return violations


def _find_gluten_violations(recipes: list[Recipe]) -> list[str]:
    """Retourne les mentions contenant du gluten détectées dans les recettes."""
    violations: list[str] = []
    for recipe in recipes:
        fields: list[str] = [
            recipe.title,
            *(ingredient.name for ingredient in recipe.ingredients),
            *recipe.tags,
            *recipe.protein_sources,
        ]
        for text in fields:
            if _GLUTEN_FREE_EXEMPT_PATTERN.search(text):
                continue
            cleaned = _BUCKWHEAT_PATTERN.sub("", text).strip()
            folded = _fold_french_chars(" ".join(cleaned.split()).lower())
            if folded == "farine":
                violations.append(f"{recipe.title}: « farine » (non précisée sans gluten)")
                continue
            match = _GLUTEN_PASTA_PATTERN.search(folded) or _GLUTEN_PATTERN.search(
                _normalize_for_matching(cleaned)
            )
            if match:
                violations.append(f"{recipe.title}: « {match.group(0)} » dans « {text} »")
    return violations


def _find_banned_ingredient_violations(
    recipes: list[Recipe],
    banned_ingredients: list[str],
) -> list[str]:
    """Retourne les ingrédients bannis détectés dans les recettes."""
    pattern = _build_terms_pattern(banned_ingredients)
    if pattern is None:
        return []
    violations: list[str] = []
    for recipe in recipes:
        for ingredient in recipe.ingredients:
            match = pattern.search(_normalize_for_matching(ingredient.name))
            if match:
                violations.append(
                    f"{recipe.title}: ingrédient banni « {match.group(0)} » dans « {ingredient.name} »"
                )
    return violations


def _find_banned_dish_violations(
    recipes: list[Recipe],
    banned_dishes: list[str],
) -> list[str]:
    """Retourne les plats bannis détectés dans les titres ou tags des recettes."""
    pattern = _build_terms_pattern(banned_dishes)
    if pattern is None:
        return []
    violations: list[str] = []
    for recipe in recipes:
        for text in (recipe.title, *recipe.tags):
            match = pattern.search(_normalize_for_matching(text))
            if match:
                violations.append(
                    f"{recipe.title}: plat banni « {match.group(0)} » dans « {text} »"
                )
    return violations


def _find_prep_time_violations(
    recipes: list[Recipe],
    max_prep_minutes: int,
) -> list[str]:
    """Retourne les recettes dépassant le temps de préparation maximum autorisé."""
    violations: list[str] = []
    for recipe in recipes:
        if recipe.prep_minutes > max_prep_minutes:
            violations.append(
                f"{recipe.title}: {recipe.prep_minutes} min > max {max_prep_minutes} min"
            )
    return violations


def _build_prompt(
    constraints: MealConstraints,
    preferences: UserPreferences,
    recent_titles: list[str] | None,
    retry_feedback: str | None = None,
) -> str:
    """Construit le prompt utilisateur injectant saison, contraintes et préférences."""
    month_name = _FRENCH_MONTHS.get(constraints.month, str(constraints.month))
    region = constraints.region or preferences.region
    is_vegetarian = constraints.vegetarian or preferences.vegetarian
    is_gluten_free = constraints.gluten_free or preferences.gluten_free

    lines: list[str] = [
        f"Génère un lot de {constraints.recipe_count} recettes de saison en français.",
        f"- Mois courant : {month_name}",
        f"- Région : {region}",
        f"- Nombre de portions par recette : {constraints.servings}",
        f"- Temps de préparation maximum : {constraints.max_prep_minutes} minutes",
    ]

    if is_vegetarian:
        lines.append(
            "- Régime STRICTEMENT végétarien : aucune viande, volaille, charcuterie, "
            "poisson, fruit de mer, bouillon carné ou gélatine animale."
        )

    if is_gluten_free:
        lines.append(
            "- Régime STRICTEMENT sans gluten : aucun blé, froment, épeautre, kamut, "
            "seigle, orge, malt, seitan, couscous, boulgour, pâtes/pain/farine de blé, "
            "chapelure ou sauce soja classique (privilégier riz, quinoa, sarrasin, maïs, "
            "pommes de terre, légumineuses, tamari ou mention explicite « sans gluten »)."
        )

    lines.append("- Varie explicitement les sources de protéines sur le lot.")
    lines.append(
        "- Utilise la recherche Google pour sourcer de vraies recettes existantes "
        "et renseigne `source_url`."
    )

    if preferences.dietary_notes:
        lines.append(f"- Notes alimentaires : {', '.join(preferences.dietary_notes)}")
    if preferences.banned_ingredients:
        lines.append(
            f"- Ingrédients bannis (à exclure absolument) : {', '.join(preferences.banned_ingredients)}"
        )
    if preferences.banned_dishes:
        lines.append(
            f"- Plats bannis (à exclure absolument) : {', '.join(preferences.banned_dishes)}"
        )
    if preferences.favorite_dishes:
        lines.append(
            f"- Plats appréciés (sources d'inspiration possibles) : {', '.join(preferences.favorite_dishes)}"
        )
    if recent_titles:
        lines.append(
            f"- Recettes récentes à éviter pour varier : {', '.join(recent_titles)}"
        )
    if constraints.leftovers:
        lines.append(
            f"- Restes/ingrédients à écouler en priorité : {', '.join(constraints.leftovers)}"
        )

    if preferences.profile_markdown:
        lines.append("")
        lines.append("Profil culinaire de l'utilisateur :")
        lines.append(preferences.profile_markdown)

    if retry_feedback:
        lines.append("")
        lines.append(f"Correction impérative suite au rejet précédent : {retry_feedback}")

    return "\n".join(lines)


class GeminiRecipePlanner:
    """Implémentation de `RecipePlanner` utilisant l'API Gemini `generateContent`."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        max_retries: int = 2,
        timeout_seconds: float | None = None,
        max_network_retries: int = DEFAULT_MAX_NETWORK_RETRIES,
        backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._api_key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        resolved_model = model.strip() if isinstance(model, str) and model.strip() else ""
        self._model = resolved_model or os.environ.get("GEMINI_MODEL", "").strip() or "gemini-4-hydrogen"
        self._max_retries = max(0, max_retries)
        self._timeout_seconds = self._resolve_timeout(timeout_seconds)
        self._max_network_retries = max(0, max_network_retries)
        self._backoff_seconds = max(0.0, backoff_seconds)
        self._sleep = sleep or time.sleep

    @staticmethod
    def _resolve_timeout(timeout_seconds: float | None) -> float:
        if timeout_seconds is not None:
            if isinstance(timeout_seconds, bool) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
                raise PlannerError("timeout_seconds doit être un nombre strictement positif.")
            return float(timeout_seconds)
        raw_env = os.environ.get("GEMINI_TIMEOUT", "").strip()
        if not raw_env:
            return DEFAULT_TIMEOUT_SECONDS
        try:
            parsed = float(raw_env)
        except ValueError as exc:
            raise PlannerError(f"GEMINI_TIMEOUT invalide : {raw_env!r}") from exc
        if not math.isfinite(parsed) or parsed <= 0:
            raise PlannerError(f"GEMINI_TIMEOUT doit être strictement positif : {raw_env!r}")
        return parsed

    def _resolve_api_key(self) -> str:
        key = self._api_key or os.environ.get("GEMINI_API_KEY", "").strip()
        if not key:
            raise PlannerError(
                "Clé API Gemini manquante : définissez GEMINI_API_KEY dans l'environnement."
            )
        return key

    def _call_gemini(self, prompt: str, api_key: str) -> dict[str, Any]:
        url = _GEMINI_ENDPOINT_TEMPLATE.format(model=self._model)
        payload: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": prompt}],
                }
            ],
            "tools": [{"google_search": {}}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": _RECIPE_BATCH_SCHEMA,
            },
        }
        data = json.dumps(payload).encode("utf-8")

        raw = ""
        for attempt in range(self._max_network_retries + 1):
            request = urllib.request.Request(
                url,
                data=data,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                    raw = response.read().decode("utf-8")
                break
            except urllib.error.HTTPError as exc:
                raw_err = ""
                if exc.fp is not None:
                    try:
                        raw_err = exc.read().decode("utf-8", errors="replace")
                    except OSError:
                        raw_err = ""
                try:
                    exc.close()
                except Exception:
                    pass
                detail = str(exc.reason or exc)
                if raw_err:
                    try:
                        err_json = json.loads(raw_err)
                        if isinstance(err_json, dict) and isinstance(err_json.get("error"), dict):
                            api_msg = err_json["error"].get("message")
                            if isinstance(api_msg, str) and api_msg.strip():
                                detail = f"{detail} — {api_msg.strip()}"
                    except json.JSONDecodeError:
                        detail = f"{detail} — {raw_err.strip()}"
                safe_reason = _sanitize_secret(detail, api_key)
                if exc.code in _RETRYABLE_HTTP_CODES and attempt < self._max_network_retries:
                    delay = self._backoff_seconds * (2**attempt)
                    _logger.warning(
                        "Erreur HTTP transitoire %s sur Gemini (tentative %d/%d), nouvelle tentative dans %.1fs.",
                        exc.code,
                        attempt + 1,
                        self._max_network_retries + 1,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise PlannerError(
                    f"Erreur HTTP {exc.code} lors de l'appel à l'API Gemini ({self._model}) : {safe_reason}"
                ) from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                is_tls_cert_err = isinstance(exc, urllib.error.URLError) and isinstance(
                    exc.reason, ssl.SSLCertVerificationError
                )
                safe_msg = _sanitize_secret(str(exc), api_key)
                if not is_tls_cert_err and attempt < self._max_network_retries:
                    delay = self._backoff_seconds * (2**attempt)
                    _logger.warning(
                        "Erreur réseau/timeout Gemini (tentative %d/%d) : %s — nouvelle tentative dans %.1fs.",
                        attempt + 1,
                        self._max_network_retries + 1,
                        safe_msg,
                        delay,
                    )
                    self._sleep(delay)
                    continue
                raise PlannerError(
                    f"Erreur réseau lors de l'appel à l'API Gemini : {safe_msg}"
                ) from None

        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise PlannerError(f"Réponse HTTP Gemini non-JSON : {exc}") from None

        if not isinstance(parsed, dict):
            raise PlannerError("Réponse Gemini invalide : objet JSON attendu.")
        return parsed

    def _parse_response(
        self,
        response_data: dict[str, Any],
        constraints: MealConstraints,
        *,
        vegetarian: bool = False,
        gluten_free: bool = False,
        preferences: UserPreferences | None = None,
    ) -> RecipeBatch:
        candidates = response_data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("Aucun candidat retourné par Gemini.")

        candidate = candidates[0]
        if not isinstance(candidate, dict):
            raise ValueError("Format de candidat Gemini invalide.")

        content = candidate.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or not parts:
            raise ValueError("Contenu Gemini vide.")

        text_chunks = [
            part["text"]
            for part in parts
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        raw_text = "".join(text_chunks).strip()
        if not raw_text:
            raise ValueError("Texte JSON absent de la réponse Gemini.")

        decoded = json.loads(raw_text)
        if not isinstance(decoded, dict) or not isinstance(decoded.get("recipes"), list):
            raise ValueError("Le JSON retourné doit contenir une liste 'recipes'.")

        grounding_urls = _extract_grounding_urls(candidate)
        recipes_payload: list[dict[str, Any]] = []
        for idx, raw_recipe in enumerate(decoded["recipes"]):
            if not isinstance(raw_recipe, dict):
                raise ValueError("Chaque recette doit être un objet JSON.")
            recipe_dict = dict(raw_recipe)
            source_url = recipe_dict.get("source_url")
            if (not isinstance(source_url, str) or not source_url.strip()) and grounding_urls:
                recipe_dict["source_url"] = grounding_urls[idx % len(grounding_urls)]
            recipes_payload.append(recipe_dict)

        batch = RecipeBatch(
            generated_at=datetime.now(UTC),
            constraints=constraints,
            recipes=[Recipe.model_validate(item) for item in recipes_payload],
        )

        errors: list[str] = []

        if vegetarian or constraints.vegetarian or (preferences is not None and preferences.vegetarian):
            non_veg = _find_non_vegetarian_violations(batch.recipes)
            if non_veg:
                errors.append(
                    "Recettes non-végétariennes détectées : " + "; ".join(non_veg)
                )

        if gluten_free or constraints.gluten_free or (preferences is not None and preferences.gluten_free):
            gluten_violations = _find_gluten_violations(batch.recipes)
            if gluten_violations:
                errors.append(
                    "Recettes contenant du gluten détectées : " + "; ".join(gluten_violations)
                )

        if preferences is not None:
            banned_ing = _find_banned_ingredient_violations(
                batch.recipes, preferences.banned_ingredients
            )
            if banned_ing:
                errors.append(
                    "Ingrédients bannis détectés : " + "; ".join(banned_ing)
                )
            banned_dish = _find_banned_dish_violations(
                batch.recipes, preferences.banned_dishes
            )
            if banned_dish:
                errors.append(
                    "Plats bannis détectés : " + "; ".join(banned_dish)
                )

        prep_violations = _find_prep_time_violations(
            batch.recipes, constraints.max_prep_minutes
        )
        if prep_violations:
            errors.append(
                "Temps de préparation dépassé : " + "; ".join(prep_violations)
            )

        if len(batch.recipes) != constraints.recipe_count:
            errors.append(
                f"Nombre de recettes incorrect : {len(batch.recipes)} reçue(s), "
                f"{constraints.recipe_count} attendue(s)."
            )

        if errors:
            raise ValueError(" | ".join(errors))

        return batch

    def generate(
        self,
        constraints: MealConstraints,
        preferences: UserPreferences,
        *,
        recent_titles: list[str] | None = None,
    ) -> RecipeBatch:
        """Génère un lot de recettes validé selon les contraintes et préférences."""
        api_key = self._resolve_api_key()
        last_error: str = "Erreur inconnue."
        retry_feedback: str | None = None

        for _attempt in range(self._max_retries + 1):
            prompt = _build_prompt(
                constraints,
                preferences,
                recent_titles,
                retry_feedback=retry_feedback,
            )
            response_data = self._call_gemini(prompt, api_key)
            try:
                return self._parse_response(
                    response_data,
                    constraints,
                    vegetarian=constraints.vegetarian or preferences.vegetarian,
                    gluten_free=constraints.gluten_free or preferences.gluten_free,
                    preferences=preferences,
                )
            except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                last_error = _sanitize_secret(str(exc), api_key)
                retry_feedback = last_error

        raise PlannerError(
            f"Échec de génération après {self._max_retries + 1} tentative(s) : {last_error}"
        )
