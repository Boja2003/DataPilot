"""Coût d'une requête, estimé sans l'exécuter.

Lire toute une table est gratuit ici : 870 000 lignes prennent quelques millisecondes. Ce qui coûte,
c'est une jointure qui multiplie les lignes. On regarde donc la plus grosse étape du plan
d'exécution, et non la présence d'un filtre.
"""

from __future__ import annotations

import json
from math import prod

import duckdb

from datapilot.config import SCHEMA_AGENT
from datapilot.garde_fous import SQLRefuse, valider_sql

# Les requêtes normales restent sous le million de lignes, les jointures ratées de la campagne
# 1.7 vont de 5 millions à 7 milliards.
SEUIL_APPROBATION = 10_000_000


def _plus_grosse_etape(noeud: dict) -> tuple[int, int]:
    """(lignes en sortie de ce nœud, maximum sur tout le sous-arbre)."""
    enfants = [_plus_grosse_etape(e) for e in noeud.get("children", [])]
    estimation = noeud.get("extra_info", {}).get("Estimated Cardinality")
    if estimation is not None:
        lignes = int(estimation)
    elif noeud["name"] == "CROSS_PRODUCT":  # DuckDB n'affiche pas d'estimation pour lui
        lignes = prod(sortie for sortie, _ in enfants)
    else:
        lignes = max((sortie for sortie, _ in enfants), default=0)
    return lignes, max([lignes, *(m for _, m in enfants)])


def lignes_estimees(con: duckdb.DuckDBPyConnection, sql: str) -> int:
    """0 si la requête est invalide : run_sql expliquera l'erreur mieux que nous."""
    try:
        valide = valider_sql(sql)
        with con.cursor() as session:
            session.execute(f"SET search_path = '{SCHEMA_AGENT}'")
            plan = session.execute(f"EXPLAIN (FORMAT json) {valide}").fetchone()[1]
    except (SQLRefuse, duckdb.Error):
        return 0
    return max((_plus_grosse_etape(n)[1] for n in json.loads(plan)), default=0)
