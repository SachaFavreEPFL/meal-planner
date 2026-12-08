# SPEC_RECURRING_ITEMS.md — Articles permanents et occasionnels

## 1. Objectif
Enrichir la liste de courses finale avec deux listes d'articles configurables dans `data/preferences.json` :
1. **Articles permanents (`permanent_items`)** : aliments ou produits achetés **chaque semaine** (ex. fromage blanc, œufs), ajoutés automatiquement à la liste de courses finale.
2. **Articles occasionnels (`occasional_items`)** : produits achetés **régulièrement mais pas chaque semaine** (ex. dentifrice, papier toilette, huile d'olive), pour lesquels la CLI demande à chaque exécution interactive lesquels ajouter à la liste de la semaine.

---

## 2. Contrats de données (`src/meal_planner/contracts.py`)

### A. Nouveau rayon `hygiene_maison`
- Ajouter `"hygiene_maison"` au type `Aisle`.
- Ajouter `"hygiene_maison": "Hygiène & Maison"` dans `AISLE_DISPLAY_LABELS`.
- Placer `"hygiene_maison"` juste avant `"autre"` dans `DEFAULT_AISLE_ORDER`.

### B. Modèle `RecurringItem`
Modèle Pydantic immuable (`ConfigDict(frozen=True)`) :
```python
class RecurringItem(BaseModel):
    """Article récurrent (permanent ou occasionnel) à inclure dans les courses."""

    model_config = ConfigDict(frozen=True)

    name: str
    quantity: float = Field(default=1.0, gt=0)
    unit: Unit = "piece"
    aisle: Aisle = "autre"
```
- Validateur `name` (`mode="before"`) : identique à `Ingredient.name` (`_require_non_empty_str(value).lower()`).
- Les valeurs par défaut (`quantity=1.0`, `unit="piece"`, `aisle="autre"`) permettent d'écrire simplement `{"name": "dentifrice", "aisle": "hygiene_maison"}` dans `data/preferences.json`.

### C. Extension de `UserPreferences`
Ajouter deux champs avec rétrocompatibilité totale (un `preferences.json` existant sans ces clés reste valide) :
- `permanent_items: list[RecurringItem] = Field(default_factory=list)`
- `occasional_items: list[RecurringItem] = Field(default_factory=list)`

Exemple dans `data/preferences.json` :
```json
{
  "permanent_items": [
    { "name": "fromage blanc", "quantity": 1, "unit": "kg", "aisle": "frais" },
    { "name": "oeufs", "quantity": 6, "unit": "piece", "aisle": "frais" }
  ],
  "occasional_items": [
    { "name": "dentifrice", "quantity": 1, "unit": "piece", "aisle": "hygiene_maison" }
  ]
}
```

### D. Extension du `Protocol` `ShoppingAggregator`
Étendre la signature de `build_shopping_list` de façon **rétrocompatible** (paramètre keyword-only optionnel) :
```python
class ShoppingAggregator(Protocol):
    """Contrat d'agrégation et de tri par rayon des ingrédients."""

    def build_shopping_list(
        self,
        batch: RecipeBatch,
        preferences: UserPreferences,
        *,
        extra_items: list[RecurringItem] | None = None,
    ) -> ShoppingList: ...
```

---

## 3. Règles métier détaillées

### A. Stockage (`src/meal_planner/storage.py`)
- Aucun changement structurel requis si `JsonPreferencesStore` repose sur `UserPreferences.model_validate_json` / `model_dump_json`.
- Vérifier que la lecture/écriture atomique préserve intégralement `permanent_items` et `occasional_items` et reste compatible avec les fichiers `preferences.json` antérieurs ne contenant pas ces clés.

### B. Agrégation déterministe (`src/meal_planner/aggregator.py`)
Dans `DeterministicShoppingAggregator.build_shopping_list(batch, preferences, *, extra_items=None)` :
1. **Ingrédients des recettes** : comportement inchangé (normalisation, filtrage des `batch.constraints.leftovers`, regroupement par `(norm_key, dimension)`).
2. **Injection des articles permanents et occasionnels** :
   - Ajouter tous les articles de `preferences.permanent_items` puis ceux de `extra_items or []` dans la même table de regroupement `grouped[(norm_key, dimension)]`.
   - **Fusion avec les recettes** : si un article permanent/occasionnel correspond au même nom normalisé et à la même dimension d'unité qu'un ingrédient de recette (ex. `6 piece` d'œufs permanents + `4 piece` dans une recette = `10 piece` ; `500 g` + `0.5 kg` = `1 kg`), les quantités sont fusionnées normalement.
   - **Unités incompatibles** : si un même article apparaît en dimensions incompatibles (ex. `piece` et `g`), conserver deux lignes distinctes sans conversion approximative.
   - **Règle vis-à-vis de `leftovers` (`--use`)** : les `permanent_items` et `extra_items` ne sont **pas** filtrés par `batch.constraints.leftovers` (`leftovers` filtre uniquement les ingrédients issus des recettes).
3. **Tri final** : inchangé (`preferences.aisle_order`, puis ordre alphabétique sur le nom normalisé).

### C. Interface CLI (`scripts/run.py`)
1. **Mode interactif** (`interactive is True`) :
   - Après la validation des recettes (et avant `build_shopping_list`), si `prefs.occasional_items` est non vide :
     - Afficher `=== Meal Planner — Articles occasionnels ===`.
     - Pour chaque article `item` de `prefs.occasional_items`, demander :
       `Ajouter "<item.name>" (<qty> <unit>, <label_rayon>) ? [o/N] : `
     - Réponses acceptées (insensibles à la casse) :
       - `o`, `oui`, `y`, `yes` → article retenu pour cette session.
       - `""` (Entrée) ou `n`, `non` → article ignoré pour cette session.
       - Toute autre saisie → message d'erreur sur `stderr` et nouvelle invite.
2. **Mode non-interactif & option CLI** :
   - Ajouter l'option `--include-occasional` (CSV, ex. `--include-occasional "dentifrice, savon"`, répétable ou CSV comme `--use`).
   - Les noms fournis sont comparés après normalisation (`normalize_ingredient_name`) aux articles de `prefs.occasional_items`.
   - Si un nom demandé ne correspond à aucun article dans `prefs.occasional_items`, afficher un avertissement sur `stderr` sans faire planter l'exécution.
   - En mode `--non-interactive` sans `--include-occasional`, aucun article occasionnel n'est ajouté (les `permanent_items` restent inclus automatiquement).
3. **Appel à l'agrégateur** :
   - Passer `extra_items=selected_occasional_items` à `DeterministicShoppingAggregator().build_shopping_list(batch, prefs, extra_items=selected_occasional_items)`.

### D. Modules non impactés
- `src/meal_planner/planner.py` : aucune modification (les articles récurrents ne contraignent pas la génération de recettes).
- `src/meal_planner/notifier.py` : aucune modification nécessaire (`AISLE_DISPLAY_LABELS` est déjà utilisé dynamiquement pour le Markdown et le HTML Telegram).

---

## 4. Découpage en *lanes* `/swarm`

| Phase | Worker | Fichiers autorisés | Responsabilité |
| :--- | :--- | :--- | :--- |
| **Phase 1** | `coder-contracts` | `src/meal_planner/contracts.py` | Ajouter `hygiene_maison`, `RecurringItem`, champs `UserPreferences`, paramètre `extra_items` sur `ShoppingAggregator`. |
| **Phase 2** (parallèle) | `coder-aggregator` | `src/meal_planner/aggregator.py` | Fusionner `permanent_items` et `extra_items` sans filtrage par `leftovers`. |
| **Phase 2** (parallèle) | `coder-cli` | `scripts/run.py` | Boucle interactive `[o/N]` pour `occasional_items`, flag `--include-occasional`, passage à l'agrégateur. |
| **Phase 2** (parallèle) | `test-suite` | `tests/test_contracts.py`, `tests/test_storage.py`, `tests/test_aggregator.py`, `tests/test_run.py` | Tests unitaires isolés couvrant tous les cas nominaux et limites. |
| **Phase 3** | `verifier` | Lecture seule (aucune écriture) | Revue du `git diff`, respect des lanes et `AGENTS.md`, exécution de `python3 harness/check.py`, verdict `PASS` ou `REJECT`. |

---

## 5. Critères d'acceptation (vérifiés par `@verifier`)
- [ ] `python3 harness/check.py` retourne le code `0` (`ruff`, `mypy`, `pytest` tous au vert).
- [ ] Rétrocompatibilité totale avec un `preferences.json` existant sans `permanent_items` ni `occasional_items`.
- [ ] Les `permanent_items` sont toujours ajoutés à la liste de courses et fusionnés avec les ingrédients des recettes si même nom normalisé et même dimension d'unité (ex. œufs, fromage blanc).
- [ ] Les `occasional_items` sont proposés un par un en mode interactif (`[o/N]`, défaut Non) et sélectionnables via `--include-occasional` en mode non-interactif.
- [ ] Les `permanent_items` et `extra_items` ne sont pas supprimés par `leftovers`.
- [ ] Le rayon `hygiene_maison` apparaît correctement dans le tri et le formatage (`Hygiène & Maison`).
- [ ] Aucun fichier hors périmètre (`planner.py`, `notifier.py`, `harness/`, `data/`) n'est modifié.
