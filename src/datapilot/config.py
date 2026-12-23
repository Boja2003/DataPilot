"""Chemins et réglages centraux : aucun chemin n'est écrit en dur ailleurs dans le code."""

from __future__ import annotations

import os
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
DOSSIER_DATA = RACINE / "data"

# L'entrepôt n'est pas versionné (185 Mo) : on peut en désigner un autre par variable d'environnement.
CHEMIN_ENTREPOT = Path(
    os.getenv("DATAPILOT_ENTREPOT", DOSSIER_DATA / "warehouse.duckdb")
)
CHEMIN_CATALOGUE = DOSSIER_DATA / "catalogue.yaml"
CHEMIN_REF_DEPARTEMENTS = DOSSIER_DATA / "ref" / "departements.csv"

# Seul schéma exposé à l'agent : bronze, silver, audit et ref restent internes au pipeline.
SCHEMA_AGENT = "gold"

# Golden set : golden.yaml sert au développement, golden_test.yaml une seule fois à la fin.
CHEMIN_GOLDEN = RACINE / "eval" / "golden.yaml"
CHEMIN_GOLDEN_TEST = RACINE / "eval" / "golden_test.yaml"
