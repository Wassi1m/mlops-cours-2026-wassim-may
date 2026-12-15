# Mission Lab 3 — Un défaut que votre contrat laisse passer

Binôme : Wassim May

## 1. Le problème

Un fournisseur exporte la **durée du crédit en années au lieu de mois** (24 mois → 2,0). Toutes
les valeurs restent dans les bornes larges du contrat (`duration` entre 0 et 116), le type reste
numérique, rien ne manque : la suite Great Expectations **accepte** le fichier (67/67). Le
modèle, lui, voit des crédits de 2 mois au lieu de 24 et classe **12,8 points de demandes en
moins** comme risquées (63,5 % → 50,7 %) : des crédits risqués seraient accordés sans alerte.

## 2. La démarche

1. **Lire ce que le contrat vérifie vraiment** (`build_expectations` dans
   `src/validate_data.py`) : colonnes, nulls, types, modalités connues, part de la classe
   positive, et pour les numériques des bornes volontairement **larges** (de 0, ou du minimum
   moins l'étendue, jusqu'au maximum plus l'étendue). Ces bornes attrapent un facteur × 100
   (c'est le bug de `src/simulate.py corrupt`), mais pas une division : toute valeur divisée
   par 12 ou par 1 000 reste entre 0 et le maximum.
2. **Fabriquer des défauts réalistes de ce type** : la durée en années (÷ 12, arrondie au
   dixième, comme un export « en années ») et, pour vérifier que la règle est générale, le
   montant en milliers de DM (÷ 1 000). Les deux passent l'ancien contrat.
3. **Choisir la règle.** Une borne minimale plus serrée (`duration` ≥ 4, le minimum observé)
   ne suffit pas : des durées en années entre 4 et 6 la respecteraient, et elle ne vaut que
   pour une colonne. Une erreur d'unité appliquée à toute une colonne déplace sa **moyenne**
   d'un facteur 12 ou 1 000 : on ajoute donc, pour chaque colonne numérique,
   `ExpectColumnMeanToBeBetween` entre moyenne / 3 et moyenne × 3 de l'entraînement
   (section « 3 bis », constante `MEAN_FACTOR = 3`). La règle est générée depuis
   `dataset.yaml` et `train.csv`, comme le reste de la suite : aucune colonne en dur.
4. **Choisir le facteur 3** pour ne pas bloquer un drift réel : le scénario de `params.yaml`
   (montant × 1,4, durée × 1,3, âge − 8 ans) doit passer le contrat et être signalé par
   `detect_drift`, pas par le gate de données. Un facteur 2 aurait suffi pour ce scénario,
   mais laisse moins de marge à une évolution naturelle.
5. **Régénérer la suite** (`python -m src.validate_data --build-suite`) : 67 expectations
   conservées à l'identique, 7 ajoutées (une par colonne numérique), aucune retirée ; dans
   `gx/great_expectations.yml` et la définition de validation, seuls les identifiants internes
   de GX ont changé.

## 3. La preuve

Fichiers de test (non commités, recréables) :

```bash
uv run python -c "import pandas as pd; df = pd.read_csv('data/raw/dataset.csv'); \
df['duration'] = (df['duration'] / 12).round(1); df.to_csv('/tmp/duration_en_annees.csv', index=False)"
uv run python -c "import pandas as pd; df = pd.read_csv('data/raw/dataset.csv'); \
df['credit_amount'] = (df['credit_amount'] / 1000).round(3); df.to_csv('/tmp/montant_en_milliers.csv', index=False)"
uv run python -m src.simulate corrupt data/raw/dataset.csv /tmp/corrupted.csv
uv run python -m src.simulate drift data/raw/dataset.csv /tmp/drifted.csv
uv run python -m src.validate_data <fichier>; echo "code retour = $?"
```

**Avant** (suite de 67 expectations) :

```text
fichier propre          -> code retour = 0   {"success": true, "n_checks": 67, "n_failed": 0}
durée en années         -> code retour = 0   {"success": true, "n_checks": 67, "n_failed": 0, "failed": []}
```

**Après** (suite de 74 expectations) :

| Fichier | Code retour | Contrôles OK | Échec(s) |
|---|---|---|---|
| `data/raw/dataset.csv` (propre) | 0 | 74/74 | aucun |
| durée en années | **1** | 73/74 | `expect_column_mean_to_be_between(duration)` : moyenne 1,74 hors de [6,92 ; 62,31] |
| montant en milliers de DM | **1** | 73/74 | `expect_column_mean_to_be_between(credit_amount)` : hors de [1 063 ; 9 569] |
| `simulate corrupt` | 1 | 70/74 | bornes et moyenne de `duration` (× 100), modalité inconnue, cible manquante |
| `simulate drift` | 0 | 74/74 | aucun (le drift reste l'affaire de `detect_drift`) |

Impact sur le modèle (ONNX du Lab 4, seuil 0,3182, 1 000 demandes) : demandes classées à risque
**63,5 %** sur le fichier propre, **50,7 %** avec la durée en années.

Non-régression : `make check-m3` → **20/20** (suite verte sur les données courantes, données
corrompues refusées, drift simulé détecté, runs KFP et registre inchangés).

## 4. Les limites

- **Erreur partielle** : si seule une partie des lignes est en années (deux sources mélangées),
  la moyenne bouge moins. Avec ce facteur 3, il faut que plus de 73 % des lignes soient en
  années pour que la règle se déclenche (1 − p + p/12 < 1/3) ; en dessous, c'est `detect_drift` qui le verra, ou une
  règle sur la distribution (quantiles, `ExpectColumnKlDivergenceToBeLessThan`).
- **Erreurs d'unité faibles** : un facteur inférieur à 3 (des mois de 4 semaines, des euros au
  lieu de DM, × 0,51) passe la règle par construction.
- **Colonnes de moyenne nulle ou négative** : pas de contrôle de rapport (aucune ici).
- **Petits lots** : la moyenne d'un lot de quelques lignes est instable ; le contrat exige déjà
  au moins 80 lignes.
- **Pipeline KFP** : l'image `scoring-pipeline:1.2.0` contient l'ancienne suite (`COPY gx/`).
  La règle s'applique en local et dans DVC tout de suite, mais dans Kubeflow seulement après
  reconstruction de l'image avec un nouveau tag (et `PIPELINE_IMAGE` mis à jour).
