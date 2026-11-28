"""Tests unitaires isolés pour le module notifier."""

from __future__ import annotations

import io
import json
import urllib.error
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from meal_planner.contracts import (
    Ingredient,
    MealConstraints,
    NutritionSummary,
    Recipe,
    RecipeBatch,
    ShoppingItem,
    ShoppingList,
)
from meal_planner.notifier import (
    TELEGRAM_MAX_MESSAGE_LENGTH,
    MarkdownBatchNotifier,
    NotificationError,
    TelegramBatchNotifier,
    format_nutrition_summary_message,
    format_recipes_message,
    format_shopping_list_message,
    split_message,
)


def _sample_batch() -> RecipeBatch:
    return RecipeBatch(
        generated_at=datetime(2026, 11, 15, 10, 0, tzinfo=UTC),
        constraints=MealConstraints(
            recipe_count=2,
            servings=2,
            max_prep_minutes=30,
            month=11,
            region="France métropolitaine",
        ),
        recipes=[
            Recipe(
                title="Dahl de lentilles corail",
                prep_minutes=25,
                servings=2,
                ingredients=[
                    Ingredient(name="lentilles corail", quantity=200, unit="g", aisle="epicerie_salee"),
                    Ingredient(name="lait de coco", quantity=20, unit="cl", aisle="epicerie_salee"),
                ],
                steps=["Rincer les lentilles.", "Mijoter 20 minutes avec le lait de coco."],
                protein_sources=["légumineuses"],
                source_url="https://example.com/dahl",
            ),
            Recipe(
                title="Poêlée de tofu et brocolis",
                prep_minutes=20,
                servings=2,
                ingredients=[
                    Ingredient(name="tofu ferme", quantity=250, unit="g", aisle="frais"),
                    Ingredient(name="brocoli", quantity=1, unit="piece", aisle="fruits_legumes"),
                ],
                steps=["Couper le tofu en dés.", "Faire revenir avec les fleurettes de brocoli."],
                protein_sources=["soja"],
                source_url=None,
            ),
        ],
    )


def _sample_shopping_list() -> ShoppingList:
    return ShoppingList(
        items=[
            ShoppingItem(name="brocoli", quantity=2, unit="piece", aisle="fruits_legumes"),
            ShoppingItem(name="pomme de terre", quantity=1.5, unit="kg", aisle="fruits_legumes"),
            ShoppingItem(name="lentilles corail", quantity=500, unit="g", aisle="epicerie_salee"),
        ]
    )


def _sample_nutrition_summary() -> NutritionSummary:
    return NutritionSummary(
        avg_kcal_per_serving=580.0,
        avg_protein_g=24.5,
        avg_carbs_g=68.0,
        avg_fat_g=18.25,
        avg_fiber_g=12.0,
        protein_sources_breakdown={"légumineuses": 3, "soja": 2},
        highlights=["Bon apport en fibres", "Protéines végétales variées"],
        warnings=["Surveiller la vitamine B12"],
    )


def test_format_recipes_message_contains_numbered_recipes_and_optional_url() -> None:
    text = format_recipes_message(_sample_batch())

    assert "## 1. Dahl de lentilles corail" in text
    assert "## 2. Poêlée de tofu et brocolis" in text
    assert "Préparation : 25 min | Portions : 2" in text
    assert "- lentilles corail : 200 g" in text
    assert "1. Rincer les lentilles." in text
    assert "[Voir la recette](https://example.com/dahl)" in text
    # La recette 2 n'a pas de source_url : aucun lien cassé ne doit apparaître.
    assert text.count("[Voir la recette]") == 1
    for day in ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"):
        assert day not in text.lower()


def test_format_shopping_list_message_groups_by_aisle_and_formats_quantities() -> None:
    text = format_shopping_list_message(_sample_shopping_list())

    assert "## Fruits & Légumes" in text
    assert "## Épicerie salée" in text
    assert text.index("## Fruits & Légumes") < text.index("## Épicerie salée")
    assert "- brocoli : 2 piece" in text
    assert "- pomme de terre : 1.5 kg" in text
    assert "- lentilles corail : 500 g" in text


def test_format_shopping_list_message_empty() -> None:
    text = format_shopping_list_message(ShoppingList(items=[]))
    assert "Aucun article à acheter." in text


def test_format_nutrition_summary_message() -> None:
    text = format_nutrition_summary_message(_sample_nutrition_summary())

    assert "580 kcal" in text
    assert "Protéines : 24.5 g" in text
    assert "Glucides : 68 g" in text
    assert "Lipides : 18.25 g" in text
    assert "Fibres : 12 g" in text
    assert "- légumineuses : 3" in text
    assert "- soja : 2" in text
    assert "Bon apport en fibres" in text
    assert "Surveiller la vitamine B12" in text


def test_split_message_respects_limit_and_line_breaks() -> None:
    short = "Court message"
    assert split_message(short) == [short]

    paragraph = "Ligne de recette avec plusieurs ingrédients.\n"
    long_text = (paragraph * 150).strip()
    assert len(long_text) > TELEGRAM_MAX_MESSAGE_LENGTH

    chunks = split_message(long_text, max_length=TELEGRAM_MAX_MESSAGE_LENGTH)
    assert len(chunks) >= 2
    assert all(len(chunk) <= TELEGRAM_MAX_MESSAGE_LENGTH for chunk in chunks)
    # Chaque découpage doit se faire proprement en fin de ligne.
    assert all(chunk.endswith(".") for chunk in chunks)


def test_split_message_handles_unbreakable_line_and_invalid_limit() -> None:
    chunks = split_message("a" * 25, max_length=10)
    assert chunks == ["a" * 10, "a" * 10, "a" * 5]

    with pytest.raises(ValueError):
        split_message("abc", max_length=0)


def _mock_urlopen_ok() -> MagicMock:
    response = MagicMock()
    response.read.return_value = json.dumps({"ok": True, "result": {"message_id": 1}}).encode("utf-8")
    cm = MagicMock()
    cm.__enter__.return_value = response
    cm.__exit__.return_value = False
    return cm


def test_telegram_notifier_sends_three_distinct_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "secret-token-123")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "998877")

    notifier = TelegramBatchNotifier()

    with patch("urllib.request.urlopen", return_value=_mock_urlopen_ok()) as mock_urlopen:
        notifier.send_recipes(_sample_batch())
        notifier.send_shopping_list(_sample_shopping_list())
        notifier.send_nutrition_summary(_sample_nutrition_summary())

    assert mock_urlopen.call_count == 3
    sent_texts: list[str] = []
    for call in mock_urlopen.call_args_list:
        req = call.args[0]
        assert req.full_url == "https://api.telegram.org/botsecret-token-123/sendMessage"
        payload = json.loads(req.data.decode("utf-8"))
        assert payload["chat_id"] == "998877"
        assert payload["parse_mode"] == "HTML"
        sent_texts.append(payload["text"])

    assert "Dahl de lentilles corail" in sent_texts[0]
    assert '<a href="https://example.com/dahl">Voir la recette</a>' in sent_texts[0]
    assert "Liste de courses" in sent_texts[1]
    assert "Bilan nutritionnel" in sent_texts[2]


def test_telegram_notifier_escapes_html_and_rejects_unsafe_url() -> None:
    batch = RecipeBatch(
        generated_at=datetime(2026, 11, 15, 10, 0, tzinfo=UTC),
        constraints=MealConstraints(recipe_count=1, servings=2, max_prep_minutes=20, month=11),
        recipes=[
            Recipe(
                title="Curry <épicé> & *tofu_ferme* [rapide]",
                prep_minutes=15,
                servings=2,
                ingredients=[
                    Ingredient(name="tofu_ferme & épices", quantity=200, unit="g", aisle="frais"),
                ],
                steps=["Mélanger <tout> & cuire_doucement."],
                protein_sources=["soja"],
                source_url="javascript:alert(1)",
            )
        ],
    )
    notifier = TelegramBatchNotifier(bot_token="tok", chat_id="123")

    with patch("urllib.request.urlopen", return_value=_mock_urlopen_ok()) as mock_urlopen:
        notifier.send_recipes(batch)

    payload = json.loads(mock_urlopen.call_args.args[0].data.decode("utf-8"))
    text = payload["text"]
    assert payload["parse_mode"] == "HTML"
    assert "<b>1. Curry &lt;épicé&gt; &amp; *tofu_ferme* [rapide]</b>" in text
    assert "• tofu_ferme &amp; épices : 200 g" in text
    assert "1. Mélanger &lt;tout&gt; &amp; cuire_doucement." in text
    assert "<a href=" not in text
    assert "javascript:alert(1)" in text


def test_telegram_notifier_splits_long_message() -> None:
    notifier = TelegramBatchNotifier(bot_token="tok", chat_id="123", max_message_length=120)

    with patch("urllib.request.urlopen", return_value=_mock_urlopen_ok()) as mock_urlopen:
        notifier.send_recipes(_sample_batch())

    assert mock_urlopen.call_count > 1
    for call in mock_urlopen.call_args_list:
        payload = json.loads(call.args[0].data.decode("utf-8"))
        assert len(payload["text"]) <= 120


def test_telegram_notifier_masks_token_in_exceptions() -> None:
    secret = "999999:AAFakeSecretTokenDoNotLeak"
    notifier = TelegramBatchNotifier(bot_token=secret, chat_id="123")

    url_error = urllib.error.URLError(f"Failed to connect to https://api.telegram.org/bot{secret}/sendMessage")
    with patch("urllib.request.urlopen", side_effect=url_error):
        with pytest.raises(NotificationError) as exc_info:
            notifier.send_shopping_list(_sample_shopping_list())

    assert secret not in str(exc_info.value)
    assert "***" in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_telegram_notifier_raises_when_credentials_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN"):
        TelegramBatchNotifier()

    with pytest.raises(ValueError, match="TELEGRAM_CHAT_ID"):
        TelegramBatchNotifier(bot_token="tok")


def test_markdown_notifier_writes_to_stream_and_file(tmp_path: Path) -> None:
    stream = io.StringIO()
    md_file = tmp_path / "exports" / "weekly.md"
    notifier = MarkdownBatchNotifier(stream=stream, output_path=md_file)

    notifier.send_recipes(_sample_batch())
    notifier.send_shopping_list(_sample_shopping_list())
    notifier.send_nutrition_summary(_sample_nutrition_summary())

    stream_content = stream.getvalue()
    file_content = md_file.read_text(encoding="utf-8")

    assert stream_content == file_content
    assert "Dahl de lentilles corail" in file_content
    assert "Liste de courses" in file_content
    assert "Bilan nutritionnel" in file_content
    assert file_content.count("---") == 2


def test_markdown_notifier_defaults_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    notifier = MarkdownBatchNotifier()
    notifier.send_shopping_list(_sample_shopping_list())

    captured = capsys.readouterr()
    assert "Liste de courses" in captured.out
    assert "brocoli : 2 piece" in captured.out
