# Mission Lab 7 — Un incident invisible sur vos tableaux de bord

Binôme : Wassim May

## 1. Le problème

Un canal partenaire envoie des demandes de **moins de 25 ans avec des montants triplés**. Le
taux de refus de ce groupe passe de 68 % à 79 %, mais le taux global ne bouge que de
+1,2 point : `ScoringPositiveRateShift` (seuil de 10 points, global) ne se déclenche pas, et le
drift du montant reste à la limite du seuil. Une hausse brutale des refus pour un groupe
protégé (l'âge) passe sans alerte. Ajout d'une alerte **par groupe sensible**,
`ScoringGroupPositiveRateShift`, avec son runbook.

## 2. La démarche

1. **Chercher un angle mort.** Les alertes existantes surveillent le service (latence,
   erreurs, pods), le drift (PSI par variable, toutes demandes confondues) et le taux de refus
   **global**. La métrique `ml_predictions_by_group_total` existe et le dashboard l'affiche,
   mais aucune règle ne la lit : un groupe minoritaire (≈ 20 % du trafic) peut changer seul.
2. **Provoquer l'incident** avec `monitoring/incident_traffic.py` (versionné) : trafic réel de
   `test.csv` à 20 req/s, montant × 3 pour les demandes du groupe `<25` (groupe et variable
   lus dans `dataset.yaml`).
3. **Montrer le silence** : après 5 minutes, aucune alerte sur le taux de refus. Le CronJob de
   drift de 20:30 a marqué `credit_amount` à 0,255 (seuil 0,25), sur une fenêtre d'une heure
   qui contenait encore la démo de drift de l'étape 9 : il dit qu'une variable bouge, pas que
   des jeunes sont refusés.
4. **Ajouter la détection** (`monitoring/scoring-alerts.yaml`) : trois règles d'enregistrement
   par `(namespace, attribute, group)` (taux de refus sur 5 min et 6 h, volume), puis
   l'alerte : écart > 10 points, au moins 100 décisions du groupe sur 5 min (pas d'alerte sur
   une poignée de demandes), pendant 2 min. Runbook ajouté à `monitoring/runbooks.md`.
5. **Ce qui n'a pas marché tout de suite** : un seuil de 15 points (premier choix) ne se
   déclenchait pas, l'écart mesuré n'étant que de 10,7 points ; aligné sur le seuil global
   (10 points), qui a fait ses preuves sur le trafic normal (écart par groupe sur 5 min resté
   sous 5 points pendant tout le lab).

## 3. La preuve

Incident de 20:25:33 à 20:35:42 (générateur : « groupe <25 : 2312 demandes, 78,9 % de refus »).

**Avant** (20:30:25, règles d'origine) :

```text
taux de refus par groupe d'âge, 5 min :   >=25 : 0.564    <25 : 0.790
même chose, 6 h :                        >=25 : 0.560    <25 : 0.683
écart global 5 min - 6 h (alerte à 0,10) : 0.012
alertes actives ou en attente : ScoringDataDrift/credit_amount (pending, PSI 0.255)
                                 aucune alerte de taux de refus
```

**Après** (règle appliquée à 20:31:14, même incident en cours) :

```text
$ kubectl apply -f monitoring/scoring-alerts.yaml
20:32:00 ScoringGroupPositiveRateShift{attribute="age", group="<25"} : pending
20:34:00 ScoringGroupPositiveRateShift{attribute="age", group="<25"} : firing
$ kubectl logs -n monitoring deploy/alert-sink | grep ALERTE
ALERTE /slack ["[FIRING] ScoringGroupPositiveRateShift"]
```

![ScoringGroupPositiveRateShift firing](m7/img/mission-alerte-groupe-firing.png)

**Résolution** : incident arrêté à 20:35:42, trafic normal relancé → alerte inactive à
20:36:04. `make check-m7` reste vert sur tout ce qu'il vérifiait (règles chargées, santé ok).

## 4. Les limites

- **Référence glissante** : la comparaison à 6 h absorbe l'incident ; à la fin, le groupe était
  encore à 76,8 % de refus sur 5 min, mais l'écart était déjà repassé sous 10 points. Un
  incident de plusieurs heures finirait par disparaître de l'alerte. Il faudrait une
  référence fixe : taux de refus du jeu de test par groupe, publiés comme métrique.
- **Groupes trop petits** : sous 100 décisions en 5 min (attribut rare, faible trafic), aucune
  alerte ; il faudrait une fenêtre plus longue pour ces groupes.
- **Un écart n'est pas une injustice** : le modèle peut refuser à raison des demandes plus
  risquées (ici, des montants triplés). L'alerte signale un changement à expliquer, pas une
  discrimination prouvée ; l'analyse d'équité (Lab 8) et la vérité terrain restent nécessaires.
- **Attributs absents des features** : un attribut sensible « d'audit seulement » n'arrive pas à
  l'API et ne peut pas être suivi ainsi.
- Mesuré sur un seul incident, sur un cluster de TP dont la référence de 6 h contenait aussi
  la démo de drift de l'étape 9.
