# Rapport — Lab 4 : packaging du modèle

Binôme : Wassim May · Dataset : `german-credit` · Modèle : `scoring-model` v9 (régression
logistique, seuil de décision 0,318)

## 1. Comparatif des tailles

| Image | Taille | CVE HIGH + CRITICAL |
|---|---|---|
| `scoring-api:naive` | 1,52 Go | 484 (HIGH 478, CRITICAL 6) |
| `scoring-api:optimized` | 374 Mo | 54 (HIGH 54, CRITICAL 0) |
| `scoring-api:bentoml` | 995 Mo | 117 (HIGH 116, CRITICAL 1) |

Scans Trivy 0.75.0 du 8 décembre 2026 (`reports/trivy_*.txt`), sévérités HIGH et CRITICAL.

## 2. Comparatif des latences

1 000 appels par backend après 10 appels de chauffe · Intel i7-1355U (x86_64) · Python 3.12.16
(`reports/benchmark.md`).

| Backend | P50 (ms) | P95 (ms) | P99 (ms) |
|---|---|---|---|
| sklearn_pipeline | 3,140 | 4,772 | 6,442 |
| onnx_python | 0,056 | 0,076 | 0,088 |
| onnx_batch_100 | 0,250 | 0,423 | 0,512 |

ONNX est 55,7 fois plus rapide que scikit-learn sur une ligne (P50). Le lot de 100 lignes ne
coûte que 4,5 fois une ligne : 0,0025 ms par demande.

## 3. Interprétation

- **Pourquoi l'image optimisée est plus petite (÷ 4)** : base `python:3.12-slim` au lieu de
  `python:3.12` complète (1,1 Go à elle seule, avec compilateurs et outils Debian) ; build
  multi-stage, qui ne garde que le dossier `/deps` des dépendances ; dépendances réduites au
  serving (ONNX Runtime, FastAPI, numpy, pandas), sans MLflow ni scikit-learn ; et une liste
  blanche `.dockerignore`, alors que l'image naïve copie tout le repo (`.git`, `data/`… et
  même `.env` avec les identifiants S3, vérifié dans le conteneur) et tourne en root.
  L'image BentoML est intermédiaire mais lourde ici (995 Mo) : elle embarque scikit-learn,
  SciPy et BentoML pour exécuter le pipeline d'origine.
- **Pourquoi ONNX est plus rapide** : pour une seule ligne, le temps de scikit-learn est
  dominé par un surcoût fixe en Python (validation du DataFrame, sélection des colonnes par
  leur nom, un appel par transformateur). ONNX Runtime exécute le même graphe, prétraitement
  compris, en code natif. Les prédictions sont identiques : écart maximal de 8,7·10⁻⁸ sur les
  200 demandes de test, 100 % de décisions identiques.
- **Ce que montrent les scans** : les CVE viennent des paquets Debian de l'image de base ; moins
  il y a de paquets, moins il y en a (484 → 54, et plus aucune CRITICAL). ModelScan ne trouve
  rien dans l'ONNX, qu'il ne lit d'ailleurs pas : c'est un graphe déclaratif, sans code. Il
  détecte en revanche le pickle piégé (`os.system`) et laisse passer le pickle sain : charger
  un pickle, c'est exécuter du code. Le modèle du Registry (skops) ne demande qu'un type
  autorisé, `numpy.dtype`.

## 4. Choix recommandé

`scoring-api:optimized` (publiée en `localhost:5001/scoring-api:1.0.0`) : la plus petite, la
plus rapide, la moins vulnérable, non-root avec `HEALTHCHECK`, et un modèle ONNX qui ne peut
pas exécuter de code. Elle démarre sans MLflow ni réseau, et ses labels la relient à la
version 9 du Registry. BentoML apporte du confort (batching, API générée), mais renvoie 400
au lieu de 422, sert un pickle et pèse 2,7 fois plus.

## 5. Pistes d'amélioration

- **Débit** : lancer plusieurs workers uvicorn (un par cœur) et mesurer avec Locust le nombre de
  requêtes/s et le P95 avant et après, à charge égale.
- **CVE** : reconstruire l'image chaque semaine sur la dernière `python:3.12-slim` et faire
  échouer la CI si Trivy trouve une CRITICAL ; mesure : nombre de CVE d'une semaine à l'autre.
- **Chaîne d'approvisionnement** : générer un SBOM et signer l'image (cosign) au push ; preuve :
  `cosign verify` réussit sur l'image signée et échoue sur une image modifiée.
