# Rapport — Lab 7 : monitoring du modèle de scoring

Binôme : Wassim May · Dataset : `german-credit` · Prod à la fin du lab :
`localhost:5001/scoring-api:2.1.72` (modèle v11, seuil 0,3182), révision
`scoring-model-predictor-00009`, servie à 100 %.

## 1. Architecture déployée

```text
 Trafic (monitoring/traffic.py, 20 req/s) ──► Kourier :30080 ──► InferenceService scoring-model
   révisions Knative (ns scoring) : kserve-container = API instrumentée (/metrics + journal JSON)
        │ scrape 15 s (PodMonitor scoring-api, port 8000, label revision)
        ▼
 Prometheus (règles scoring.rules + scoring.alerts) ──► Alertmanager ──► AlertmanagerConfig
        │                                                 scoring-slack ──► alert-sink (cluster)
        ▼
 Grafana : dashboard scoring-overview (ConfigMap versionnée, sidecar) ◄── Loki
                                                                          ▲
 Alloy : journaux de tous les pods ───────────────────────────────────────┘
 CronJob scoring-drift (*/15) : Loki (dernière heure) vs train.csv (DVC, S3) ──► Evidently PSI
        ──► Pushgateway (ml_drift_score…) ──► Prometheus ; rapport HTML ──► s3://monitoring
 calc_drift.py (poste) ──► webhook CT du Lab 6 (:8095) ──► KFP ct-pipeline
 Argo CD (Lab 6) : prod et staging suivent Git ; canary_analysis.py décide, gitops.py commite
```

Stack : kube-prometheus-stack 91.9.0 (Prometheus, Alertmanager, Grafana 13.2, operator),
Pushgateway, Loki 3.7 (monolithique, rétention 72 h), Alloy. Écarts assumés :

- **webhook.site remplacé par un récepteur dans le cluster** (`monitoring/alert-sink.yaml`) :
  aucune alerte ne sort du cluster ; il journalise les POST (format Slack) d'Alertmanager.
- **Limite mémoire de Grafana relevée de 384 Mi à 768 Mi** (`monitoring/values-monitoring.yaml`) :
  le noyau tuait Grafana au chargement du dashboard (« Memory cgroup out of memory: Killed
  process … (grafana) », code 137, `CrashLoopBackOff`).
- Réseau lent : les index Helm (`prometheus-community`, 6,8 Mo en 142 s) dépassaient le délai
  de `helm repo add` ; téléchargés avec `curl` dans le cache de Helm, puis `install.sh` relancé
  sans rafraîchir les dépôts. Les images lentes ont été tirées sur le poste et importées dans
  les nœuds.

## 2. Instrumentation et dashboard

| Métrique | Type | Labels | Question |
|---|---|---|---|
| `http_requests_total` | Counter | `method`, `handler`, `code` | Combien de requêtes, combien en 5xx, combien rejetées (422) ? |
| `ml_inference_latency_seconds` | Histogram | — | Quelle latence P95/P99 pour `/predict` ? |
| `ml_predictions_total` | Counter | `model`, `version`, `outcome` | Combien de décisions, quelle part de refus (`outcome="1"`) ? |
| `ml_prediction_score` | Histogram | — | Comment se distribuent les scores servis ? |
| `ml_predictions_by_group_total` | Counter | `attribute`, `group`, `outcome` | Le taux de refus dérive-t-il pour un groupe sensible ? |
| `ml_model_info` | Info | `model`, `model_version`, `api_version`, `threshold` | Quelle version et quel seuil sert chaque pod ? |

Plus le journal JSON de chaque prédiction (variables, score, décision), relu par le job de
drift via Loki. Cardinalité bornée : groupes issus des `bins`/`labels` de `dataset.yaml`, 20
groupes maximum par attribut.

Trafic normal (`reports/m7/img/grafana-normal.png`) : 20 req/s, P95 ≈ 4,8 ms, P99 ≈ 4,95 ms,
100 % de succès, ≈ 58 % de refus, score médian 38 %, 0 variable en dérive sur 5 000 demandes.
Pendant le drift (`reports/m7/img/grafana-drift.png`) : PSI `age` 0,843 et `credit_amount`
0,306 en rouge, 2 variables en dérive, score médian 43 %, taux de refus en hausse.

![Trafic normal](m7/img/grafana-normal.png)
![Pendant le drift](m7/img/grafana-drift.png)

## 3. Alertes

| Alerte | Condition (PromQL) | Sévérité | Runbook |
|---|---|---|---|
| `ScoringHighLatency` | `scoring:latency_p95:5m > 0.2` pendant 5 min | warning | `runbooks.md#scoringhighlatency` |
| `ScoringErrorBudgetBurn` | ratio d'erreurs > 14,4 × 0,5 % sur 1 h **et** 5 min, ou > 6 × 0,5 % sur 6 h **et** 30 min | critical | `#scoringerrorbudgetburn` |
| `ScoringDataDrift` | `ml_drift_detected == 1` (PSI > 0,25) pendant 5 min, une alerte par variable | warning | `#scoringdatadrift` |
| `ScoringPositiveRateShift` | `abs(taux de refus 5 min − 6 h) > 0.10` pendant 5 min | warning | `#scoringpositiverateshift` |
| `ScoringGroupPositiveRateShift` (mission) | même écart **par groupe sensible** > 0,10, ≥ 100 décisions, 2 min | warning | `#scoringgrouppositiverateshift` |
| `ScoringNoReplicaAvailable` | aucun pod prêt en prod pendant 2 min | critical | `#scoringnoreplicaavailable` |
| `ScoringDriftJobStale` | `time() - push_time_seconds{job="scoring-drift"} > 2700` | warning | `#scoringdriftjobstale` |

Chaîne vérifiée : alerte de test `ScoringTestSlack` → récepteur (`[FIRING]`, puis
`[RESOLVED]` à l'expiration), puis `[FIRING] ScoringDataDrift` pendant la démo
(`reports/m7/img/prometheus-alerts.png`, `alertmanager.png`).

![Prometheus : ScoringDataDrift firing](m7/img/prometheus-alerts.png)
![Alertmanager : alertes routées vers scoring-slack](m7/img/alertmanager.png)

Pourquoi un burn rate plutôt qu'un seuil brut : « plus de 1 % d'erreurs » réveille l'astreinte
pour un pic d'une minute et ne dit rien de l'objectif. Le SLO (99,5 % sur 30 jours) donne un
budget de 0,5 % ; un burn rate de 14,4 en consomme 2 % en une heure, ce qui mérite une page,
et la double fenêtre (1 h et 5 min) évite de rester en alerte une heure après la fin de
l'incident.

## 4. Démo drift → alerte → ré-entraînement

| Horodatage | Événement |
|---|---|
| 19:59:03 | début du trafic dérivé (`age × 0,6`, `credit_amount × 2,5`) ; taux de refus ≈ 66 % (contre ≈ 58 %) |
| 20:00:22 | CronJob `scoring-drift` : `age` en dérive → `ScoringDataDrift{feature="age"}` Pending |
| 20:00:51 | job `manual-run-2` : 2/20 variables en dérive, PSI `age` 0,843, `credit_amount` 0,306 ; rapport `s3://monitoring/drift-reports/drift-20261230T190051Z.html` |
| 20:01:3x | `calc_drift.py` (poste, Loki) : PSI `age` 1,171, `credit_amount` 0,429 → webhook CT `HTTP 202`, run KFP `b6ce7d05-c43c-4945-9574-afd95155b725` |
| 20:05:22 | `ScoringDataDrift{feature="age"}` Firing ; notification `[FIRING] ScoringDataDrift` reçue (résumé, description, runbook) |
| ≈ 20:07 | run KFP SUCCEEDED ; gate : v12 `promotion: rejected` (ROC AUC 0,8094, coût 108 : pas mieux que le champion v11) → pas de nouveau modèle, pas de canary automatique |

La gate a eu raison de refuser : sans meilleur modèle, ré-entraîner ne justifie pas un
changement de production. Le canary de l'étape 10 a donc porté sur la dernière image de staging.

## 5. Analyse du canary

Canary `2.1.72` (révision `00007`, même modèle v11) contre la stable `2.1.69` (`00006`),
fenêtre de 5 min, trafic normal :

| Analyse | Résultat | Décision |
|---|---|---|
| 1re (20:13, juste après la démo) | `scores` FAIL : PSI canary/stable 0,370 | ROLLBACK, **non appliqué** : la fenêtre de la stable contenait encore du trafic dérivé, pas celle du canary (on ne comparait pas les mêmes demandes) |
| 2e (20:17, 5 min de trafic normal) | 6 PASS : 0 % de 5xx, P95 4,8 / 4,8 ms, PSI des scores 0,037, refus 57,2 % / 57,2 % | CONTINUE → `gitops canary 50` |
| 3e (20:20, 50 %) | 6 PASS : PSI 0,021, refus 60,2 % / 58,2 % (+2 points) | PROMOTE → `gitops promote` (`reports/m7/canary-analysis-promotion.md`) |
| Canary défectueux (20:21, image `2.0.0` sans `/metrics`) | `observabilité` FAIL (`up=0`), le reste WAIT ; code retour 1 | ROLLBACK appliqué : `gitops(prod): rollback 0% 2.0.0` (`reports/m7/canary-analysis-rollback.md`) |

Puis `gitops deploy --env prod --canary 100` : état final

```text
NAME            READY   PREV   LATEST   LATESTREADYREVISION
scoring-model   True           100      scoring-model-predictor-00009      (image 2.1.72)
```

Historique de la prod (`git log -- k8s/overlays/prod`) : canary 10 % 2.1.72 (20:08:24) →
canary 50 % (20:18:06) → promote (20:20:47) → canary 10 % 2.0.0 (20:21:04) → rollback
(20:22:51) → canary 100 % 2.1.72 (20:23:03).

## 6. Améliorations à prévoir

- **Référence des comparaisons** : les alertes de taux de refus comparent à 6 h glissantes,
  qui absorbent un incident long (vu dans la mission) ; comparer aussi à une référence fixe
  (taux du jeu de test par groupe, publiés comme métrique) ou à `offset 1d` en production.
- **Canary sur des fenêtres comparables** : la 1re analyse a conclu ROLLBACK à cause d'une
  fenêtre polluée par le trafic précédent ; commencer la fenêtre au déploiement du canary
  (ou exiger N minutes de trafic stable) avant de juger.
- **Ré-entraînement déclenché par Alertmanager** (récepteur `webhookConfigs`, label
  `ct_trigger`) avec un service CT dans le cluster, au lieu d'un calcul relancé à la main.
- **Vérité terrain retardée** : brancher les remboursements réels (des mois plus tard) pour
  suivre ROC AUC et coût métier en production, pas seulement les signaux avant-coureurs.
- **Ressources et rétention** : Grafana à 768 Mi ; Loki et Prometheus persistants ; rétention
  des journaux de prédictions courte et accès restreint (données personnelles).
- **Dashboards par public** : une vue SLO pour l'astreinte, une vue modèle et équité pour les
  data scientists et la conformité.

## Captures

| Capture | Fichier |
|---|---|
| Dashboard, trafic normal | `reports/m7/img/grafana-normal.png` |
| Dashboard, pendant le drift | `reports/m7/img/grafana-drift.png` |
| Prometheus : alertes ScoringDataDrift | `reports/m7/img/prometheus-alerts.png` |
| Alertmanager : alertes actives | `reports/m7/img/alertmanager.png` |
| Mission : ScoringGroupPositiveRateShift Firing | `reports/m7/img/mission-alerte-groupe-firing.png` |

![Mission : ScoringGroupPositiveRateShift firing](m7/img/mission-alerte-groupe-firing.png)
