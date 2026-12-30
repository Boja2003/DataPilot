"""Chemins et réglages centraux : aucun chemin n'est écrit en dur ailleurs dans le code."""

from __future__ import annotations

import os
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
DOSSIER_DATA = RACINE / "data"

# Copie complète de l'entrepôt de baac-pipeline (bronze à gold) : lue seulement par preparation.py.
CHEMIN_ENTREPOT_COMPLET = DOSSIER_DATA / "warehouse.duckdb"
# Entrepôt de l'agent : le schéma gold et rien d'autre. Les fichiers .duckdb ne sont pas
# versionnés ; on peut en désigner un autre par variable d'environnement.
CHEMIN_ENTREPOT = Path(os.getenv("DATAPILOT_ENTREPOT", DOSSIER_DATA / "agent.duckdb"))
CHEMIN_CATALOGUE = DOSSIER_DATA / "catalogue.yaml"
CHEMIN_REF_DEPARTEMENTS = DOSSIER_DATA / "ref" / "departements.csv"
DOSSIER_DOCS = DOSSIER_DATA / "docs"
DOSSIER_GRAPHIQUES = RACINE / "sorties" / "graphiques"
DOSSIER_TRACES = RACINE / "sorties" / "traces"
CHEMIN_CONVERSATIONS = RACINE / "sorties" / "conversations.sqlite"  # questions en pause

# Seul schéma exposé à l'agent : bronze, silver, audit et ref restent internes au pipeline.
SCHEMA_AGENT = "gold"

# Golden set : golden.yaml sert au développement, golden_test.yaml une seule fois à la fin.
CHEMIN_GOLDEN = RACINE / "eval" / "golden.yaml"
CHEMIN_GOLDEN_TEST = RACINE / "eval" / "golden_test.yaml"
DOSSIER_RESULTATS = RACINE / "eval" / "resultats"
DOSSIER_CAMPAGNE = DOSSIER_RESULTATS / "campagne"  # étape 1.7 : bras et répétitions

# Modèle et budgets. Le nom exact du modèle servi est enregistré avec chaque résultat.
FOURNISSEUR = os.getenv("DATAPILOT_FOURNISSEUR", "ollama")
MODELES = {"ollama": "qwen3.5:4b", "mistral": "mistral-small-latest"}

# Ollama : le catalogue prend environ 9 000 tokens, le contexte doit le contenir en entier.
OLLAMA_URL = os.getenv("DATAPILOT_OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_CONTEXTE = int(os.getenv("DATAPILOT_CONTEXTE", "16384"))
OLLAMA_MAX_SORTIE = 1024

DELAI_SQL_S = 10.0
MAX_LIGNES = 1000
LIGNES_POUR_LE_MODELE = 50  # au-delà, le résultat noierait le contexte du modèle
CARACTERES_RESULTAT = 6000  # même limite, pour des lignes très larges

# Budget de l'agent : un petit modèle qui tourne en rond doit s'arrêter seul.
MAX_ETAPES = 10
