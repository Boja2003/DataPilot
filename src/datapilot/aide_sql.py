"""Conseils ajoutés aux résultats de run_sql, pour que le modèle puisse se corriger.

DuckDB propose des noms proches par l'orthographe, tous types confondus. Le catalogue permet
de dire mieux : dans quelle table se trouve vraiment la colonne, et quelles valeurs elle prend.
"""

from __future__ import annotations

import re
from difflib import get_close_matches

import sqlglot
from sqlglot import exp

from datapilot.catalogue import Catalogue, tables_citees

RE_COLONNE = re.compile(r'column (?:named )?"([^"]+)"(?: not found|\s*$)', re.MULTILINE)
RE_ALIAS = re.compile(r'Referenced table "([^"]+)" not found')


def conseil_erreur(cat: Catalogue, sql: str, erreur: str) -> str:
    """Suggestion pour une erreur DuckDB ; chaîne vide si on n'a rien d'utile à dire."""
    if m := RE_ALIAS.search(erreur):
        return (
            f"L'alias ou la table « {m[1]} » est utilisé mais n'apparaît ni dans FROM "
            "ni dans un JOIN."
        )
    if not (m := RE_COLONNE.search(erreur)):
        return ""
    nom = m[1].lower()
    if tables := [t for t in cat.tables if nom in cat.colonnes(t)]:
        jointures = [
            j
            for t in tables
            for j in cat.tables[t]["jointures"]
            if j.split(" = ")[1].split(".")[0] in tables_citees(sql)
        ]
        conseil = f"La colonne « {nom} » existe dans : {', '.join(tables)}."
        return conseil + (f" Jointure : {' ou '.join(jointures)}." if jointures else "")
    citees = tables_citees(sql) & set(cat.tables)
    noms = {c: t for t in citees for c in cat.colonnes(t)}
    if proches := get_close_matches(nom, noms, n=3, cutoff=0.6):
        liste = ", ".join(f"{noms[c]}.{c}" for c in proches)
        return f"Colonne inconnue « {nom} », colonnes proches : {liste}."
    return f"Colonne inconnue « {nom} » : appelle search_schema."


def _valeurs_permises(cat: Catalogue, colonne: str) -> set[str] | None:
    """Valeurs texte possibles d'une colonne, ou None si le catalogue ne les liste pas."""
    permises: set[str] = set()
    for table in cat.tables:
        for nom, desc in cat.colonnes(table).items():
            valeurs = desc.get("valeurs")
            if nom == colonne and desc["type"] == "VARCHAR" and valeurs:
                permises |= set(valeurs)
            elif desc.get("libelle") == colonne:
                permises |= set(valeurs.values()) | {"Non renseigné"}
    return permises or None


def conseils_valeurs(cat: Catalogue, sql: str) -> list[str]:
    """Repère les filtres sur un texte qui n'existe pas : ils renvoient 0 sans erreur."""
    conseils = []
    for test in sqlglot.parse_one(sql, read="duckdb").find_all(exp.EQ, exp.In):
        if isinstance(test, exp.In):
            colonne, valeurs = test.this, test.expressions
        elif isinstance(test.this, exp.Literal):
            colonne, valeurs = test.expression, [test.this]
        else:
            colonne, valeurs = test.this, [test.expression]
        if not isinstance(colonne, exp.Column):
            continue
        permises = _valeurs_permises(cat, colonne.name.lower())
        textes = {v.this for v in valeurs if isinstance(v, exp.Literal) and v.is_string}
        if permises and (absentes := textes - permises):
            conseils.append(
                f"« {', '.join(sorted(absentes))} » n'existe pas dans {colonne.name}. "
                f"Valeurs possibles : {' ; '.join(sorted(permises))}."
            )
    return conseils
