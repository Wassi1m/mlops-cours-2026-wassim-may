# Mission Lab 5 — Tenir la charge mieux, sans changer de machine

Binôme : Wassim May · Charge : 1 000 utilisateurs, 3 min,
`--processes 4`, même PC (12 cœurs) pour Locust et le cluster kind.

## 1. Le problème

Au run 1000, le service sature : le débit plafonne vers 1 100 requêtes/s, la latence explose
(P95 > 1 s, P99 de plusieurs secondes) et des erreurs 502 apparaissent. Aucun des deux
changements essayés ne donne une amélioration **reproductible** de 25 % : `maxReplicas` 5 → 10
dégrade tout, et `minReplicas` 1 → 5 a divisé les erreurs par 20 au premier essai mais les a
multipliées par 6 au second. La vraie cause trouvée en chemin : sous la surcharge, les pods
**échouent leur sonde de disponibilité** et sortent de la répartition (1 à 2 pods prêts en
moyenne sur 5 demandés), ce qui surcharge les autres.

## 2. La démarche

Chaque essai part de la même configuration de référence (`serving/mission/isvc-0-baseline.yaml`
= configuration promue à l'étape 7, image 2.0.0), change **un seul paramètre**, et part du même
état (le nombre de pods de `minReplicas`, les autres révisions à zéro). Mesures : Locust (CSV
dans `reports/m5/mission/`), pods et CPU toutes les 2 s, `kubectl top nodes` à 100 s.

1. **Hypothèse 1 : le plafond de pods limite le débit.** Au run 1000 de l'étape 6, les 5 pods
   étaient au maximum (`maxReplicas: 5`). Essai 1 : `maxReplicas` 5 → 10
   (`isvc-1-maxreplicas10.yaml`). **Échec** : 10 pods prêts, mais un débit plus bas, un P95 plus
   haut (+25 %) et deux fois plus d'erreurs. Le CPU total des pods reste vers 3,8 cœurs : il
   est seulement réparti sur plus de pods (≈ 0,38 CPU chacun au lieu de 0,65).
2. **Diagnostic.** Pendant une charge de 1 000 utilisateurs : l'activator n'est **pas** dans le
   chemin des requêtes (`kubectl get sks` : mode `Serve`) ; les passerelles Kourier montent à
   6 réplicas (≈ 0,2 CPU chacune) ; surtout, le **PC est saturé** (`top` : 2,8 % de CPU libre).
   Locust (4 processus), Kourier, les `queue-proxy`, les pods et le navigateur se partagent les
   12 cœurs. Le débit total est donc borné par la machine, pas par la configuration de
   l'InferenceService : ajouter des pods ne peut pas aider.
3. **Hypothèse 2 : la montée en charge allonge la queue.** Avec `minReplicas: 1`, chaque essai
   démarre avec un seul pod : l'autoscaler met plusieurs dizaines de secondes à en avoir 5
   prêts, pendant lesquelles 1 000 utilisateurs s'accumulent ; les pods qui démarrent sous
   cette surcharge échouent leurs sondes, d'où des 502 et une longue traîne de latence. Indice :
   le run 1000 de l'étape 6, parti de 5 pods chauds, avait un P95 de 1 200 ms. Essai 2 :
   `minReplicas` 1 → 5 (`isvc-2-minreplicas5.yaml`).
4. **Répétition.** Le PC étant saturé, chaque mesure est bruitée : la référence et l'essai 2
   ont été mesurés deux fois, en alternance. Le premier essai 2 semblait concluant (erreurs
   −95 %, P99 −55 %, P95 −19 %) ; le second l'a contredit (P95 2,4 s, 239 erreurs).
5. **Ce que montrent les échantillons de pods.** Le nombre moyen de pods **prêts** pendant le
   run (`ACTUALSCALE` du KPA) varie de 1,1 à 3,7 pour la même configuration, alors que
   l'autoscaler en demande 5 (et 5 pods sont `Running`). Sous la surcharge, l'unique worker
   uvicorn d'un pod ne répond plus à temps à `/health` : la sonde échoue, Knative retire le
   pod de la répartition, les pods restants prennent sa part et échouent à leur tour. C'est
   cette cascade, et non le nombre de pods, qui explique les 502 et l'écart entre deux runs
   identiques.

## 3. La preuve

Commandes (racine du repo), pour chaque essai :

```bash
kubectl apply -f serving/mission/isvc-<n>-<essai>.yaml
# attendre la révision prête et minReplicas pods en Running, puis :
ISVC_HOST=scoring-model-predictor.scoring.example.com uv run locust -f serving/locustfile.py \
    --host http://localhost:30080 --users 1000 --spawn-rate 100 --run-time 3m --headless \
    --processes 4 --csv=reports/m5/mission/<essai>
uv run python serving/locust_report.py "reports/m5/mission/essai*"
```

Résultats (`reports/m5/mission/*_stats.csv`) :

| Essai | Changement | RPS | P50 (ms) | P95 (ms) | P99 (ms) | Erreurs | Pods prêts (moy.) |
|---|---|---|---|---|---|---|---|
| 0 — référence | aucun | 1148 | 480 | 1600 | 4200 | 47 (0,023 %) | 3,7 |
| 0 bis — référence | aucun | 890 | 840 | 1300 | 3600 | 6 (0,004 %) | 1,1 |
| 1 | `maxReplicas` 5 → 10 | 1054 | 470 | 2000 | 5700 | 76 (0,040 %) | 6,6 |
| 2 | `minReplicas` 1 → 5 | 1032 | 890 | 1300 | 1900 | 2 (0,001 %) | 2,1 |
| 2 bis | `minReplicas` 1 → 5 | 949 | 1200 | 2400 | 5500 | 239 (0,140 %) | 1,5 |

Lecture : entre les deux références, le P95 varie de 19 % et les erreurs d'un facteur 8 sans
rien changer. Aucun essai ne sort de ce bruit de façon reproductible : l'objectif de 25 %
n'est **pas atteint**. Diagnostic sous charge (1 000 utilisateurs) : `kubectl get sks -n
scoring` → révision en mode `Serve` (activator hors du chemin) ; `top` → 2,8 % de CPU libre
sur le PC ; `kubectl top pods -n kourier-system` → 6 passerelles à ≈ 0,2 CPU.

## 4. Les limites

- **Le bruit de mesure** : les deux références diffèrent de 23 % sur le débit et de 19 % sur le
  P95 dans des conditions identiques. Le PC sert à la fois de générateur de charge et de
  cluster, avec un navigateur ouvert : deux mesures par configuration ne suffisent pas pour
  un intervalle de confiance. Une mesure propre demanderait Locust sur une autre machine et
  au moins 5 runs par configuration.
- **Le débit maximal ne bouge pas** : `minReplicas: 5` ne rend pas le service plus rapide, il
  évite seulement la phase de montée en charge, et ses pods chauds sortent eux aussi de la
  répartition quand leur sonde échoue.
- **La piste suivante (non mesurée)** : une sonde de disponibilité plus tolérante sous charge
  (`timeoutSeconds`, `failureThreshold` et `periodSeconds` explicites dans `readinessProbe`),
  pour que les 5 pods restent dans la répartition. Mesure attendue : pods prêts ≈ 5 pendant
  tout le run, erreurs 502 proches de zéro, sur au moins 3 runs. Risque : un pod réellement
  bloqué resterait plus longtemps dans la répartition.
- **Le coût de l'essai 2** : 5 pods en permanence au lieu de 0 à 1, soit ≈ 1 CPU demandé
  (5 × 200m de `requests`) et ≈ 700 Mi de mémoire (pod + `queue-proxy`) réservés même la
  nuit, et plus de scale-to-zero. En échange, aucun démarrage à froid (4 à 6 s mesurés). Un
  compromis : `minReplicas: 5` aux heures ouvrées seulement, ou un minimum plus bas (2 ou 3)
  à mesurer.
- **Non essayé** : plusieurs workers uvicorn par pod ou `containerConcurrency` ; sur ce PC
  saturé, ils ne pouvaient pas ajouter de CPU.
