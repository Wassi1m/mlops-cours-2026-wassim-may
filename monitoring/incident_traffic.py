"""Incident silencieux pour la mission du Lab 7 : un seul groupe de clients change.

Trafic réel (lignes de data/processed/test.csv), comme monitoring/traffic.py, mais pour les
demandes d'un groupe sensible (par défaut : l'attribut d'âge de dataset.yaml, groupe « <25 »),
une variable est multipliée (par défaut : la 2e variable numérique, le montant, x 3). Scénario :
un canal partenaire qui démarche les jeunes avec des montants gonflés. Le taux de refus de ce
groupe s'envole, le taux global bouge peu.

    uv run python monitoring/incident_traffic.py --url http://localhost:30080 \\
        --host-header scoring-model-predictor.scoring.example.com --duration 600
"""

import argparse
import sys
import time
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT))
from src.dataset_config import load_config  # noqa: E402

p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
p.add_argument("--url", default="http://localhost:30080")
p.add_argument("--host-header", default="")
p.add_argument("--rate", type=float, default=20.0, help="requêtes par seconde")
p.add_argument("--duration", type=float, default=600, help="secondes (0 : sans fin)")
p.add_argument("--group", default=None, help="groupe visé de l'attribut (défaut : 1er label)")
p.add_argument("--column", default=None, help="variable déformée (défaut : 2e numérique)")
p.add_argument("--factor", type=float, default=3.0)
args = p.parse_args()

cfg = load_config(ROOT / "dataset.yaml")
attr = next(s for s in cfg.sensitive if s.bins)  # attribut découpé en groupes (l'âge)
group = args.group or attr.labels[0]
column = args.column or cfg.numeric[1]
pool = pd.read_csv(ROOT / "data/processed/test.csv")[cfg.features]
in_group = pool.index[attr.groups(pool) == group]
rng = np.random.default_rng(0)
headers = {"Host": args.host_header} if args.host_header else {}
client = httpx.Client(base_url=args.url, headers=headers, timeout=10)
print(
    f"Incident -> {args.url}/predict : {attr.column} {group} : {column} x {args.factor} "
    f"({len(in_group)}/{len(pool)} lignes du groupe)"
)

start, last, sent, hit, refused_group, n_group = time.monotonic(), 0.0, 0, 0, 0, 0
while args.duration <= 0 or time.monotonic() - start < args.duration:
    tick = time.monotonic()
    row = pool.iloc[[rng.integers(0, len(pool))]].copy()
    target = row.index[0] in in_group
    if target:
        row[column] = row[column] * args.factor
    instance = row.astype(object).where(row.notna(), None).to_dict("records")
    try:
        r = client.post("/predict", json={"instances": instance})
        r.raise_for_status()
        pred = r.json()["predictions"][0]["prediction"]
        sent += 1
        if target:
            n_group += 1
            refused_group += pred
    except (httpx.HTTPError, KeyError, ValueError) as e:
        print(f"  erreur : {e}")
    if time.monotonic() - last >= 30:
        last = time.monotonic()
        print(
            f"  {time.monotonic() - start:5.0f} s · {sent} demandes · groupe {group} : "
            f"{n_group} demandes, {refused_group / max(n_group, 1):.1%} de refus"
        )
    time.sleep(max(0.0, 1 / args.rate - (time.monotonic() - tick)))
