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
    source_url: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "title": title,
        "prep_minutes": 25,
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
    assert "protéines végétales" in prompt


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
