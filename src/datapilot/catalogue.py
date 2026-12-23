"""Chargement et validation du catalogue sémantique (data/catalogue.yaml).

Le catalogue est la seule description de l'entrepôt que l'agent verra. Une erreur ici devient
une erreur de SQL : on le valide donc comme du code, avec deux familles de contrôles.

- valider_structure : sans entrepôt (tourne en CI). Champs obligatoires, jointures et exemples
  qui ne citent que des tables et colonnes documentées.
- comparer_a_l_entrepot : avec l'entrepôt (en local). Le catalogue décrit exactement les
  colonnes réelles, les codes réels et les libellés réels, et chaque exemple s'exécute.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import duckdb
import sqlglot
import yaml
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify

from datapilot.config import CHEMIN_CATALOGUE

CHAMPS_TABLE = ("grain", "description", "cle", "colonnes", "jointures")
RE_JOINTURE = re.compile(r"^(\w+)\.(\w+) = (\w+)\.(\w+)$")


@dataclass(frozen=True)
class Catalogue:
    brut: dict

    @property
    def schema(self) -> str:
        return self.brut["schema"]

    @property
    def tables(self) -> dict[str, dict]:
        return self.brut["tables"]

    @property
    def exemples(self) -> list[dict]:
        return self.brut.get("exemples", [])

    def colonnes(self, table: str) -> dict[str, dict]:
        return self.tables[table]["colonnes"]


def charger(chemin: Path = CHEMIN_CATALOGUE) -> Catalogue:
    with chemin.open(encoding="utf-8") as f:
        return Catalogue(yaml.safe_load(f))


def _cles_valeurs(valeurs: dict | list) -> list:
    return list(valeurs.keys()) if isinstance(valeurs, dict) else list(valeurs)


def valider_structure(cat: Catalogue) -> list[str]:
    """Renvoie la liste des problèmes (vide si le catalogue est cohérent)."""
    erreurs: list[str] = []
    for nom, table in cat.tables.items():
        for champ in CHAMPS_TABLE:
            if not table.get(champ):
                erreurs.append(f"{nom} : champ « {champ} » manquant ou vide")
        colonnes = table.get("colonnes") or {}
        if table.get("cle") and table["cle"] not in colonnes:
            erreurs.append(
                f"{nom} : la clé {table['cle']} n'est pas une colonne documentée"
            )
        for col, desc in colonnes.items():
            if (
                not isinstance(desc, dict)
                or not desc.get("type")
                or not desc.get("description")
            ):
                erreurs.append(f"{nom}.{col} : type ou description manquant")
                continue
            libelle = desc.get("libelle")
            if libelle and libelle not in colonnes:
                erreurs.append(
                    f"{nom}.{col} : colonne libellé {libelle} non documentée"
                )
            if libelle and not isinstance(desc.get("valeurs"), dict):
                erreurs.append(
                    f"{nom}.{col} : une colonne codée doit lister code -> libellé"
                )
        for jointure in table.get("jointures") or []:
            m = RE_JOINTURE.match(jointure)
            if not m:
                erreurs.append(f"{nom} : jointure illisible « {jointure} »")
                continue
            t1, c1, t2, c2 = m.groups()
            if t1 != nom:
                erreurs.append(
                    f"{nom} : la jointure « {jointure} » doit partir de {nom}"
                )
            for t, c in ((t1, c1), (t2, c2)):
                if t not in cat.tables or c not in cat.colonnes(t):
                    erreurs.append(
                        f"{nom} : jointure « {jointure} » cite {t}.{c}, non documenté"
                    )
    for i, ex in enumerate(cat.exemples, 1):
        erreurs += [f"exemple {i} : {e}" for e in verifier_sql(cat, ex.get("sql", ""))]
        if not ex.get("question"):
            erreurs.append(f"exemple {i} : question manquante")
    return erreurs


def tables_citees(sql: str) -> set[str]:
    """Tables réelles citées par une requête (les CTE ne sont pas des tables)."""
    arbre = sqlglot.parse_one(sql, read="duckdb")
    ctes = {c.alias for c in arbre.find_all(exp.CTE)}
    return {t.name for t in arbre.find_all(exp.Table)} - ctes


def verifier_sql(cat: Catalogue, sql: str) -> list[str]:
    """Vérifie qu'une requête ne cite que des tables et colonnes du catalogue."""
    try:
        inconnues = tables_citees(sql) - set(cat.tables)
        if inconnues:
            return [f"tables absentes du catalogue : {sorted(inconnues)}"]
        # qualify rattache chaque colonne à sa table, à travers les CTE et sous-requêtes.
        qualify(
            sqlglot.parse_one(sql, read="duckdb"),
            dialect="duckdb",
            schema={
                t: {c: d["type"] for c, d in cat.colonnes(t).items()}
                for t in cat.tables
            },
        )
    except sqlglot.errors.SqlglotError as e:
        return [f"SQL invalide : {e}"]
    return []


def comparer_a_l_entrepot(cat: Catalogue, con: duckdb.DuckDBPyConnection) -> list[str]:
    """Compare le catalogue à l'entrepôt réel. Renvoie la liste des écarts."""
    erreurs: list[str] = []
    reelles = {
        t: {
            c: ty
            for c, ty in con.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = ? AND table_name = ?",
                [cat.schema, t],
            ).fetchall()
        }
        for (t,) in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = ?",
            [cat.schema],
        ).fetchall()
    }
    for t in sorted(set(reelles) ^ set(cat.tables)):
        cote = "absente du catalogue" if t in reelles else "absente de l'entrepôt"
        erreurs.append(f"table {t} {cote}")
    for t in sorted(set(reelles) & set(cat.tables)):
        documentees = cat.colonnes(t)
        for c in sorted(set(reelles[t]) ^ set(documentees)):
            cote = "non documentée" if c in reelles[t] else "absente de l'entrepôt"
            erreurs.append(f"{t}.{c} {cote}")
        for c, desc in documentees.items():
            if c not in reelles[t]:
                continue
            if desc["type"] != reelles[t][c]:
                erreurs.append(
                    f"{t}.{c} : type {desc['type']} documenté, {reelles[t][c]} réel"
                )
            if "valeurs" in desc:
                erreurs += _comparer_valeurs(con, cat.schema, t, c, desc)
    for i, ex in enumerate(cat.exemples, 1):
        try:
            con.execute(f"SET search_path = '{cat.schema}'")
            con.execute(ex["sql"]).fetchall()
        except duckdb.Error as e:
            erreurs.append(f"exemple {i} ne s'exécute pas : {e}")
    return erreurs


def _comparer_valeurs(con, schema: str, table: str, col: str, desc: dict) -> list[str]:
    erreurs = []
    q = f'SELECT DISTINCT "{col}" FROM {schema}.{table} WHERE "{col}" IS NOT NULL'
    observees = {r[0] for r in con.execute(q).fetchall()}
    documentees = set(_cles_valeurs(desc["valeurs"]))
    if inconnues := observees - documentees:
        erreurs.append(
            f"{table}.{col} : valeurs non documentées {sorted(inconnues, key=str)}"
        )
    libelle = desc.get("libelle")
    if libelle:
        q = (
            f'SELECT DISTINCT "{col}", "{libelle}" FROM {schema}.{table} '
            f'WHERE "{col}" IS NOT NULL'
        )
        for code, lib in con.execute(q).fetchall():
            if desc["valeurs"].get(code) != lib:
                erreurs.append(
                    f"{table}.{col}={code} : libellé « {desc['valeurs'].get(code)} » "
                    f"documenté, « {lib} » réel"
                )
    return erreurs
