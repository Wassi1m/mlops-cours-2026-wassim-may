# Rapport — Lab 5 : serving avec KServe

Binôme : Wassim May · Dataset : `german-credit` · Modèle : `scoring-model` v9 ·
Seuil de décision servi : 0,3182 (= `decision_threshold` du champion dans MLflow)

## 1. Résumé

Le modèle est servi par l'InferenceService `scoring-model` (namespace `scoring`) en mode
**Knative** : KServe v0.21.0 sur Knative Serving v1.23.0, avec la passerelle **Kourier**
exposée sur `localhost:30080` (routage par l'en-tête `Host`). Le prédicteur est un conteneur
personnalisé, l'image du Lab 4 `localhost:5001/scoring-api` (FastAPI + ONNX Runtime, seuil
embarqué). L'autoscaler KPA vise 200 requêtes/s par pod, de 0 pod (scale-to-zero) à 5 pods.
À la fin du lab, la **v2.0.0** (révision `00003`) sert 100 % du trafic après un canary 90/10 ;
la révision `00002` (v1.0.0) reste disponible pour un retour arrière.

## 2. Benchmark de latence

Requêtes `/predict` seulement, vraies lignes de `data/processed/test.csv`, Locust 2.46.6 sur le
même PC (12 cœurs) que le cluster kind. Runs 500 et 1000 avec `--processes 4` (voir plus bas).

| Run | Requêtes | RPS | P50 (ms) | P95 (ms) | P99 (ms) | Erreurs (%) |
|---|---|---|---|---|---|---|
| run_100 | 54118 | 453.2 | 10 | 32 | 82 | 0.00 |
| run_500 | 217240 | 1204.9 | 170 | 350 | 650 | 0.00 |
| run_1000 | 194521 | 1078.1 | 870 | 1200 | 1400 | 0.01 |

Point de saturation : le service plafonne à **≈ 1 200 requêtes/s** (run 500), avec 5 pods,
soit ≈ 240 requêtes/s par pod. Au run 1000, le débit **baisse** (1 078 requêtes/s) alors que
la charge double, et la latence décroche : P50 × 5 (170 → 870 ms), P99 × 2 (650 → 1 400 ms),
plus 20 erreurs 502 (0,01 %). En réalité la saturation commence dès le run 500 : 500
utilisateurs qui attendent 0,1 à 0,3 s demanderaient ≈ 2 500 requêtes/s si le service
suivait ; il en sert 1 200 et les requêtes font la queue (P50 de 10 à 170 ms). La loi de
Little le confirme : 1 205 req/s × (0,2 s d'attente + 0,197 s de latence) ≈ 478 utilisateurs
actifs, proche des 500.

Ce qui limite : le **nombre de pods** (plafond `maxReplicas: 5` atteint aux runs 500 et 1000)
et **ce que fait chaque pod** : un seul worker uvicorn (un processus Python) par pod, qui
plafonne vers 0,6 CPU alors que la limite est de 1 CPU. L'inférence ONNX ne coûte que 0,07 ms
(Lab 4) : le temps passe dans HTTP, JSON, Python et les deux sauts de proxy (Kourier, puis
`queue-proxy`).

**Le générateur de charge aussi peut limiter.** Un premier run 500 avec un seul processus
Locust (`reports/m5/gen1proc_500_stats.csv`) a affiché `CPU usage above 90%` et n'a mesuré que
902 requêtes/s (P50 250 ms). Avec `--processes 4`, le même service a servi 1 205 requêtes/s
(+34 %) : c'était Locust, pas KServe, qui saturait. Locust et le cluster partagent toujours
les 12 cœurs du même PC, ce qui reste une limite de la mesure.

## 3. Scale-up observé

Échantillons toutes les 2 s (`kubectl get kpa`, `kubectl top pods`), CPU des conteneurs
`kserve-container` seulement (sans `queue-proxy`). Les runs se sont enchaînés : les runs 500
et 1000 ont démarré avec des pods déjà chauds.

| Run | Pods (max observé) | CPU moyen par pod | Temps pour atteindre ce nombre de pods |
|---|---|---|---|
| run_100 | 4 | 374 m | 26 s (1 → 4 pods ; 4 pods demandés dès 12 s) |
| run_500 | 5 (`maxReplicas`) | 640 m | 24 s (4 → 5 pods, premier run 500) ; déjà 5 au second |
| run_1000 | 5 (`maxReplicas`) | 609 m | 0 s (déjà 5 pods au départ) |

Run 100 : ≈ 450 requêtes/s pour une cible effective de 140 par pod (70 % de 200) donnent
4 pods, comme prévu. Runs 500 et 1000 : plafond de 5 pods. Au run 1000, l'autoscaler voulait
toujours 5 pods, mais seuls **2 à 3 étaient prêts** pendant plus d'une minute : sous la
surcharge, la sonde `/health` de certains pods ne répondait plus à temps, et ces pods sortaient
temporairement de la répartition (d'où une partie des 502).

Scale-to-zero : délai observé avant 0 pod : **111 s** après la dernière requête (fenêtre de
60 s + délai de réduction de 30 s + délai de grâce) · démarrage à froid (`curl -w`) :
**4,3 s et 6,2 s** sur deux mesures (appel suivant : 6 à 90 ms).

## 4. Analyse canary

- Répartition observée sur 200 requêtes : **180 × 1.0.0 / 20 × 2.0.0** ; sur 1 000 requêtes
  supplémentaires : 889 × 1.0.0 / 111 × 2.0.0.
- Le split est cohérent avec 90/10. Chaque requête est un tirage au sort (loi binomiale) : sur
  200 requêtes, on attend 20 ± 4,2 (écart-type), soit 12 à 28 dans 95 % des cas ; 20 tombe
  pile. Sur 1 000 requêtes, on attend 100 ± 9,5 ; 111 est à 1,2 écart-type, et l'intervalle de
  confiance à 95 % de la part observée (9,2 % à 13,0 %) contient bien 10 %.
- Décision : **promotion** de la v2.0.0 à 100 %. Avant de promouvoir, les deux versions ont
  reçu les mêmes 200 demandes via leurs adresses dédiées (`prev-…` et `latest-…`) : écart
  maximal de probabilité 0,0, aucune décision différente, même seuil 0,3182 ; aucune erreur
  pendant le canary ; `/version` répond `2.0.0` avec le modèle v9. La v2 n'ajoute qu'une route,
  le risque était donc faible. Limite : la décision est manuelle (`kubectl patch`), sans
  comparaison automatique des latences et des erreurs des deux révisions sous charge.

## 5. Points d'amélioration

- **Plus de pods n'aide pas sur ce poste** : la mission (`reports/mission-m5.md`) a montré
  que `maxReplicas: 10` dégrade le P95, parce que le PC est saturé (2,8 % de CPU libre) :
  Locust et le cluster se partagent les mêmes 12 cœurs. Mesure utile : relancer les runs avec
  Locust sur une autre machine, au moins 3 fois par configuration.
- **Des pods qui ne sortent plus de la répartition sous charge** : au run 1000, seuls 2 à 3
  pods sur 5 étaient prêts, et 1 à 2 en moyenne pendant la mission. Sonde `readinessProbe`
  plus tolérante (`timeoutSeconds`, `failureThreshold`). Mesure : `ACTUALSCALE` qui reste à 5
  pendant tout le run et aucune erreur 502.
- **Pas de démarrage à froid pour le client** : `minReplicas: 1` aux heures ouvrées (ADR à
  écrire : coût d'un pod permanent contre 4 à 6 s d'attente). Mesure : latence du premier
  appel après 5 min sans trafic, sous 100 ms.
- **Le scoring de masse en batch** : 50 demandes par requête multiplient le débit par près de
  4 (section 6). Mesure : prédictions/s et durée totale d'un job nocturne.

## 6. (Optionnel) Comparatif des serveurs et bonus batch

Comparatif des serveurs non réalisé : l'image Triton pèse ≈ 6 Go et le disque du poste est
rempli à 95 %. Seule la ligne FastAPI est mesurée (run 100, 4 pods).

| Serveur | Protocole | P50 (ms) | P95 (ms) | P99 (ms) | Image | Mémoire du pod |
|---|---|---|---|---|---|---|
| FastAPI + ONNX Runtime (`scoring-model`) | V1 `/predict` | 10 | 32 | 82 | 374 Mo | ≈ 100 Mi (+ 40 Mi `queue-proxy`) |
| BentoML + scikit-learn (`scoring-bento`) | V1 `/predict` | non mesuré | non mesuré | non mesuré | 995 Mo (Lab 4) | non mesuré |
| Triton + ONNX Runtime (`scoring-triton`) | V2 | non mesuré | non mesuré | non mesuré | ≈ 6 Go | non mesuré |

Bonus batch (`BATCH_SIZE=50`, 20 utilisateurs, 1 min) : 91,0 requêtes/s × 50 = **≈ 4 550
prédictions/s** (contre 1 205 au mieux en unitaire), avec un seul pod et une latence de
P50 15 ms / P99 65 ms : regrouper les demandes divise le coût par prédiction.
