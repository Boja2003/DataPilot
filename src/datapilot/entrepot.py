"""Accès à l'entrepôt pour du SQL écrit par un modèle : lecture seule et limites strictes."""

from __future__ import annotations

import threading
from pathlib import Path

import duckdb

from datapilot.config import CHEMIN_ENTREPOT, DELAI_SQL_S, MAX_LIGNES, SCHEMA_AGENT


def connexion(chemin: Path = CHEMIN_ENTREPOT) -> duckdb.DuckDBPyConnection:
    """Connexion bridée : ni écriture, ni fichiers, ni réseau, ni changement de réglage."""
    con = duckdb.connect(str(chemin), read_only=True)
    con.execute(f"SET search_path = '{SCHEMA_AGENT}'")
    con.execute("SET memory_limit = '1GB'")
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")  # en dernier : fige les réglages
    return con


def executer_sql(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    delai_s: float = DELAI_SQL_S,
    max_lignes: int = MAX_LIGNES,
) -> list[tuple]:
    """Exécute une requête et l'interrompt (duckdb.InterruptException) après delai_s."""
    minuterie = threading.Timer(delai_s, con.interrupt)
    minuterie.start()
    try:
        return con.execute(sql).fetchmany(max_lignes)
    finally:
        minuterie.cancel()
