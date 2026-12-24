"""Outil search_schema : la partie du catalogue utile à une question.

La baseline recevait tout le catalogue à chaque question. Ici, on ne donne que les tables
utiles, avec leurs jointures, leurs pièges et les exemples les plus proches.
"""

from __future__ import annotations

import csv
import re
from functools import cache

from datapilot.catalogue import Catalogue, charger
from datapilot.config import CHEMIN_REF_DEPARTEMENTS
from datapilot.recherche import Index

NB_DIMENSIONS = 3
NB_EXEMPLES = 2


def _faits(cat: Catalogue) -> list[str]:
    return [t for t in cat.tables if t.startswith("fact_")]


def _colonnes_propres(cat: Catalogue, table: str) -> set[str]:
    """Colonnes que cette table est seule à avoir : les citer, c'est parler d'elle."""
    autres = {c for t in cat.tables if t != table for c in cat.colonnes(t)}
    return set(cat.colonnes(table)) - autres


def _concerne(cat: Catalogue, texte: str, table: str) -> bool:
    cites = set(re.findall(r"\w+", texte))
    # « int » ou « com » sont trop courts pour désigner sûrement une colonne.
    propres = {c for c in _colonnes_propres(cat, table) if len(c) > 3}
    return table in cites or bool(cites & propres)


def _texte_indexe(cat: Catalogue, table: str) -> str:
    desc = cat.tables[table]
    morceaux = [table.replace("_", " "), desc["grain"], desc["description"]]
    for nom, col in desc["colonnes"].items():
        morceaux += [nom.replace("_", " "), col["description"]]
        morceaux.append(str(col.get("valeurs", "")))
    # « métropole » n'est défini que dans les définitions, qui renvoient à dim_geographie.
    morceaux += [
        f"{terme} {sens}"
        for terme, sens in cat.brut["definitions"].items()
        if table in sens
    ]
    if table == "ref_departements":  # on parle de « Gironde », pas de « département »
        with CHEMIN_REF_DEPARTEMENTS.open(encoding="utf-8") as f:
            for ligne in csv.DictReader(f):
                morceaux += [ligne["nom_departement"], ligne["nom_region"]]
    return " ".join(morceaux)


@cache
def _index() -> tuple[Catalogue, list[str], Index, Index]:
    cat = charger()
    dimensions = [t for t in cat.tables if t not in _faits(cat)]
    return (
        cat,
        dimensions,
        Index([_texte_indexe(cat, t) for t in dimensions]),
        Index([ex["question"] for ex in cat.exemples]),
    )


def _voisines(cat: Catalogue, table: str) -> set[str]:
    """Tables qu'une jointure du catalogue relie à celle-ci."""
    return {j.split(" = ")[1].split(".")[0] for j in cat.tables[table]["jointures"]}


def tables_utiles(question: str) -> list[str]:
    """Les deux tables de faits, les dimensions les plus proches et ce qui les relie."""
    cat, dimensions, index, _ = _index()
    faits = _faits(cat)
    choisies = {dimensions[i] for i in index.chercher(question, NB_DIMENSIONS)}
    # Deux dimensions reliées entre elles vont ensemble : dim_geographie n'a que des codes,
    # et ref_departements, qui a les noms, n'est reliée à aucune table de faits.
    for table in list(choisies):
        choisies |= _voisines(cat, table) - set(faits)
    return faits + [d for d in dimensions if d in choisies]


def _rendre_table(cat: Catalogue, table: str, choisies: list[str]) -> str:
    desc = cat.tables[table]
    lignes = [f"TABLE {table} : {desc['grain']}. {desc['description']}"]
    for nom, col in desc["colonnes"].items():
        ligne = f"- {nom} ({col['type']}) : {col['description']}"
        valeurs = col.get("valeurs")
        if isinstance(valeurs, dict):
            ligne += " Codes : " + " ; ".join(f"{k} = {v}" for k, v in valeurs.items())
        elif valeurs:
            ligne += " Valeurs : " + " ; ".join(f"'{v}'" for v in valeurs)
        if col.get("libelle"):
            ligne += f". Libellé en clair dans {col['libelle']}"
        lignes.append(ligne)
    for jointure in desc["jointures"]:
        if jointure.split(" = ")[1].split(".")[0] in choisies:
            lignes.append(f"Jointure : {jointure}")
    return "\n".join(lignes)


def search_schema(question: str) -> str:
    cat, dimensions, _, index_exemples = _index()
    choisies = tables_utiles(question)
    absentes = [t for t in dimensions if t not in choisies]
    # Un piège sur une table non fournie est du bruit ; un piège général est toujours donné.
    pieges = [
        p
        for p in cat.brut["pieges"]
        if any(_concerne(cat, p, t) for t in choisies)
        or not any(_concerne(cat, p, t) for t in absentes)
    ]
    blocs = [_rendre_table(cat, t, choisies) for t in choisies]
    if absentes:
        autres = " ; ".join(
            f"{t} ({cat.tables[t]['description'].strip().rstrip('.')})"
            for t in absentes
        )
        blocs.append(f"AUTRES TABLES, non détaillées ici : {autres}")
    definitions = cat.brut["definitions"].items()
    blocs.append("DÉFINITIONS\n" + "\n".join(f"- {t} : {s}" for t, s in definitions))
    blocs.append("PIÈGES\n" + "\n".join(f"- {p}" for p in pieges))
    exemples = [cat.exemples[i] for i in index_exemples.chercher(question, NB_EXEMPLES)]
    if exemples:
        blocs.append(
            "EXEMPLES\n"
            + "\n".join(f"-- {e['question']}\n{e['sql'].strip()}" for e in exemples)
        )
    return "\n\n".join(blocs)
