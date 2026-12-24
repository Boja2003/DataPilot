"""Accès à l'entrepôt pour du SQL écrit par un modèle : lecture seule et limites strictes.

Trois couches, chacune utile même si les autres ont un trou :
1. garde_fous.valider_sql : la requête est une lecture des tables du catalogue ;
2. connexion : lecture seule, sans fichiers ni réseau, sur un fichier qui ne contient que gold ;
3. executer_sql et interroger : délai maximal et nombre de lignes borné.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path

import duckdb

from datapilot.config import CHEMIN_ENTREPOT, DELAI_SQL_S, MAX_LIGNES, SCHEMA_AGENT
from datapilot.garde_fous import valider_sql


def connexion(chemin: Path = CHEMIN_ENTREPOT) -> duckdb.DuckDBPyConnection:
    """Connexion bridée : ni écriture, ni fichiers, ni réseau, ni changement de réglage."""
    con = duckdb.connect(str(chemin), read_only=True)
    con.execute(f"SET search_path = '{SCHEMA_AGENT}'")
    con.execute("SET memory_limit = '1GB'")
    con.execute("SET max_temp_directory_size = '1GB'")  # débordement sur disque borné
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


@dataclass(frozen=True)
class Resultat:
    sql: str  # la requête réellement exécutée
    colonnes: list[str]
    lignes: list[tuple]
    tronque: bool  # il y avait plus de lignes que max_lignes
    duree_s: float


def interroger(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    delai_s: float = DELAI_SQL_S,
    max_lignes: int = MAX_LIGNES,
) -> Resultat:
    """Point d'entrée de l'agent : les trois couches à la suite.

    Lève SQLRefuse (couche 1), duckdb.InterruptException (délai) ou duckdb.Error.
    """
    # Une ligne de plus que le maximum : c'est ce qui permet de savoir qu'on a tronqué.
    sql_valide = valider_sql(sql, max_lignes + 1)
    debut = time.perf_counter()
    # Une session par requête : rien (table temporaire, USE...) ne survit à la suivante.
    with con.cursor() as session:
        session.execute(f"SET search_path = '{SCHEMA_AGENT}'")
        lignes = executer_sql(session, sql_valide, delai_s, max_lignes + 1)
        colonnes = [c[0] for c in session.description]
    return Resultat(
        sql=sql_valide,
        colonnes=colonnes,
        lignes=lignes[:max_lignes],
        tronque=len(lignes) > max_lignes,
        duree_s=round(time.perf_counter() - debut, 3),
    )
