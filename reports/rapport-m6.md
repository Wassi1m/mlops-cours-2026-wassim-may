# Rapport — Lab 6 : CI/CD/CT de bout en bout

Binôme : Wassim May · Fork : `Wassi1m/mlops-cours-2026-wassim-may` · Dataset : `german-credit` ·
Image en prod à la fin du lab : `localhost:5001/scoring-api:2.1.64` (CI locale, voir 1.2) ·
`@champion` : v11

## 1. Architecture

```text
 CI        git push (PR) ──► GitHub Actions : ruff, pytest, build, test de fumée, push GHCR,
                              commit du tag dans k8s/overlays/staging          [écrite, voir 1.2]
           CI locale (gitops local-ci) : docker build + test ──► localhost:5001/scoring-api:2.1.N
                              ──► commit du tag de staging                       [utilisée]
 Git       dépôt lu par Argo CD : k8s/overlays/{staging,prod} = l'état voulu de chaque environnement
 CD        Argo CD (namespace argocd) TIRE Git toutes les 60 s (auto-sync + selfHeal)
              ├─ scoring-staging -> ns scoring-staging (minReplicas 0, maxReplicas 1)
              └─ scoring-prod    -> ns scoring (InferenceService du Lab 5 repris, canary KServe)
 CT        trigger_ct detect : Evidently (lot récent vs train.csv) ──► MLflow (scoring-drift)
              ──► POST /drift (jeton) ──► webhook (poste, 127.0.0.1:8095) ──► KFP ct-pipeline
              ingest-ct-data → validate-data → prepare → train → evaluate → register-challenger
              → promotion-gate ──► @champion (MLflow)
           bot (gitops.release) : export ONNX ──► commit packaging/model ──► CI ──► staging
              ──► canary 10 % prod ──► analyse ──► promotion 100 % (ou retour arrière)
```

Qui pousse, qui tire : la CI et le bot **poussent** des commits ; Argo CD **tire** Git et
applique (la CI n'a aucun accès au cluster) ; les nœuds **tirent** les images du registry ; le
webhook **appelle** l'API KFP ; le pipeline lit le lot récent dans MLflow (proxy d'artefacts,
sans identifiant S3).

### 1.1 Ce qui a été vérifié dans le cluster

- Applications `scoring-staging` et `scoring-prod` : **Synced / Healthy**
  (`reports/m6/img/argocd-applications.png`) ; la prod garde l'annotation
  `scoring-prod:serving.kserve.io/InferenceService:scoring/scoring-model`.
- **selfHeal** : `kubectl patch … canaryTrafficPercent: 50` annulé par Argo CD en **3 s**.
- Déploiement par commit : staging `2.1.53` → `2.1.56` (changement de l'API) → `2.1.60`
  (modèle v10) → `2.1.64` (modèle v11, bot).

### 1.2 GitHub Actions : un démarrage très tardif, et la source Git du cluster

Le workflow `.github/workflows/ci.yml` est écrit et validé (schéma GitHub Actions). Pendant
le lab, **aucun runner GitHub n'a pris les jobs** : `Lint + tests` est resté `queued` environ
2 h 30, même après annulation et relance, alors que githubstatus.com indiquait « All Systems
Operational » (premier job jamais exécuté sur ce fork). Pour ne pas bloquer le lab, j'ai suivi
l'**alternative locale de l'énoncé** (étape 2.4) :

- images construites par `pipelines.gitops local-ci` (mêmes étapes que la CI) et poussées sur
  `localhost:5001` ;
- Argo CD lit un dépôt Git **servi dans le cluster** (`git-server.gitops-e2e`,
  `labs/m6-cicd/starter/git-server.yaml`, avec `apk add git-daemon` au démarrage : l'image
  `alpine/git:v2.52.0` n'inclut plus `git daemon`) ; `GITOPS_REMOTE=local` pour les commits
  des outils. Le pare-feu du poste bloquant les connexions du réseau kind, un `git daemon` sur
  le poste n'était pas joignable.

Vers 20:04, GitHub a finalement exécuté **tous** les runs en attente : les 9 runs de
`CI scoring` sont verts (`reports/m6/img/github-actions.png`). Après la fusion des PR #9 à
#11, le run de `main` a fait la chaîne complète : tests, image testée puis publiée sur GHCR
(`ghcr.io/wassi1m/mlops-cours-2026-wassim-may/scoring-api:2.1.4`, package public, lisible sans
authentification), puis le job `deploy-staging` a commité
`gitops(staging): ghcr.io/wassi1m/mlops-cours-2026-wassim-may/scoring-api:2.1.4 [024e3fb]`.
La chaîne CI GitHub → GHCR → commit GitOps fonctionne donc aussi.

`k8s/argocd-app.yaml` (commité) pointe vers le fork GitHub
(`https://github.com/Wassi1m/mlops-cours-2026-wassim-may.git` : le nom du fork diffère de
`mlops-cours-2026`, corrigé) ; seule la copie appliquée au cluster pointe vers le dépôt local.

## 2. Temps du cycle

Démo de l'étape 9 (dérive × 1,6 ; horodatages : `git log --format='%ci %s'` du dépôt lu par
Argo CD, runs MLflow, journal du webhook) :

| Étape | Début | Fin | Durée |
|---|---|---|---|
| Dérive détectée → run KFP lancé | 18:44:48 (detect) | 18:44:52 (rapport Evidently, run lancé) | ≈ 5 s |
| Pipeline CT (ingest → gate) | 18:44:52 | 18:47:38 (v11 enregistrée et promue) | ≈ 2 min 45 |
| Commit du modèle → image publiée (CI) | 18:48:12 (`ct: scoring-model v11`) | 18:48:15 (`gitops(staging): …2.1.64`) | 3 s (CI locale, cache Docker) |
| Image publiée → staging servi | 18:48:15 | 18:50:03 (staging vérifié) | ≈ 1 min 50 |
| Canary 10 % → promotion 100 % | 18:50:03 | 18:51:54 | ≈ 1 min 50 |
| **Cycle complet** | 18:44:48 | 18:51:54 | **≈ 7 min 06** |

Ce qui domine : le pipeline KFP (démarrage d'un pod par étape) puis les attentes de
réconciliation d'Argo CD (60 s + gigue, deux fois : staging puis prod). Avec GitHub Actions,
l'étape CI passerait de 3 s à 2 à 4 min (runner, cache). Pour raccourcir : webhook GitHub →
Argo CD (synchronisation immédiate, impossible ici sans IP publique), pods de pipeline plus
légers ou cache KFP sur les étapes inchangées, image de base pré-tirée sur les nœuds.

## 3. Gates et décisions

- **Gate de promotion du 1er ré-entraînement** (run `bad87c1c`, dérive × 1,5,
  `reports/m6/img/kfp-gate-report.png`) : `roc_auc >= 0.7` OK et `business_cost <= 124
  (champion v9)` OK ; challenger v10 : ROC AUC 0,8094, coût 108 ; champion v9 sur les mêmes
  données récentes : 0,8050, coût 124 → **v10 PROMUE** (`previous_champion: 9`).
- **Cycle automatique** (run `91e62baa`, × 1,6) : challenger v11 ROC AUC 0,8094, coût 108,
  non dégradé face à v10 → **v11 PROMUE** (`previous_champion: 10`).
- **Une gate qui a dit non** : un premier essai × 2 (run `97be969a`) a été arrêté par
  `validate-data` (contrat Great Expectations du Lab 3) : `expect_column_values_to_be_between`
  sur `age` et `duration` (des demandeurs de 150 ans, des crédits de 144 mois). Le CT ne
  s'entraîne pas sur des données impossibles : c'est voulu.
- **Canary** : `gitops deploy --env prod --canary 10` → 184 réponses `2.0.0` / 16 `2.1.60` sur
  200 (12 à 28 attendues) ; promotion par `gitops promote` → 200/200 en `2.1.60`
  (`reports/m6/img/argocd-prod-canary-10.png`). Dans le cycle automatique, l'analyse naïve
  du bot (50 prédictions sans erreur) a promu `2.1.64`. Historique complet de la prod :
  `git log -- k8s/overlays/prod`.

## 4. Points d'attention

- **Webhook** : jeton `CT_WEBHOOK_TOKEN` dans `.env` (jamais commité, vérifié par
  `git check-ignore`) ; sans jeton, réponse 401 ; écoute seulement sur `127.0.0.1` ; seuil de
  10 % de variables, un seul ré-entraînement à la fois, 10 min entre deux.
- **Gate automatique sur un modèle de crédit** : métrique + coût suffisent à arrêter un modèle
  dégradé, pas un modèle injuste ou appris sur des étiquettes fausses. Pour un système à haut
  risque (AI Act), le bot devrait ouvrir une PR relue par un humain au lieu de pousser.
- **Retour arrière** : trois niveaux, tous par commit : `gitops canary 0` (trafic, la révision
  précédente est chaude), `gitops rollback` (trafic + `@champion` restauré grâce au tag
  `previous_champion`), `git revert` de l'overlay.
- **Secrets** : jeton du webhook et identifiants S3 dans `.env` sur le poste ; le dépôt Git du
  cluster est en lecture **et écriture anonymes** (acceptable sur un cluster de TP jetable,
  jamais ailleurs).
- **Régression invisible** : avant la mission, une image servant un seuil différent de celui
  du modèle passait toute la chaîne (`reports/mission-m6.md`) ; un contrôle a été ajouté au
  test de fumée de la CI.

## 5. Différences avec la prod

- Runners GitHub fonctionnels (ou runners auto-hébergés **isolés**, pas sur un poste de dev)
  et dépôt Git unique : ici la CI a dû être rejouée en local et Argo CD lisait un dépôt servi
  dans le cluster.
- Secrets managés (External Secrets, coffre) au lieu de `.env` ; jeton du bot à portée
  limitée (une branche, pas d'admin).
- Bot de ré-entraînement **dans le cluster**, appelé par Alertmanager (Lab 7), avec un journal
  d'audit ; PR plutôt que commit direct sur `main` pour un modèle à haut risque.
- Canary analysé sur les métriques réelles (erreurs, latence, distribution des scores, taux de
  refus), pas sur 50 appels de fumée (Lab 7).
- Données récentes **réellement étiquetées** (ici un lot simulé à partir des données de test) ;
  plusieurs environnements sur des clusters séparés ; plan de reprise (sauvegarde du registry
  MLflow, des PVC).

## 6. Captures d'écran

| Capture | Fichier |
|---|---|
| Argo CD : Applications Synced / Healthy | `reports/m6/img/argocd-applications.png` |
| Argo CD : arbre de `scoring-prod` | `reports/m6/img/argocd-scoring-prod.png` |
| Argo CD : prod pendant le canary 10 % | `reports/m6/img/argocd-prod-canary-10.png` |
| KFP : run CT réussi (7 étapes) | `reports/m6/img/kfp-ct-run.png` |
| KFP : rapport de la gate (version 10 PROMUE) | `reports/m6/img/kfp-gate-report.png` |
| GitHub Actions : les 9 runs de CI scoring verts | `reports/m6/img/github-actions.png` |

![Argo CD](m6/img/argocd-applications.png)
![Argo CD : scoring-prod](m6/img/argocd-scoring-prod.png)
![Run CT dans KFP](m6/img/kfp-ct-run.png)
![Gate de promotion](m6/img/kfp-gate-report.png)
![Canary 10 %](m6/img/argocd-prod-canary-10.png)
![GitHub Actions](m6/img/github-actions.png)
