"""Prépare la copie de l'entrepôt utilisée par l'agent.

L'entrepôt produit par baac-pipeline ne contient que des codes département ('13', '2A', '971').
Un utilisateur parle de « Bouches-du-Rhône » ou de « Bretagne » : on ajoute donc la table
gold.ref_departements (code, nom, région).

Le référentiel est versionné dans data/ref/departements.csv pour que l'entrepôt puisse être
reconstruit à l'identique sans réseau. On le régénère au besoin avec --telecharger.

Le schéma gold est ensuite copié seul dans data/agent.duckdb. DuckDB n'a pas de droits par
schéma : une connexion en lecture seule sur l'entrepôt complet lit aussi bronze et silver.
La seule façon sûre d'en interdire l'accès à l'agent est qu'ils ne soient pas dans son fichier.

    uv run python -m datapilot.preparation               # table et entrepôt de l'agent
    uv run python -m datapilot.preparation --telecharger # rafraîchit d'abord le CSV
"""

from __future__ import annotations

import argparse
import csv
import json
import urllib.request
from pathlib import Path

import duckdb

from datapilot.config import (
    CHEMIN_ENTREPOT,
    CHEMIN_ENTREPOT_COMPLET,
    CHEMIN_REF_DEPARTEMENTS,
    SCHEMA_AGENT,
)

API_GEO = "https://geo.api.gouv.fr"
COLONNES = ["dep", "nom_departement", "code_region", "nom_region"]

# Collectivités d'outre-mer présentes dans BAAC depuis 2019, absentes de l'API des départements
# (ce ne sont pas des départements). Codes repris de la notice ONISR et du COG de l'Insee.
COLLECTIVITES = [
    ("975", "Saint-Pierre-et-Miquelon"),
    ("977", "Saint-Barthélemy"),
    ("978", "Saint-Martin"),
    ("986", "Wallis-et-Futuna"),
    ("987", "Polynésie française"),
    ("988", "Nouvelle-Calédonie"),
]
REGION_COLLECTIVITES = "Collectivités d'outre-mer"


def _lire_json(url: str) -> list[dict]:
    requete = urllib.request.Request(
        url, headers={"User-Agent": "datapilot (projet etudiant)"}
    )
    with urllib.request.urlopen(requete, timeout=30) as reponse:
        return json.load(reponse)


def telecharger_departements(chemin: Path = CHEMIN_REF_DEPARTEMENTS) -> int:
    """Écrit le CSV de référence à partir de l'API officielle geo.api.gouv.fr."""
    regions = {r["code"]: r["nom"] for r in _lire_json(f"{API_GEO}/regions")}
    lignes = [
        (d["code"], d["nom"], d["codeRegion"], regions[d["codeRegion"]])
        for d in _lire_json(f"{API_GEO}/departements?fields=nom,code,codeRegion")
    ]
    lignes += [(code, nom, "", REGION_COLLECTIVITES) for code, nom in COLLECTIVITES]
    chemin.parent.mkdir(parents=True, exist_ok=True)
    with chemin.open("w", encoding="utf-8", newline="") as f:
        ecrivain = csv.writer(f)
        ecrivain.writerow(COLONNES)
        ecrivain.writerows(sorted(lignes))
    return len(lignes)


def creer_ref_departements(
    con: duckdb.DuckDBPyConnection, chemin: Path = CHEMIN_REF_DEPARTEMENTS
) -> int:
    """Crée (ou remplace) gold.ref_departements, puis vérifie qu'aucun code n'est orphelin."""
    con.execute(
        """CREATE OR REPLACE TABLE gold.ref_departements AS
           SELECT dep, nom_departement, nullif(code_region, '') AS code_region, nom_region
           FROM read_csv(?, header = true, all_varchar = true)""",
        [str(chemin)],
    )
    orphelins = [
        r[0]
        for r in con.execute(
            """SELECT DISTINCT g.dep FROM gold.dim_geographie g
               LEFT JOIN gold.ref_departements r USING (dep)
               WHERE r.dep IS NULL AND g.dep <> '?' ORDER BY 1"""
        ).fetchall()
    ]
    if orphelins:
        raise ValueError(
            f"Codes département sans nom dans le référentiel : {orphelins}"
        )
    return con.execute("SELECT count(*) FROM gold.ref_departements").fetchone()[0]


def exporter_entrepot_agent(
    source: Path = CHEMIN_ENTREPOT_COMPLET, cible: Path = CHEMIN_ENTREPOT
) -> list[str]:
    """Copie le schéma gold, et lui seul, dans l'entrepôt de l'agent."""
    if source.resolve() == cible.resolve():
        raise ValueError(f"L'export écraserait l'entrepôt complet : {source}")
    provisoire = cible.with_suffix(
        ".tmp"
    )  # la cible n'est remplacée qu'en cas de succès
    provisoire.unlink(missing_ok=True)
    chemin_sql = str(source).replace("'", "''")
    with duckdb.connect(str(provisoire)) as con:
        con.execute(f"ATTACH '{chemin_sql}' AS complet (READ_ONLY)")
        con.execute(f"CREATE SCHEMA {SCHEMA_AGENT}")
        tables = [
            t
            for (t,) in con.execute(
                "SELECT table_name FROM duckdb_tables() "
                "WHERE database_name = 'complet' AND schema_name = ? ORDER BY 1",
                [SCHEMA_AGENT],
            ).fetchall()
        ]
        for t in tables:
            nom = f'{SCHEMA_AGENT}."{t}"'
            con.execute(f"CREATE TABLE {nom} AS SELECT * FROM complet.{nom}")
        con.execute("DETACH complet")
    provisoire.replace(cible)
    return tables


def main(argv: list[str] | None = None) -> None:
    parseur = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parseur.add_argument(
        "--telecharger",
        action="store_true",
        help="régénère le CSV depuis geo.api.gouv.fr",
    )
    args = parseur.parse_args(argv)
    if args.telecharger:
        print(
            f"{telecharger_departements()} lignes écrites dans {CHEMIN_REF_DEPARTEMENTS}"
        )
    with duckdb.connect(str(CHEMIN_ENTREPOT_COMPLET)) as con:
        print(f"gold.ref_departements : {creer_ref_departements(con)} lignes")
    print(f"{CHEMIN_ENTREPOT} : {len(exporter_entrepot_agent())} tables")


if __name__ == "__main__":
    main()
