# SPEC.md — Cahier des charges `meal_planner`

## 1. Objectif
Outil Python CLI mono-utilisateur destiné à un régime **végétarien** avec contraintes alimentaires multiples :
- Génère un **lot de N recettes** (sans affectation à un jour précis de la semaine : l'utilisateur pioche selon son envie).
- S'adapte automatiquement à la **saison** (mois courant et zone géographique, par défaut France métropolitaine).
- Produit une **liste de courses exacte, agrégée et triée par rayon**.
- Envoie des **messages distincts sur Telegram** (avec fallback affichage/export Markdown local).

---

## 2. Architecture et contrats
Les modèles Pydantic immuables et les `Protocol` sont figés dans `src/meal_planner/contracts.py`. Toute implémentation doit les respecter sans casser les signatures.

### Modules cibles (découpage en *lanes* `/swarm`)
1. `src/meal_planner/storage.py` (`PreferencesStore`, `HistoryStore`)
2. `src/meal_planner/planner.py` (`RecipePlanner`)
3. `src/meal_planner/aggregator.py` (`ShoppingAggregator`)
4. `src/meal_planner/nutrition.py` (`NutritionAnalyzer`)
5. `src/meal_planner/notifier.py` (`BatchNotifier`)
6. `scripts/run.py` (CLI principale)

---

## 3. Règles métier détaillées

### A. Préférences et historique (`storage.py`)
- **`data/preferences.json`** (éditable à la main et via CLI, écriture atomique `tempfile.mkstemp` + `os.replace`) :
  - `default_servings`, `default_max_prep_minutes`, `dietary_notes`
  - `banned_ingredients`, `banned_dishes`, `favorite_dishes`
  - `aisle_order` (ordre personnalisé des rayons du supermarché)
  - Si le fichier n'existe pas, retourner `UserPreferences()` par défaut sans erreur.
- **`data/history.json`** (écriture atomique) :
  - Enregistre les lots générés (`generated_at`, `titles`).
  - `recent_titles(limit=15)` retourne les derniers titres (plus récents en premier) pour éviter les répétitions d'une semaine sur l'autre.

### B. Génération des recettes (`planner.py`)
- Appelle l'API **Gemini `generateContent`** (via `urllib.request`, sans dépendance SDK lourde) avec :
  - `tools: [{"google_search": {}}]` (grounding) pour sourcer de **vraies recettes existantes** (Marmiton, 750g, blogs végétariens, etc.) et récupérer les URLs sources depuis `groundingMetadata` -> champ `Recipe.source_url`.
  - `responseMimeType: "application/json"` et `responseSchema` strict aligné sur `Recipe` / `RecipeBatch`.
  - Injection automatique du **mois courant** et de la **région** (`MealConstraints.month`, `MealConstraints.region`), des **ingrédients/plats bannis**, de l'**historique récent à éviter**, des **favoris**, et des **restes à écouler** (`leftovers`).
- **Garde-fous obligatoires** :
  - **Végétarien strict** (si `constraints.vegetarian` est `True`) : rejeter/retenter automatiquement si un ingrédient ou titre contient de la viande, volaille, poisson, fruit de mer ou charcuterie (validation déterministe en Python + retry de validation).
  - **Variété protéique** : le prompt demande de varier les sources de protéines végétales (légumineuses, œufs, tofu/tempeh, produits laitiers, oléagineux).
  - **Sécurité** : ne jamais exposer `GEMINI_API_KEY` dans les logs ou exceptions.

### C. Agrégation et tri des courses (`aggregator.py` — 100 % déterministe, zéro IA)
- Fusionne les ingrédients identiques entre toutes les recettes du `RecipeBatch` :
  - Normalisation des noms (`strip`, minuscules ; tolérance singulier/pluriel simple si pertinent).
  - **Conversions exactes uniquement** :
    - Masse : `g` <-> `kg` (ex. `500 g + 0.5 kg = 1 kg` ou `1000 g`, formatage lisible).
    - Volume : `ml` <-> `cl` <-> `l`.
  - Si deux occurrences du même ingrédient ont des unités incompatibles (ex. `piece` et `g`), conserver deux lignes distinctes sans inventer de conversion approximative.
- Soustrait/signale ou exclut proprement si pertinent les ingrédients déjà présents dans `constraints.leftovers` (ou les marque selon une règle claire documentée).
- Trie la `ShoppingList` selon `preferences.aisle_order` (puis par nom alphabétique à l'intérieur de chaque rayon).

### D. Bilan nutritionnel (`nutrition.py`)
- Implémente `NutritionAnalyzer.analyze(batch: RecipeBatch) -> NutritionSummary`.
- Calcule les moyennes estimées par portion (`kcal`, protéines, glucides, lipides, fibres), le décompte des `protein_sources` sur le lot, des points forts (`highlights`) et des points de vigilance (`warnings`, ex. manque de légumineuses ou variété limitée).
- Peut s'appuyer sur une estimation structurée Gemini et/ou des règles déterministes (V1), tout en restant isolé derrière le `Protocol` `NutritionAnalyzer`.

### E. Notifications & Messages (`notifier.py`)
- **Telegram Bot API** (`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` lus depuis l'environnement ou `.env`, sans fuite de secret) :
  - **Message 1 (Recettes)** : liste numérotée `1..N` sans jour imposé, avec titre, `prep_minutes`, `servings`, étapes synthétiques et lien cliquable `source_url` si présent.
  - **Message 2 (Courses)** : liste groupée et ordonnée par rayon (`AISLE_DISPLAY_LABELS`), avec quantités et unités lisibles.
  - **Message 3 (Bilan nutritionnel — optionnel / à la demande)** : résumé clair des apports moyens par portion, répartition des protéines végétales et conseils d'équilibre.
  - Découpage automatique si un message dépasse la limite Telegram (4096 caractères).
- **Fallback / mode `--dry-run`** : formatage Markdown propre affichable dans le terminal ou sauvegardable dans un fichier `.md`.

---

## 4. Interface CLI (`scripts/run.py`)
Options attendues :
- `--count N` (défaut `5`) : nombre de recettes à générer.
- `--servings N` : nombre de couverts (défaut depuis `preferences.json`).
- `--max-prep MIN` : temps max de préparation en minutes.
- `--use "ing1, ing2"` : restes/ingrédients à écouler.
- `--ban "plat ou ingrédient"` / `--like "plat"` : met à jour `data/preferences.json` de façon persistante.
- `--nutrition` : génère et envoie aussi le 3e message (bilan nutritionnel).
- `--dry-run` (ou `--markdown`) : affiche/exporte en Markdown sans envoyer sur Telegram.
- `-v` / `--verbose` : active les logs détaillés sur `stderr`.
