"""Couche 1 des garde-fous : on lit le SQL du modèle avant qu'il n'atteigne l'entrepôt.

On analyse l'arbre syntaxique (AST), pas le texte : chercher le mot « DROP » dans une chaîne
refuserait des requêtes honnêtes et se contournerait facilement. La règle est la liste
blanche : ce qui n'est pas explicitement autorisé est refusé.

Les deux autres couches sont dans entrepot.py et ne dépendent pas de celle-ci.
"""

from __future__ import annotations

from functools import cache

import sqlglot
from sqlglot import exp

from datapilot.catalogue import charger
from datapilot.config import MAX_LIGNES, SCHEMA_AGENT

MAX_CARACTERES = 10_000

INTERDITS = (exp.DDL, exp.DML, exp.Drop, exp.Alter, exp.Command, exp.Into)

# Fonctions que sqlglot connaît, mais qui renseignent sur le serveur et non sur les données.
FONCTIONS_SESSION = (
    exp.CurrentCatalog,
    exp.CurrentDatabase,
    exp.CurrentSchema,
    exp.CurrentSchemas,
    exp.CurrentUser,
    exp.CurrentVersion,
    exp.SessionUser,
)
# Idem pour la lecture de fichiers : sqlglot les connaît, la liste blanche ne les voit donc pas.
FONCTIONS_FICHIERS = (exp.ReadCSV, exp.ReadParquet)
# Ce qui peut suivre LATERAL. Une fonction placée là n'est pas une exp.Table : sans cette liste,
# « FROM fact_accidents, LATERAL read_csv('x') » échappait à _verifier_tables.
SOURCES_LATERAL = (exp.Subquery, exp.Unnest, exp.GenerateSeries)
# Fonctions DuckDB inconnues de sqlglot : refusées, sauf celles-ci. C'est ainsi que query(),
# query_table(), duckdb_settings() ou current_setting() sont bloquées sans avoir à les lister.
FONCTIONS_SUPPLEMENTAIRES = {
    "bar",
    "dayname",
    "isodow",
    "monthname",
    "printf",
    "strip_accents",
}


class SQLRefuse(ValueError):
    """Requête refusée. Le message est destiné au modèle : il doit l'aider à se corriger."""


@cache
def tables_autorisees() -> frozenset[str]:
    return frozenset(charger().tables)


def _cte_visibles(noeud: exp.Expression) -> set[str]:
    """CTE utilisables à cet endroit de la requête.

    Un nom de CTE ne vaut que dans sa portée : dans WITH t AS (SELECT * FROM t), le second t
    désigne la vraie table. Ignorer ce point laisserait passer une table interdite.
    """
    visibles: set[str] = set()
    cte_traversee = None
    while noeud := noeud.parent:
        if isinstance(noeud, exp.CTE):
            cte_traversee = noeud
        elif isinstance(noeud, exp.With):
            for cte in noeud.expressions:
                if cte is cte_traversee:
                    if noeud.recursive:
                        visibles.add(cte.alias.lower())
                    break
                visibles.add(cte.alias.lower())
            # On saute la requête qui porte ce WITH : ses CTE viennent d'être traitées.
            noeud = noeud.parent
        elif isinstance(noeud, exp.Query):
            visibles |= {cte.alias.lower() for cte in noeud.ctes}
    return visibles


def _verifier_tables(arbre: exp.Expression) -> None:
    for table in arbre.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            if isinstance(table.this, exp.GenerateSeries):
                continue
            raise SQLRefuse("Les fonctions de table ne sont pas autorisées après FROM.")
        nom = table.name.lower()  # DuckDB ignore la casse, même entre guillemets
        qualifiee = bool(table.db or table.catalog)
        if not qualifiee and nom in _cte_visibles(table):
            continue
        schema_permis = not table.catalog and table.db.lower() in ("", SCHEMA_AGENT)
        if not schema_permis or nom not in tables_autorisees():
            raise SQLRefuse(
                f"Table non autorisée : {table.sql(dialect='duckdb')}. "
                f"Tables disponibles : {', '.join(sorted(tables_autorisees()))}."
            )

    for lateral in arbre.find_all(exp.Lateral):
        if not isinstance(lateral.this, SOURCES_LATERAL):
            raise SQLRefuse("Les fonctions de table ne sont pas autorisées ici.")


def _verifier_fonctions(arbre: exp.Expression) -> None:
    for f in arbre.find_all(exp.Anonymous, *FONCTIONS_SESSION, *FONCTIONS_FICHIERS):
        nom = f.name if isinstance(f, exp.Anonymous) else f.sql_name()
        if nom.lower() not in FONCTIONS_SUPPLEMENTAIRES:
            raise SQLRefuse(f"Fonction non autorisée : {nom.lower()}.")


def _borner(arbre: exp.Query, max_lignes: int) -> exp.Query:
    """Ajoute un LIMIT s'il n'y en a pas. Un LIMIT plus grand est tronqué à la lecture."""
    if arbre.args.get("limit"):
        return arbre
    return arbre.limit(max_lignes)


def valider_sql(sql: str, max_lignes: int = MAX_LIGNES) -> str:
    """Renvoie la requête à exécuter, ou lève SQLRefuse.

    Le SQL renvoyé est réécrit depuis l'arbre : ce qui est exécuté est ce qui a été vérifié.
    """
    if len(sql) > MAX_CARACTERES:
        raise SQLRefuse(f"Requête trop longue (maximum {MAX_CARACTERES} caractères).")
    try:
        arbres = [
            a
            for a in sqlglot.parse(sql, read="duckdb")
            if a is not None and not isinstance(a, exp.Semicolon)
        ]
        if len(arbres) != 1:
            raise SQLRefuse("Il faut exactement une requête à la fois.")
        arbre = arbres[0]
        if not isinstance(arbre, exp.Query):
            raise SQLRefuse("Seules les requêtes de lecture (SELECT) sont autorisées.")
        if arbre.find(*INTERDITS):
            raise SQLRefuse("Instruction d'écriture détectée : lecture seule.")
        _verifier_tables(arbre)
        _verifier_fonctions(arbre)
        return _borner(arbre, max_lignes).sql(dialect="duckdb")
    except sqlglot.errors.SqlglotError as e:
        raise SQLRefuse(f"SQL illisible : {e}") from e
    except RecursionError as e:
        raise SQLRefuse("Requête trop imbriquée.") from e
