"""Tests unitaires isolés pour `meal_planner.planner`."""

from __future__ import annotations

import io
import json
import urllib.error
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from meal_planner.contracts import MealConstraints, UserPreferences
from meal_planner.planner import GeminiRecipePlanner, PlannerError


def _gemini_response(
    recipes: list[dict[str, Any]],
    grounding_urls: list[str] | None = None,
) -> MagicMock:
    """Construit une fausse réponse HTTP `urllib.request.urlopen`."""
    candidate: dict[str, Any] = {
        "content": {
            "parts": [
                {"text": json.dumps({"recipes": recipes})},
            ]
        }
    }
    if grounding_urls is not None:
        candidate["groundingMetadata"] = {
            "groundingChunks": [
                {"web": {"uri": url, "title": "Recette"}} for url in grounding_urls
            ]
        }
    raw_bytes = json.dumps({"candidates": [candidate]}).encode("utf-8")
    mock_resp = MagicMock()
    mock_resp.read.return_value = raw_bytes
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False
    return mock_resp


def _veg_recipe(
    title: str = "Curry de lentilles corail et poireaux",
    *,
    ingredient_name: str = "lentilles corail",
    prep_minutes: int = 25,
    source_url: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "title": title,
        "prep_minutes": prep_minutes,
        "servings": 2,
        "ingredients": [
            {
                "name": ingredient_name,
                "quantity": 200,
                "unit": "g",
                "aisle": "epicerie_salee",
            },
            {
                "name": "poireau",
                "quantity": 2,
                "unit": "piece",
                "aisle": "fruits_legumes",
            },
        ],
        "steps": ["Couper les poireaux.", "Cuire avec les lentilles."],
        "protein_sources": ["légumineuses"],
        "source_url": source_url,
        "tags": tags or ["végétarien", "saison"],
    }


def _has_additional_properties(obj: Any) -> bool:
    if isinstance(obj, dict):
        if "additionalProperties" in obj:
            return True
        return any(_has_additional_properties(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_additional_properties(item) for item in obj)
    return False


def test_generate_sends_expected_payload_and_extracts_grounding_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "secret-test-key")
    constraints = MealConstraints(
        recipe_count=2,
        servings=3,
        max_prep_minutes=35,
        month=11,
        region="Bretagne",
        leftovers=["courge", "pois chiches"],
        vegetarian=True,
    )
    preferences = UserPreferences(
        dietary_notes=["peu salé"],
        banned_ingredients=["coriandre"],
        banned_dishes=["soupe à l'oignon"],
        favorite_dishes=["dahl"],
    )

    fake_resp = _gemini_response(
        [
            _veg_recipe("Dahl de lentilles", source_url=None),
            _veg_recipe("Gratin de courge", source_url="https://exemple.fr/courge"),
        ],
        grounding_urls=["https://marmiton.org/dahl", "https://750g.com/courge"],
    )

    with patch("urllib.request.urlopen", return_value=fake_resp) as mock_urlopen:
        planner = GeminiRecipePlanner(model="gemini-2.5-flash")
        batch = planner.generate(
            constraints,
            preferences,
            recent_titles=["Risotto aux champignons"],
        )

    assert len(batch.recipes) == 2
    assert batch.recipes[0].source_url == "https://marmiton.org/dahl"
    assert batch.recipes[1].source_url == "https://exemple.fr/courge"

    req = mock_urlopen.call_args.args[0]
    assert "gemini-2.5-flash:generateContent" in req.full_url
    assert req.get_header("X-goog-api-key") == "secret-test-key"

    payload = json.loads(req.data.decode("utf-8"))
    assert payload["tools"] == [{"google_search": {}}]
    gen_cfg = payload["generationConfig"]
    assert gen_cfg["responseMimeType"] == "application/json"
    assert not _has_additional_properties(gen_cfg["responseSchema"])

    prompt = payload["contents"][0]["parts"][0]["text"]
    assert "novembre" in prompt
    assert "Bretagne" in prompt
    assert "2 recettes" in prompt
    assert "3" in prompt
    assert "35 minutes" in prompt
    assert "coriandre" in prompt
    assert "soupe à l'oignon" in prompt
    assert "dahl" in prompt
    assert "Risotto aux champignons" in prompt
    assert "courge" in prompt
    assert "pois chiches" in prompt
    assert "STRICTEMENT végétarien" in prompt
    assert "sources de protéines" in prompt


def test_vegetarian_guardrail_rejects_and_retries_until_valid() -> None:
    constraints = MealConstraints(recipe_count=1, month=4, vegetarian=True)
    preferences = UserPreferences()

    bad_resp = _gemini_response(
        [_veg_recipe("Salade tiède", ingredient_name="lardons fumés")]
    )
    good_resp = _gemini_response(
        [_veg_recipe("Pâtes au confit d'oignon et œuf à la coque", ingredient_name="poireau")]
    )

    with patch("urllib.request.urlopen", side_effect=[bad_resp, good_resp]) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=2)
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 2
    assert batch.recipes[0].title == "Pâtes au confit d'oignon et œuf à la coque"


def test_vegetarian_guardrail_fails_after_max_retries() -> None:
    constraints = MealConstraints(recipe_count=1, month=6, vegetarian=True)
    preferences = UserPreferences()

    bad_responses = [
        _gemini_response([_veg_recipe("Wok de légumes", ingredient_name="filet de poulet")]),
        _gemini_response([_veg_recipe("Pavé de saumon rôti", ingredient_name="saumon")]),
        _gemini_response([_veg_recipe("Quiche", tags=["charcuterie"])]),
    ]

    with patch("urllib.request.urlopen", side_effect=bad_responses) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="secret-key-xyz", max_retries=2)
        with pytest.raises(PlannerError, match="Recettes non-végétariennes détectées"):
            planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 3


def test_api_key_is_masked_on_http_and_network_errors() -> None:
    constraints = MealConstraints(recipe_count=1, month=1)
    preferences = UserPreferences()
    secret = "AIzaSySecretKey12345"

    http_err = urllib.error.HTTPError(
        url=f"https://example.com?key={secret}",
        code=403,
        msg=f"Forbidden for key={secret}",
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(b""),
    )
    with patch("urllib.request.urlopen", side_effect=http_err):
        planner = GeminiRecipePlanner(api_key=secret)
        with pytest.raises(PlannerError) as exc_info:
            planner.generate(constraints, preferences)
    assert secret not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)

    net_err = urllib.error.URLError(f"Connection failed with token {secret}")
    with patch("urllib.request.urlopen", side_effect=net_err):
        planner = GeminiRecipePlanner(api_key=secret)
        with pytest.raises(PlannerError) as exc_info:
            planner.generate(constraints, preferences)
    assert secret not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


def test_missing_api_key_raises_planner_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    planner = GeminiRecipePlanner()
    with pytest.raises(PlannerError, match="GEMINI_API_KEY"):
        planner.generate(MealConstraints(month=3), UserPreferences())


def test_network_timeout_retries_then_succeeds() -> None:
    constraints = MealConstraints(recipe_count=1, month=11)
    preferences = UserPreferences()
    good_resp = _gemini_response([_veg_recipe("Velouté de potimarron")])
    sleep_delays: list[float] = []

    with patch(
        "urllib.request.urlopen",
        side_effect=[TimeoutError("The read operation timed out"), good_resp],
    ) as mock_urlopen:
        planner = GeminiRecipePlanner(
            api_key="test-key",
            max_network_retries=2,
            backoff_seconds=0.5,
            sleep=sleep_delays.append,
        )
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 2
    assert mock_urlopen.call_args.kwargs["timeout"] == 120.0
    assert sleep_delays == [0.5]
    assert batch.recipes[0].title == "Velouté de potimarron"


def test_gemini_timeout_env_var_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_TIMEOUT", "180")
    planner = GeminiRecipePlanner(api_key="test-key")
    assert planner._timeout_seconds == 180.0

    monkeypatch.setenv("GEMINI_TIMEOUT", "not-a-number")
    with pytest.raises(PlannerError, match="GEMINI_TIMEOUT"):
        GeminiRecipePlanner(api_key="test-key")


def test_preferences_vegetarian_and_profile_markdown_are_injected_and_enforced() -> None:
    constraints = MealConstraints(recipe_count=1, month=5, vegetarian=False)
    preferences = UserPreferences(
        vegetarian=True,
        profile_markdown="Matériel : poêle et four uniquement.\nSources : Marmiton.",
    )
    bad_resp = _gemini_response([_veg_recipe("Riz au poulet", ingredient_name="poulet")])
    good_resp = _gemini_response([_veg_recipe("Poêlée de pois chiches")])

    with patch("urllib.request.urlopen", side_effect=[bad_resp, good_resp]) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=2)
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 2
    sent_payload = json.loads(mock_urlopen.call_args_list[0].args[0].data.decode("utf-8"))
    sent_prompt = sent_payload["contents"][0]["parts"][0]["text"]
    assert "Régime STRICTEMENT végétarien" in sent_prompt
    assert "Profil culinaire de l'utilisateur :" in sent_prompt
    assert "Matériel : poêle et four uniquement." in sent_prompt
    assert batch.recipes[0].title == "Poêlée de pois chiches"


def _extract_prompt(mock_urlopen: MagicMock, call_index: int) -> str:
    req = mock_urlopen.call_args_list[call_index].args[0]
    payload = json.loads(req.data.decode("utf-8"))
    return str(payload["contents"][0]["parts"][0]["text"])


def test_banned_ingredients_triggers_retry_with_feedback_then_succeeds() -> None:
    constraints = MealConstraints(recipe_count=1, month=11)
    preferences = UserPreferences(banned_ingredients=["coriandre"])

    bad_resp = _gemini_response(
        [_veg_recipe("Curry parfumé", ingredient_name="coriandre fraîche")]
    )
    good_resp = _gemini_response(
        [_veg_recipe("Curry doux aux lentilles", ingredient_name="lentilles corail")]
    )

    with patch("urllib.request.urlopen", side_effect=[bad_resp, good_resp]) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=2)
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 2
    retry_prompt = _extract_prompt(mock_urlopen, 1)
    assert "Correction impérative suite au rejet précédent" in retry_prompt
    assert "Ingrédients bannis détectés" in retry_prompt
    assert "coriandre" in retry_prompt
    assert batch.recipes[0].title == "Curry doux aux lentilles"


def test_banned_ingredients_raises_planner_error_after_max_retries() -> None:
    constraints = MealConstraints(recipe_count=1, month=11)
    preferences = UserPreferences(banned_ingredients=["coriandre"])

    bad_responses = [
        _gemini_response([_veg_recipe("Recette 1", ingredient_name="coriandre")]),
        _gemini_response([_veg_recipe("Recette 2", ingredient_name="coriandre moulue")]),
        _gemini_response([_veg_recipe("Recette 3", ingredient_name="feuilles de coriandre")]),
    ]

    with patch("urllib.request.urlopen", side_effect=bad_responses) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=2)
        with pytest.raises(PlannerError, match="Ingrédients bannis détectés"):
            planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 3


def test_banned_dishes_in_title_and_tags_triggers_retry_and_exhaustion() -> None:
    constraints = MealConstraints(recipe_count=1, month=11)
    preferences = UserPreferences(banned_dishes=["choucroute", "gratin dauphinois"])

    bad_title_resp = _gemini_response([_veg_recipe("Choucroute végétarienne")])
    bad_tag_resp = _gemini_response(
        [_veg_recipe("Pommes de terre au four", tags=["hiver", "gratin dauphinois"])]
    )
    good_resp = _gemini_response([_veg_recipe("Velouté de courge")])

    with patch(
        "urllib.request.urlopen",
        side_effect=[bad_title_resp, bad_tag_resp, good_resp],
    ) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=2)
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 3
    assert "Plats bannis détectés" in _extract_prompt(mock_urlopen, 1)
    assert "choucroute" in _extract_prompt(mock_urlopen, 1).lower()
    assert "Plats bannis détectés" in _extract_prompt(mock_urlopen, 2)
    assert "gratin dauphinois" in _extract_prompt(mock_urlopen, 2).lower()
    assert batch.recipes[0].title == "Velouté de courge"

    exhausted_responses = [
        _gemini_response([_veg_recipe("Choucroute alsacienne")]),
        _gemini_response([_veg_recipe("Plat chaud", tags=["choucroute"])]),
    ]
    with patch("urllib.request.urlopen", side_effect=exhausted_responses) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=1)
        with pytest.raises(PlannerError, match="Plats bannis détectés"):
            planner.generate(constraints, preferences)
    assert mock_urlopen.call_count == 2


def test_max_prep_minutes_violation_triggers_retry_and_exhaustion() -> None:
    constraints = MealConstraints(recipe_count=1, month=11, max_prep_minutes=30)
    preferences = UserPreferences()

    slow_resp = _gemini_response([_veg_recipe("Ragoût long", prep_minutes=45)])
    fast_resp = _gemini_response([_veg_recipe("Poêlée express", prep_minutes=20)])

    with patch("urllib.request.urlopen", side_effect=[slow_resp, fast_resp]) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=2)
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 2
    retry_prompt = _extract_prompt(mock_urlopen, 1)
    assert "Temps de préparation dépassé" in retry_prompt
    assert "45 min > max 30 min" in retry_prompt
    assert batch.recipes[0].title == "Poêlée express"

    always_slow = [
        _gemini_response([_veg_recipe("Plat 1", prep_minutes=40)]),
        _gemini_response([_veg_recipe("Plat 2", prep_minutes=50)]),
    ]
    with patch("urllib.request.urlopen", side_effect=always_slow) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=1)
        with pytest.raises(PlannerError, match="Temps de préparation dépassé"):
            planner.generate(constraints, preferences)
    assert mock_urlopen.call_count == 2


def test_recipe_count_mismatch_triggers_retry_and_exhaustion() -> None:
    constraints = MealConstraints(recipe_count=2, month=11)
    preferences = UserPreferences()

    too_few_resp = _gemini_response([_veg_recipe("Recette unique")])
    good_resp = _gemini_response([_veg_recipe("Recette 1"), _veg_recipe("Recette 2")])

    with patch("urllib.request.urlopen", side_effect=[too_few_resp, good_resp]) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=2)
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 2
    retry_prompt = _extract_prompt(mock_urlopen, 1)
    assert "Nombre de recettes incorrect" in retry_prompt
    assert "1 reçue(s), 2 attendue(s)" in retry_prompt
    assert len(batch.recipes) == 2

    always_wrong_count = [
        _gemini_response(
            [_veg_recipe("R1"), _veg_recipe("R2"), _veg_recipe("R3")]
        ),
        _gemini_response([_veg_recipe("R1")]),
    ]
    with patch("urllib.request.urlopen", side_effect=always_wrong_count) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=1)
        with pytest.raises(PlannerError, match="Nombre de recettes incorrect"):
            planner.generate(constraints, preferences)
    assert mock_urlopen.call_count == 2


def test_gluten_free_guardrail_rejects_and_allows_explicit_gf_alternatives() -> None:
    constraints = MealConstraints(recipe_count=1, month=11, gluten_free=False)
    preferences = UserPreferences(gluten_free=True)

    bad_resp = _gemini_response(
        [_veg_recipe("Tarte aux poireaux", ingredient_name="farine de blé")]
    )
    good_resp = _gemini_response(
        [
            _veg_recipe(
                "Galette de blé noir et pâtes sans gluten",
                ingredient_name="farine de riz",
                tags=["sans gluten", "saison"],
            )
        ]
    )

    with patch("urllib.request.urlopen", side_effect=[bad_resp, good_resp]) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=2)
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 2
    first_prompt = _extract_prompt(mock_urlopen, 0)
    assert "Régime STRICTEMENT sans gluten" in first_prompt
    retry_prompt = _extract_prompt(mock_urlopen, 1)
    assert "Recettes contenant du gluten détectées" in retry_prompt
    assert batch.recipes[0].title == "Galette de blé noir et pâtes sans gluten"


def test_gluten_free_guardrail_fails_after_max_retries_and_inactive_when_disabled() -> None:
    constraints = MealConstraints(recipe_count=1, month=11, gluten_free=True)
    preferences = UserPreferences()

    bad_responses = [
        _gemini_response([_veg_recipe("Couscous de légumes", ingredient_name="semoule")]),
        _gemini_response([_veg_recipe("Wok de légumes", ingredient_name="sauce soja")]),
    ]
    with patch("urllib.request.urlopen", side_effect=bad_responses) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=1)
        with pytest.raises(PlannerError, match="Recettes contenant du gluten détectées"):
            planner.generate(constraints, preferences)
    assert mock_urlopen.call_count == 2

    # Désactivé : les ingrédients avec gluten sont acceptés normalement.
    non_gf_constraints = MealConstraints(recipe_count=1, month=11, gluten_free=False)
    pasta_resp = _gemini_response([_veg_recipe("Pâtes au pesto", ingredient_name="spaghetti")])
    with patch("urllib.request.urlopen", return_value=pasta_resp) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=1)
        batch = planner.generate(non_gf_constraints, UserPreferences(gluten_free=False))
    assert mock_urlopen.call_count == 1
    assert "Régime STRICTEMENT sans gluten" not in _extract_prompt(mock_urlopen, 0)
    assert batch.recipes[0].title == "Pâtes au pesto"


def test_banned_ingredients_and_dishes_match_plurals_accents_and_ligatures() -> None:
    constraints = MealConstraints(recipe_count=1, month=11)
    preferences = UserPreferences(
        banned_ingredients=["poivron", "oeuf"],
        banned_dishes=["creme brulee"],
    )

    plural_resp = _gemini_response(
        [_veg_recipe("Poêlée colorée", ingredient_name="poivrons rouges")]
    )
    ligature_resp = _gemini_response(
        [_veg_recipe("Omelette", ingredient_name="œufs frais")]
    )
    accented_dish_resp = _gemini_response(
        [_veg_recipe("Crème brûlée salée", ingredient_name="lentilles corail")]
    )
    good_resp = _gemini_response(
        [_veg_recipe("Dahl de lentilles", ingredient_name="lentilles corail")]
    )

    with patch(
        "urllib.request.urlopen",
        side_effect=[plural_resp, ligature_resp, accented_dish_resp, good_resp],
    ) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=3)
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 4
    assert "Ingrédients bannis détectés" in _extract_prompt(mock_urlopen, 1)
    assert "Ingrédients bannis détectés" in _extract_prompt(mock_urlopen, 2)
    assert "Plats bannis détectés" in _extract_prompt(mock_urlopen, 3)
    assert batch.recipes[0].title == "Dahl de lentilles"


def test_vegetarian_guardrail_handles_plurals_and_avoids_pates_false_positive() -> None:
    constraints = MealConstraints(recipe_count=1, month=11, vegetarian=True)
    preferences = UserPreferences()

    plural_fish = _gemini_response([_veg_recipe("Poêlée marine", ingredient_name="saumons fumés")])
    plural_pate = _gemini_response([_veg_recipe("Assiette rustique", ingredient_name="pâtés en croûte")])
    safe_pasta = _gemini_response([_veg_recipe("Pâtes au pesto", ingredient_name="pâtes complètes")])

    with patch(
        "urllib.request.urlopen",
        side_effect=[plural_fish, plural_pate, safe_pasta],
    ) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=2)
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 3
    assert "Recettes non-végétariennes détectées" in _extract_prompt(mock_urlopen, 1)
    assert "Recettes non-végétariennes détectées" in _extract_prompt(mock_urlopen, 2)
    assert batch.recipes[0].title == "Pâtes au pesto"


def test_gluten_free_guardrail_handles_plurals_and_allows_curry_paste() -> None:
    constraints = MealConstraints(recipe_count=1, month=11, gluten_free=True)
    preferences = UserPreferences()

    plural_bread = _gemini_response([_veg_recipe("Tartines", ingredient_name="baguettes tradition")])
    plural_beer = _gemini_response([_veg_recipe("Mijoté", ingredient_name="bières blondes")])
    safe_curry = _gemini_response([_veg_recipe("Curry thaï", ingredient_name="pâte de curry rouge")])

    with patch(
        "urllib.request.urlopen",
        side_effect=[plural_bread, plural_beer, safe_curry],
    ) as mock_urlopen:
        planner = GeminiRecipePlanner(api_key="test-key", max_retries=2)
        batch = planner.generate(constraints, preferences)

    assert mock_urlopen.call_count == 3
    assert "Recettes contenant du gluten détectées" in _extract_prompt(mock_urlopen, 1)
    assert "Recettes contenant du gluten détectées" in _extract_prompt(mock_urlopen, 2)
    assert batch.recipes[0].title == "Curry thaï"
