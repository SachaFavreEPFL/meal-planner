"""Formatage Markdown, découpage et envoi des notifications (Telegram / fallback local)."""

from __future__ import annotations

import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import TextIO

from meal_planner.contracts import (
    AISLE_DISPLAY_LABELS,
    Aisle,
    NutritionSummary,
    Recipe,
    RecipeBatch,
    ShoppingItem,
    ShoppingList,
)

TELEGRAM_MAX_MESSAGE_LENGTH = 4096
TELEGRAM_API_BASE_URL = "https://api.telegram.org"

_HTML_TOKEN_PATTERN = re.compile(
    r"(?P<tag></?[a-zA-Z][a-zA-Z0-9-]*(?:\s[^<>]*)?/?>)"
    r"|(?P<entity>&(?:#[0-9]+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);)"
)


class NotificationError(RuntimeError):
    """Erreur levée lors de l'échec de l'envoi d'une notification."""


def _format_quantity(quantity: float) -> str:
    """Formate une quantité numérique de façon lisible sans zéros superflus."""
    rounded = round(quantity)
    if abs(quantity - rounded) < 1e-9:
        return str(int(rounded))
    formatted = f"{quantity:.2f}".rstrip("0").rstrip(".")
    return formatted


def _format_recipe_block(index: int, recipe: Recipe) -> str:
    """Formate une recette individuelle en bloc Markdown numéroté."""
    lines: list[str] = [
        f"## {index}. {recipe.title}",
        f"- Préparation : {recipe.prep_minutes} min | Portions : {recipe.servings}",
    ]
    if recipe.protein_sources:
        lines.append(f"- Protéines : {', '.join(recipe.protein_sources)}")
    if recipe.source_url:
        lines.append(f"- Source : [Voir la recette]({recipe.source_url})")

    lines.append("")
    lines.append("**Ingrédients :**")
    for ing in recipe.ingredients:
        lines.append(f"- {ing.name} : {_format_quantity(ing.quantity)} {ing.unit}")

    lines.append("")
    lines.append("**Étapes :**")
    for step_idx, step in enumerate(recipe.steps, start=1):
        lines.append(f"{step_idx}. {step}")

    return "\n".join(lines)


def format_recipes_message(batch: RecipeBatch) -> str:
    """Formate le message 1 (lot de recettes sans jour imposé) en Markdown."""
    constraints = batch.constraints
    header = (
        f"# Idées de recettes de saison ({len(batch.recipes)})\n"
        f"_Mois {constraints.month:02d} • {constraints.region} • "
        f"{constraints.servings} portion(s) • max {constraints.max_prep_minutes} min_"
    )
    blocks = [header]
    for idx, recipe in enumerate(batch.recipes, start=1):
        blocks.append(_format_recipe_block(idx, recipe))
    return "\n\n".join(blocks)


def format_shopping_list_message(shopping_list: ShoppingList) -> str:
    """Formate le message 2 (liste de courses groupée par rayon) en Markdown."""
    if not shopping_list.items:
        return "# Liste de courses\n\nAucun article à acheter."

    grouped: dict[Aisle, list[ShoppingItem]] = defaultdict(list)
    aisle_order: list[Aisle] = []
    for item in shopping_list.items:
        if item.aisle not in grouped:
            aisle_order.append(item.aisle)
        grouped[item.aisle].append(item)

    sections: list[str] = ["# Liste de courses"]
    for aisle in aisle_order:
        label = AISLE_DISPLAY_LABELS.get(aisle, aisle)
        lines = [f"## {label}"]
        for item in grouped[aisle]:
            lines.append(f"- {item.name} : {_format_quantity(item.quantity)} {item.unit}")
        sections.append("\n".join(lines))

    return "\n\n".join(sections)


def format_nutrition_summary_message(summary: NutritionSummary) -> str:
    """Formate le message 3 (bilan nutritionnel estimé par portion) en Markdown."""
    lines: list[str] = [
        "# Bilan nutritionnel estimé (par portion)",
        f"- Énergie moyenne : {_format_quantity(summary.avg_kcal_per_serving)} kcal",
        f"- Protéines : {_format_quantity(summary.avg_protein_g)} g",
        f"- Glucides : {_format_quantity(summary.avg_carbs_g)} g",
        f"- Lipides : {_format_quantity(summary.avg_fat_g)} g",
        f"- Fibres : {_format_quantity(summary.avg_fiber_g)} g",
    ]

    if summary.protein_sources_breakdown:
        lines.append("")
        lines.append("## Répartition des sources de protéines")
        for source, count in summary.protein_sources_breakdown.items():
            lines.append(f"- {source} : {count}")

    if summary.highlights:
        lines.append("")
        lines.append("## Points forts")
        for item in summary.highlights:
            lines.append(f"- {item}")

    if summary.warnings:
        lines.append("")
        lines.append("## Points de vigilance")
        for item in summary.warnings:
            lines.append(f"- {item}")

    return "\n".join(lines)


def _is_http_url(url: str) -> bool:
    """Vérifie qu'une URL utilise un schéma HTTP(S) sûr pour un lien cliquable."""
    lowered = url.strip().lower()
    return lowered.startswith("https://") or lowered.startswith("http://")


def _escape_html(text: str) -> str:
    """Échappe le texte dynamique pour le mode HTML de Telegram."""
    return html.escape(text, quote=False)


def _format_recipe_html_block(index: int, recipe: Recipe) -> str:
    """Formate une recette individuelle en bloc HTML compatible Telegram."""
    lines: list[str] = [
        f"<b>{index}. {_escape_html(recipe.title)}</b>",
        f"• Préparation : {recipe.prep_minutes} min | Portions : {recipe.servings}",
    ]
    if recipe.protein_sources:
        proteins = ", ".join(_escape_html(src) for src in recipe.protein_sources)
        lines.append(f"• Protéines : {proteins}")
    if recipe.source_url:
        cleaned_url = recipe.source_url.strip()
        if _is_http_url(cleaned_url):
            safe_href = html.escape(cleaned_url, quote=True)
            lines.append(f'• Source : <a href="{safe_href}">Voir la recette</a>')
        else:
            lines.append(f"• Source : {_escape_html(cleaned_url)}")

    lines.append("")
    lines.append("<b>Ingrédients :</b>")
    for ing in recipe.ingredients:
        lines.append(f"• {_escape_html(ing.name)} : {_format_quantity(ing.quantity)} {ing.unit}")

    lines.append("")
    lines.append("<b>Étapes :</b>")
    for step_idx, step in enumerate(recipe.steps, start=1):
        lines.append(f"{step_idx}. {_escape_html(step)}")

    return "\n".join(lines)


def format_recipes_html(batch: RecipeBatch) -> str:
    """Formate le message 1 (lot de recettes) en HTML compatible Telegram."""
    constraints = batch.constraints
    header = (
        f"<b>Idées de recettes de saison ({len(batch.recipes)})</b>\n"
        f"<i>Mois {constraints.month:02d} • {_escape_html(constraints.region)} • "
        f"{constraints.servings} portion(s) • max {constraints.max_prep_minutes} min</i>"
    )
    blocks = [header]
    for idx, recipe in enumerate(batch.recipes, start=1):
        blocks.append(_format_recipe_html_block(idx, recipe))
    return "\n\n".join(blocks)


def format_shopping_list_html(shopping_list: ShoppingList) -> str:
    """Formate le message 2 (liste de courses par rayon) en HTML compatible Telegram."""
    if not shopping_list.items:
        return "<b>Liste de courses</b>\n\nAucun article à acheter."

    grouped: dict[Aisle, list[ShoppingItem]] = defaultdict(list)
    aisle_order: list[Aisle] = []
    for item in shopping_list.items:
        if item.aisle not in grouped:
            aisle_order.append(item.aisle)
        grouped[item.aisle].append(item)

    sections: list[str] = ["<b>Liste de courses</b>"]
    for aisle in aisle_order:
        label = AISLE_DISPLAY_LABELS.get(aisle, aisle)
        lines = [f"<b>{_escape_html(label)}</b>"]
        for item in grouped[aisle]:
            lines.append(f"• {_escape_html(item.name)} : {_format_quantity(item.quantity)} {item.unit}")
        sections.append("\n".join(lines))

    return "\n\n".join(sections)


def format_nutrition_summary_html(summary: NutritionSummary) -> str:
    """Formate le message 3 (bilan nutritionnel) en HTML compatible Telegram."""
    lines: list[str] = [
        "<b>Bilan nutritionnel estimé (par portion)</b>",
        f"• Énergie moyenne : {_format_quantity(summary.avg_kcal_per_serving)} kcal",
        f"• Protéines : {_format_quantity(summary.avg_protein_g)} g",
        f"• Glucides : {_format_quantity(summary.avg_carbs_g)} g",
        f"• Lipides : {_format_quantity(summary.avg_fat_g)} g",
        f"• Fibres : {_format_quantity(summary.avg_fiber_g)} g",
    ]

    if summary.protein_sources_breakdown:
        lines.append("")
        lines.append("<b>Répartition des sources de protéines</b>")
        for source, count in summary.protein_sources_breakdown.items():
            lines.append(f"• {_escape_html(source)} : {count}")

    if summary.highlights:
        lines.append("")
        lines.append("<b>Points forts</b>")
        for item in summary.highlights:
            lines.append(f"• {_escape_html(item)}")

    if summary.warnings:
        lines.append("")
        lines.append("<b>Points de vigilance</b>")
        for item in summary.warnings:
            lines.append(f"• {_escape_html(item)}")

    return "\n".join(lines)


def split_message(text: str, max_length: int = TELEGRAM_MAX_MESSAGE_LENGTH) -> list[str]:
    """Découpe un texte en segments d'au plus `max_length` caractères selon les sauts de ligne."""
    if max_length < 1:
        raise ValueError("max_length doit être supérieur ou égal à 1.")
    if len(text) <= max_length:
        return [text]

    chunks: list[str] = []
    remaining = text

    while len(remaining) > max_length:
        window = remaining[:max_length]
        split_at = window.rfind("\n\n")
        if split_at <= 0:
            split_at = window.rfind("\n")
        if split_at <= 0:
            split_at = window.rfind(" ")
        if split_at <= 0:
            split_at = max_length

        chunk = remaining[:split_at].rstrip()
        if not chunk:
            chunk = remaining[:max_length]
            split_at = max_length

        chunks.append(chunk)
        remaining = remaining[split_at:].lstrip("\n ")

    if remaining:
        chunks.append(remaining)

    return chunks


def _closing_tags_str(open_tags: list[tuple[str, str]]) -> str:
    """Construit la séquence de balises fermantes correspondant aux balises ouvertes."""
    return "".join(f"</{name}>" for name, _ in reversed(open_tags))


def _closing_tags_len(open_tags: list[tuple[str, str]]) -> int:
    """Calcule la longueur totale des balises fermantes pour `open_tags`."""
    return sum(len(name) + 3 for name, _ in open_tags)


def _apply_html_tag(stack: list[tuple[str, str]], tag: str) -> bool:
    """Met à jour la pile des balises ouvertes et retourne True pour une balise ouvrante."""
    if tag.endswith("/>"):
        return False
    if tag.startswith("</"):
        tag_name = tag[2:-1].strip().lower()
        for idx in range(len(stack) - 1, -1, -1):
            if stack[idx][0] == tag_name:
                del stack[idx]
                break
        return False
    tag_name = tag[1:-1].split(None, 1)[0].lower()
    stack.append((tag_name, tag))
    return True


def split_html_message(text: str, max_length: int = TELEGRAM_MAX_MESSAGE_LENGTH) -> list[str]:
    """Découpe un texte HTML Telegram sans couper de balise ni d'entité, en refermant/réouvrant les balises."""
    if max_length < 1:
        raise ValueError("max_length doit être supérieur ou égal à 1.")
    if len(text) <= max_length:
        return [text]

    chunks: list[str] = []
    remaining = text
    active_tags: list[tuple[str, str]] = []

    while remaining:
        prefix = "".join(open_tag for _, open_tag in active_tags)
        budget = max_length - len(prefix)

        if budget <= 0:
            # Cas dégénéré : les balises réouvertes dépassent déjà max_length.
            active_tags = []
            prefix = ""
            budget = max_length

        if len(remaining) <= budget:
            chunks.append(prefix + remaining)
            break

        stack = list(active_tags)
        pos = 0
        has_visible_content = False

        best_double_nl: tuple[int, list[tuple[str, str]]] | None = None
        best_nl: tuple[int, list[tuple[str, str]]] | None = None
        best_space: tuple[int, list[tuple[str, str]]] | None = None
        best_safe: tuple[int, list[tuple[str, str]]] | None = None

        while pos < len(remaining) and pos < budget:
            match = _HTML_TOKEN_PATTERN.match(remaining, pos)
            if match is not None:
                token_end = match.end()
                if token_end > budget:
                    break
                is_opening_tag = False
                if match.group("tag") is not None:
                    is_opening_tag = _apply_html_tag(stack, match.group("tag"))
                    if not is_opening_tag:
                        has_visible_content = True
                else:
                    # Entité HTML (&amp;, &lt;, etc.) traitée comme un bloc insécable.
                    has_visible_content = True
                pos = token_end
                if is_opening_tag:
                    # Évite de couper juste après une balise ouvrante (produirait <tag></tag>).
                    continue
            else:
                ch = remaining[pos]
                if ch not in (" ", "\n", "\r", "\t"):
                    has_visible_content = True
                pos += 1

            closing_len = _closing_tags_len(stack)
            if has_visible_content and pos + closing_len <= budget:
                snapshot = list(stack)
                best_safe = (pos, snapshot)
                if remaining.startswith("\n\n", pos):
                    best_double_nl = (pos, snapshot)
                elif remaining.startswith("\n", pos):
                    best_nl = (pos, snapshot)
                elif remaining.startswith(" ", pos):
                    best_space = (pos, snapshot)

        chosen = best_double_nl or best_nl or best_space or best_safe
        if chosen is None:
            # Cas dégénéré où un jeton unique dépasse `budget` : on avance pour garantir la terminaison.
            fallback_slice = remaining[:budget]
            if not fallback_slice:
                break
            chunks.append(prefix + fallback_slice)
            remaining = remaining[len(fallback_slice) :].lstrip("\n ")
            active_tags = []
            continue

        split_at, end_tags = chosen
        body = remaining[:split_at].rstrip()
        suffix = _closing_tags_str(end_tags)
        chunks.append(prefix + body + suffix)
        remaining = remaining[split_at:].lstrip("\n ")
        active_tags = end_tags

    return chunks


def _sanitize_secret(message: str, secret: str) -> str:
    """Masque un secret éventuel dans un message d'erreur ou de log."""
    if not secret:
        return message
    return message.replace(secret, "***")


class TelegramBatchNotifier:
    """Envoie les 3 messages distincts via l'API Telegram Bot (urllib.request)."""

    def __init__(
        self,
        *,
        bot_token: str | None = None,
        chat_id: str | None = None,
        parse_mode: str | None = "HTML",
        timeout_seconds: float = 15.0,
        max_message_length: int = TELEGRAM_MAX_MESSAGE_LENGTH,
    ) -> None:
        resolved_token = (bot_token if bot_token is not None else os.environ.get("TELEGRAM_BOT_TOKEN", "")).strip()
        resolved_chat_id = (chat_id if chat_id is not None else os.environ.get("TELEGRAM_CHAT_ID", "")).strip()
        if not resolved_token:
            raise ValueError("TELEGRAM_BOT_TOKEN manquant pour TelegramBatchNotifier.")
        if not resolved_chat_id:
            raise ValueError("TELEGRAM_CHAT_ID manquant pour TelegramBatchNotifier.")

        self._bot_token = resolved_token
        self._chat_id = resolved_chat_id
        self._parse_mode = parse_mode
        self._timeout_seconds = timeout_seconds
        self._max_message_length = max_message_length

    def send_recipes(self, batch: RecipeBatch) -> None:
        text = format_recipes_html(batch) if self._parse_mode == "HTML" else format_recipes_message(batch)
        self._send_text(text)

    def send_shopping_list(self, shopping_list: ShoppingList) -> None:
        text = (
            format_shopping_list_html(shopping_list)
            if self._parse_mode == "HTML"
            else format_shopping_list_message(shopping_list)
        )
        self._send_text(text)

    def send_nutrition_summary(self, summary: NutritionSummary) -> None:
        text = (
            format_nutrition_summary_html(summary)
            if self._parse_mode == "HTML"
            else format_nutrition_summary_message(summary)
        )
        self._send_text(text)

    def _send_text(self, text: str) -> None:
        chunks = (
            split_html_message(text, max_length=self._max_message_length)
            if self._parse_mode == "HTML"
            else split_message(text, max_length=self._max_message_length)
        )
        for chunk in chunks:
            self._post_chunk(chunk)

    def _post_chunk(self, text: str) -> None:
        url = f"{TELEGRAM_API_BASE_URL}/bot{self._bot_token}/sendMessage"
        payload: dict[str, str] = {
            "chat_id": self._chat_id,
            "text": text,
        }
        if self._parse_mode is not None:
            payload["parse_mode"] = self._parse_mode

        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(request, timeout=self._timeout_seconds) as response:
                raw_body = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = _sanitize_secret(f"Erreur HTTP Telegram ({exc.code}): {exc.reason}", self._bot_token)
            # `from None` évite de conserver la cause brute qui pourrait contenir l'URL avec le token.
            raise NotificationError(detail) from None
        except urllib.error.URLError as exc:
            detail = _sanitize_secret(f"Erreur réseau Telegram: {exc.reason}", self._bot_token)
            raise NotificationError(detail) from None
        except Exception as exc:
            detail = _sanitize_secret(f"Échec d'envoi Telegram: {exc}", self._bot_token)
            raise NotificationError(detail) from None

        if raw_body:
            try:
                parsed = json.loads(raw_body)
            except json.JSONDecodeError:
                return
            if isinstance(parsed, dict) and parsed.get("ok") is False:
                description = _sanitize_secret(
                    str(parsed.get("description", "Réponse Telegram invalide")),
                    self._bot_token,
                )
                raise NotificationError(f"Erreur API Telegram: {description}")


class MarkdownBatchNotifier:
    """Fallback local écrivant les messages Markdown dans un flux et/ou un fichier .md."""

    def __init__(
        self,
        *,
        stream: TextIO | None = None,
        output_path: Path | str | None = None,
    ) -> None:
        self._stream: TextIO | None = (
            sys.stdout if (stream is None and output_path is None) else stream
        )
        self._output_path: Path | None = Path(output_path) if output_path is not None else None
        self._has_written_file = False
        self._has_written_stream = False

    def send_recipes(self, batch: RecipeBatch) -> None:
        self._write_message(format_recipes_message(batch))

    def send_shopping_list(self, shopping_list: ShoppingList) -> None:
        self._write_message(format_shopping_list_message(shopping_list))

    def send_nutrition_summary(self, summary: NutritionSummary) -> None:
        self._write_message(format_nutrition_summary_message(summary))

    def _write_message(self, message: str) -> None:
        if self._stream is not None:
            if self._has_written_stream:
                self._stream.write("\n---\n\n")
            self._stream.write(message)
            self._stream.write("\n")
            self._stream.flush()
            self._has_written_stream = True

        if self._output_path is not None:
            self._output_path.parent.mkdir(parents=True, exist_ok=True)
            mode = "a" if self._has_written_file else "w"
            with self._output_path.open(mode, encoding="utf-8") as handle:
                if self._has_written_file:
                    handle.write("\n---\n\n")
                handle.write(message)
                handle.write("\n")
            self._has_written_file = True
