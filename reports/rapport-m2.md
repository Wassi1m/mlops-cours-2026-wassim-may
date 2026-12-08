# Rapport comparatif — Kubeflow Pipelines vs Airflow (Lab 2)

**Binôme :** Wassim May · **Date :** 8 décembre 2026 · **Machine :** Intel i7-1355U (12 threads),
15 Go de RAM, Ubuntu 24.04, sans VM, connexion lente (~0,9 Mo/s) ·
**Dataset :** `german-credit`

## 1. Contexte

Le pipeline de scoring du Lab 1 (DVC) a été porté sur deux orchestrateurs : 6 étapes,
ingest → validate → prepare → train → evaluate → register, sur German Credit (1 000 demandes,
cible `credit_risk`). Dans les deux cas, chaque étape tourne dans un pod du cluster kind, à
partir de la même image `localhost:5001/scoring-pipeline:1.0.0` qui contient `src/`,
`dataset.yaml` et `params.yaml` : aucune ligne de code métier n'est recopiée. Les deux
orchestrateurs écrivent dans le même MLflow (expérience `scoring`) et enregistrent une version
de `scoring-model` ; les métriques sont identiques (ROC AUC 0,8094, coût métier 108).

## 2. Résultats quantitatifs

| Mesure | KFP | Airflow |
|---|---|---|
| Installation de zéro (min) | ~45 (14 images à télécharger) | ~18 (2,9 Go d'images + init) |
| Temps jusqu'au premier run réussi (min) | 27 (run « à froid ») | 1,2 (images déjà sur les nœuds) |
| Durée d'un run complet (min) | 26,6 à froid, ~3-4 à chaud | 1,2 (70 s) |
| Relance avec les mêmes paramètres (min) | 2,3 (3 étapes en cache) | 1,2 (pas de cache : tout est relancé) |
| Hot-reload : modifier un step et voir le résultat (min) | ~3 (recompiler, uploader, lancer) | ~1 (DAG relu en 30 s) |
| Lignes de code propres à l'orchestrateur | 282 (composants + pipeline) | 70 (DAG) + ~85 de `stage.py` (S3, XCom) |
| Mémoire consommée par l'outil (Go, `docker stats`) | ~1,4 (14 pods) | ~1,9 (7 conteneurs) |

## 3. Analyse qualitative

### Developer experience

KFP demande plus de code (artefacts typés `Input`/`Output`, compilation en YAML, upload),
mais ce code apporte beaucoup : métadonnées des artefacts (md5 du fichier brut identique à
`dvc.lock`), métriques et matrice de confusion visibles dans l'UI, et test local en 30 s avec
`kfp.local`. Airflow est plus court à écrire, mais ne transporte aucun fichier : il a fallu
écrire nous-mêmes la recopie de l'arborescence via S3 et passer l'identifiant du run MLflow
par XCom.

### Scaling

Chaque étape est un pod dans les deux cas : on peut fixer mémoire et CPU par étape
(`set_memory_limit` d'un côté, `container_resources` de l'autre). Le cache de KFP est un vrai
avantage : la relance n'a exécuté que train, evaluate et register (3 pods au lieu de 6).
En contrepartie, KFP ajoute deux ou trois pods « driver » par étape, ce qui rend un run
complet plus lent qu'avec Airflow sur un petit dataset.

### Debugging

Dans KFP, le lineage se lit en un clic (artefact → run → données) et chaque run MLflow porte
le `kfp_run_id`. Dans Airflow, les logs des tasks sont clairs, mais retrouver un fichier
intermédiaire oblige à parcourir le préfixe S3 du run. Lancer Airflow alors que Kubeflow
tournait a saturé la mémoire (swap, charge > 30) et figé le scheduler : il a fallu les faire
tourner l'un après l'autre.

## 4. Recommandation

Pour un pipeline d'entraînement ML sur Kubernetes, nous choisirions KFP : artefacts typés,
cache, lineage et intégration avec le reste de l'écosystème Kubeflow (KServe au Lab 5).
Airflow est préférable quand l'équipe l'utilise déjà pour ses pipelines de données, quand il
faut orchestrer des systèmes hors Kubernetes, ou planifier beaucoup de jobs simples ; il
faut alors prévoir un stockage S3 partagé pour les fichiers intermédiaires.

## 5. Limites de la comparaison

Les durées sont dominées par une connexion lente : le premier run KFP a surtout attendu des
téléchargements d'images, alors qu'Airflow a profité d'images déjà présentes. Les mesures
de hot-reload sont des estimations, sur un seul run par outil. Nous n'avons testé ni KFP sur
un vrai cluster (GKE, EKS), ni le KubernetesExecutor ou le déploiement Helm d'Airflow, ni un
gros dataset où le cache et les ressources compteraient davantage.
