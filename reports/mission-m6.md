# Mission Lab 6 — Une régression que votre chaîne ne voit pas

Binôme : Wassim May

## 1. Le problème

Une ligne `ENV DECISION_THRESHOLD=0.5` ajoutée au `packaging/Dockerfile` (un réglage de démo
oublié) fait servir à l'image un **seuil de 0,5 au lieu de 0,3182**. Les décisions restent
cohérentes avec le seuil renvoyé, l'API répond 200 partout : lint, tests et test de fumée de
la CI passent, et l'image partirait en staging puis en prod. Sur les 200 demandes de test, la
banque accorderait **18 crédits à des mauvais payeurs au lieu de 8**, et le coût métier
passerait de 105 à 120 (+14 %).

## 2. La démarche

1. **Chercher ce que la chaîne ne regarde pas.** Les tests de l'API (`tests/test_serve.py`)
   importent `serve.py` dans le processus de pytest : ils ne voient ni le Dockerfile ni ses
   `ENV`. Le test de fumée de la CI ne vérifie que `/health`, `/version` (le tag) et que
   `/predict` répond. Or `serve.py` lit le seuil dans l'ordre : variable `DECISION_THRESHOLD`,
   puis `metadata.json`, puis le coût métier. Une variable d'environnement dans l'image change
   donc la décision sans que rien ne casse.
2. **Mesurer le danger** (ONNX du modèle v10 sur `data/processed/test.csv`) :

   | Seuil | Refus | Mauvais payeurs acceptés (FN) | Bons clients refusés (FP) | Coût métier (5·FN + FP) |
   |---|---|---|---|---|
   | 0,3182 (modèle) | 58,5 % | 8 | 65 | 105 |
   | 0,5 (régression) | 36,0 % | 18 | 30 | 120 |

3. **Prouver qu'elle passe** : sur une branche, ajout de la ligne au Dockerfile, puis les
   contrôles de la CI. Les runners GitHub de ce dépôt ne démarrant pas (jobs `queued`, voir
   `reports/rapport-m6.md`), l'étape « Test de fumée » est rejouée par un script qui
   **lit le bloc `run:` de l'étape dans `ci.yml`** et l'exécute tel quel sur l'image construite
   comme en CI (`docker build` avec `VERSION` et `MODEL_VERSION`).
4. **Choisir le contrôle.** Interdire `DECISION_THRESHOLD` dans le Dockerfile ne couvrirait
   qu'une cause. Le contrôle vérifie l'**effet** : dans le test de fumée, le seuil servi par
   `/metadata` doit être égal au seuil du modèle versionné (`packaging/model/metadata.json`,
   celui du run d'entraînement). Il attrape aussi un seuil modifié dans le code, un mauvais
   `metadata.json` copié, un défaut de lecture.
5. **Ce qui n'a pas marché** : le premier lancement des tests dans un *worktree* restait bloqué
   (uv recréait un environnement complet sur une connexion saturée) ; relancé avec
   l'environnement du dépôt (`UV_PROJECT_ENVIRONMENT`, `uv run --no-sync`).

## 3. La preuve

Contrôle ajouté à l'étape « Test de fumée » de `.github/workflows/ci.yml` :

```bash
# Mission Lab 6 : l'image sert le seuil du modèle versionné (pas un ENV oublié)
python3 -c "import json, sys, urllib.request as u; \
served = json.load(u.urlopen('http://localhost:8000/metadata'))['threshold']; \
model = json.load(open('packaging/model/metadata.json'))['threshold']; \
print(f'seuil servi {served} / modèle {model}'); sys.exit(served != model)"
```

**Avant** (régression présente, contrôle d'origine) :

```text
$ uv run pytest -q
29 passed, 8 skipped
$ ci_smoke_local.sh 2.1.900          # étape « Test de fumée » lue dans ci.yml
{"status":"ok","model_loaded":true}{"version":"2.1.900","model_version":"9"}
{"model_version":"9","positive_class":"bad","threshold":0.5,"predictions":[...]}
--- résultat : VERT ---
seuil servi par l'image : 0.5 · seuil du modèle (metadata.json) : 0.3182
```

**Après** (contrôle ajouté), même régression :

```text
$ ci_smoke_local.sh 2.1.901
{"status":"ok","model_loaded":true}{"version":"2.1.901","model_version":"9"}seuil servi 0.5 / modèle 0.3182
--- résultat : ROUGE (code 1) ---
```

**Après**, régression annulée (`git checkout packaging/Dockerfile`) :

```text
$ ci_smoke_local.sh 2.1.902
{"status":"ok","model_loaded":true}{"version":"2.1.902","model_version":"9"}seuil servi 0.3182 / modèle 0.3182
{"model_version":"9","positive_class":"bad","threshold":0.3182,"predictions":[...]}
--- résultat : VERT ---
$ uvx check-jsonschema --builtin-schema vendor.github-workflows .github/workflows/ci.yml
ok -- validation done
```

Le contrôle s'exécute avant la publication de l'image : en échec, rien n'est poussé sur GHCR
et le job `deploy-staging` ne tourne pas.

## 4. Les limites

- **Preuve rejouée en local** : au moment de la mission, les runners GitHub ne prenaient pas
  les jobs de ce dépôt ; la preuve rejoue l'étape exacte du workflow. Le contrôle ajouté
  tourne désormais dans la CI GitHub (run de la PR #13 vert).
- **Un seuil égal au fichier n'est pas un bon seuil** : si l'export ONNX écrit un mauvais seuil
  dans `metadata.json`, le contrôle passe. Il faudrait aussi le comparer au paramètre
  `decision_threshold` du run MLflow du champion (fait par `make check-m5`, pas par la CI, qui
  ne joint pas MLflow).
- **Seuil modifiable au déploiement** : un `env: DECISION_THRESHOLD` ajouté dans
  l'InferenceService (overlay Kustomize) contournerait l'image testée. À compléter par un test
  des manifests (`tests/test_k8s.py` : aucune variable `DECISION_THRESHOLD` dans les overlays)
  et par l'analyse du canary du Lab 7 (taux de décisions positives canary vs stable).
- **Égalité stricte de flottants** : les deux seuils viennent du même JSON, l'égalité est
  exacte ; un seuil recalculé ailleurs demanderait une tolérance.
