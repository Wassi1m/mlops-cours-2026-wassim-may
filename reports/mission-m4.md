# Mission Lab 4 — Une image encore plus légère

Binôme : Wassim May

## 1. Le problème

L'image `scoring-api:1.0.0` pèse **373,6 Mo**, dont 254 Mo de dépendances Python. Près d'un
tiers de ces dépendances ne sert jamais à répondre aux requêtes : **pandas** (75 Mo avec ses
tests, plus pytz, tzdata et dateutil), installé seulement parce que `src/dataset_config.py`
l'importait en tête de module, et les **suites de tests** des bibliothèques (52 Mo). En les
retirant, l'image passe à **285,3 Mo (−23,6 %)**, avec des réponses identiques octet pour octet.

## 2. La démarche

**Mesurer d'abord** (`docker history`, puis `du` dans l'image) :

| Couche / contenu | Taille |
|---|---|
| Base `python:3.12-slim` (Debian + Python 3.12) | ≈ 119 Mo |
| `COPY /deps` (dépendances Python) | 254 Mo |
| dont pandas (dont 36 Mo de `pandas/tests`) | 75 Mo |
| dont onnxruntime | 67 Mo |
| dont numpy + `numpy.libs` (OpenBLAS) | 70 Mo |
| dont uvloop (`uvicorn[standard]`) | 16 Mo |
| dont tous les dossiers `tests/` | 52 Mo |
| dont tous les `__pycache__` | 57 Mo |
| Code, `dataset.yaml`, modèle ONNX | < 30 ko |

**Leviers retenus :**

1. **Retirer pandas de l'image.** `serve.py` travaille en numpy et n'utilise de
   `dataset_config` que des attributs simples (`name`, `numeric`, `categorical`, `target`,
   `positive_class`, `cost_threshold`). pandas n'y était importé qu'en tête de
   `src/dataset_config.py`. L'import passe dans les trois méthodes qui s'en servent
   (`groups`, `sensitive_frame`, `read_xy`), comme ce module le faisait déjà pour
   scikit-learn et numpy ; les annotations restent valides (`TYPE_CHECKING`,
   `from __future__ import annotations`). pandas sort de `packaging/requirements.txt`.
2. **Supprimer les dossiers `tests/` et `test/`** des dépendances dans l'étape *builder*
   (`find … -exec rm -rf`), dans le même `RUN` que `pip install` : ils ne sont jamais copiés
   dans l'image finale.

**Leviers écartés, sans les essayer :**

- **Supprimer tous les `__pycache__`** (−57 Mo, assez seul pour −15 %) : avec
  `PYTHONDONTWRITEBYTECODE=1` et un utilisateur non-root sans droit d'écriture, Python
  recompilerait toutes les bibliothèques à chaque démarrage. C'est le démarrage à froid du
  scale-to-zero (Lab 5) qui paierait.
- **`uvicorn` sans `[standard]`** (−≈ 22 Mo : uvloop, httptools, websockets, watchfiles) :
  uvloop et httptools accélèrent le serveur HTTP, qui est le vrai goulot sous charge (Lab 5).
- **Base Alpine** : onnxruntime n'est publié qu'en roues `manylinux` (glibc), pas pour musl.
- **Base distroless ou `strip` des `.so`** : gain possible, mais plus long à mettre au point
  et à vérifier en 25 minutes ; piste pour la suite.

Ce qui n'a pas marché : ma première vérification « pandas est-il chargé ? » dans le conteneur
a échoué sur un chemin d'import (`No module named 'app'`). Elle était inutile : pandas n'est
plus du tout installé dans l'image (`ls /deps` ne le liste pas), et l'API démarre et répond.

## 3. La preuve

```bash
docker build -f packaging/Dockerfile -t localhost:5001/scoring-api:1.0.0-slim \
    --build-arg VERSION=1.0.0 --build-arg MODEL_VERSION=9 .
docker image inspect -f '{{.Size}}' localhost:5001/scoring-api:1.0.0       # avant
docker image inspect -f '{{.Size}}' localhost:5001/scoring-api:1.0.0-slim  # après
```

| Mesure | Avant (`1.0.0`) | Après (`1.0.0-slim`) |
|---|---|---|
| Taille de l'image | 373,6 Mo | **285,3 Mo (−23,6 %)** |
| Couche `COPY /deps` | 254 Mo | 166 Mo |
| pandas, pytz, tzdata, dateutil dans `/deps` | présents | absents |
| Dossiers `tests/` dans `/deps` | 52 Mo | 0 |
| `/health` | `{"status":"ok","model_loaded":true}` | identique |
| Utilisateur (`docker exec … id`) | `uid=10001(ml)` | `uid=10001(ml)` |
| `HEALTHCHECK` (`docker inspect`) | healthy | healthy |
| Temps jusqu'au premier `/health` OK (1 mesure) | 1,26 s | 0,83 s |

**Mêmes prédictions** : les deux images tournent côte à côte (ports 18001 et 18002) et
reçoivent les mêmes requêtes.

```bash
uv run python packaging/sample_request.py > /tmp/req.json            # requête par défaut
uv run python packaging/sample_request.py -n 200 > /tmp/req200.json  # les 200 lignes de test
curl -s -X POST localhost:18001/predict -H "Content-Type: application/json" -d @/tmp/req.json > a.json
curl -s -X POST localhost:18002/predict -H "Content-Type: application/json" -d @/tmp/req.json > b.json
cmp a.json b.json && echo identiques
```

Résultat : réponses **identiques octet pour octet** pour la requête par défaut
(`{"model_version":"9",…,"probability":0.5091253519058228,"prediction":1}`) comme pour les
200 demandes ; même code 422 pour une requête incomplète.

Non-régression :

- `TAG=1.0.0-slim make check-m4` → **16/16** (taille mesurée 285 Mo, non-root, healthcheck,
  `/predict` + 422) ;
- `make check-m4` (image `1.0.0`) → 16/16 ;
- `uv run pytest` → 17 tests verts ; `ruff check` et `ruff format --check` propres (le
  module partagé `src/dataset_config.py` sert aussi à l'entraînement et à la validation).

## 4. Les limites

- **Un module partagé modifié** : si quelqu'un utilise un jour pandas dans le chemin de
  `serve.py` (ou dans une méthode de `dataset_config` appelée par l'API), l'image plantera à
  l'exécution, pas au build. `make check-m4` le verrait (`/predict` testé), mais un test qui
  importe `packaging/app/serve.py` sans pandas le verrait plus tôt.
- **Vulnérabilités non remesurées** : Trivy n'est pas installé sur ce poste. Retirer pandas et
  ses dépendances ne peut qu'enlever des paquets, mais le nombre de CVE n'est pas mesuré.
- **Taille dominée par l'incompressible** : base Debian + Python (119 Mo), onnxruntime (67 Mo),
  numpy et OpenBLAS (70 Mo). Aller beaucoup plus loin demanderait une base distroless, un
  ONNX Runtime minimal compilé pour ce seul graphe, ou de retirer les `__pycache__` au prix
  du démarrage à froid.
- **Images publiées inchangées** : les tags `1.0.0` et `2.0.0` restent tels quels (un tag
  publié est immuable, Lab 5) ; la nouvelle image est poussée sous un tag à part,
  `1.0.0-slim`. Les prochaines versions construites depuis `packaging/Dockerfile` en
  profiteront.
- **Variantes non touchées** : l'image naïve et BentoML gardent leur propre liste de
  dépendances (avec pandas), puisqu'elles servent de points de comparaison.
- **Temps de démarrage** : une seule mesure par image, à confirmer sur plusieurs démarrages.
