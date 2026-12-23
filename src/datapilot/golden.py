"""Chargement et vérification du golden set (eval/golden.yaml et eval/golden_test.yaml).

Un golden set faux fausse toute l'évaluation : on le vérifie donc comme du code.

- valider : sans entrepôt (tourne en CI). Champs, identifiants uniques, SQL qui ne cite que le
  catalogue, aucune question déjà donnée en exemple à l'agent.
- executer : avec l'entrepôt (en local). Chaque SQL s'exécute, renvoie un résultat non vide, et
  ce résultat est déterministe (pas d'ex æquo à la coupure d'un LIMIT).

    uv run python -m datapilot.golden             # vérifie les deux fichiers
    uv run python -m datapilot.golden --afficher  # montre aussi les résultats de golden.yaml
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

import duckdb
import sqlglot
import yaml
from sqlglot import exp

from datapilot.catalogue import Catalogue, charger, tables_citees, verifier_sql
from datapilot.config import CHEMIN_ENTREPOT, CHEMIN_GOLDEN, CHEMIN_GOLDEN_TEST

NIVEAUX = {1, 2, 3, 4}
CHAMPS = ("id", "niveau", "question", "sql_reference", "tables_attendues")


def lire(chemin: Path) -> list[dict]:
    with chemin.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or []


def _requetes(q: dict) -> list[str]:
    return [q["sql_reference"], *q.get("sql_alternatives", [])]


def _empreinte(sql: str) -> str:
    return sqlglot.parse_one(sql, read="duckdb").sql(dialect="duckdb", normalize=True)


def valider(questions: list[dict], cat: Catalogue) -> list[str]:
    """Contrôles sans entrepôt. Renvoie la liste des problèmes."""
    erreurs: list[str] = []
    exemples = {_empreinte(e["sql"]) for e in cat.exemples}
    for champ in ("id", "question"):
        for valeur, n in Counter(q.get(champ) for q in questions).items():
            if n > 1:
                erreurs.append(f"{champ} en double : {valeur}")
    for q in questions:
        qid = q.get("id", "?")
        manquants = [c for c in CHAMPS if not q.get(c)]
        if manquants or not isinstance(q.get("ordre_compte"), bool):
            erreurs.append(f"{qid} : champs manquants {manquants or ['ordre_compte']}")
            continue
        if q["niveau"] not in NIVEAUX:
            erreurs.append(f"{qid} : niveau {q['niveau']} inconnu")
        if q["niveau"] == 4 and not (q.get("ambiguite") and q.get("interpretation")):
            erreurs.append(f"{qid} : niveau 4 sans ambiguite ou interpretation")
        for sql in _requetes(q):
            problemes = verifier_sql(cat, sql)
            erreurs += [f"{qid} : {e}" for e in problemes]
            if not problemes and _empreinte(sql) in exemples:
                erreurs.append(f"{qid} : requête déjà donnée en exemple à l'agent")
        if not verifier_sql(cat, q["sql_reference"]):
            citees = tables_citees(q["sql_reference"])
            if citees != set(q["tables_attendues"]):
                erreurs.append(
                    f"{qid} : tables_attendues devrait être {sorted(citees)}"
                )
    return erreurs


def _ex_aequo(
    con: duckdb.DuckDBPyConnection, sql: str, ordre_compte: bool
) -> list[str]:
    """Repère les tris ambigus : deux lignes à égalité que rien ne départage.

    Pour chaque SELECT avec LIMIT, y compris dans une CTE ou une sous-requête, on compare les
    clés de tri de la dernière ligne gardée et de la première écartée. Si l'ordre fait partie
    de la réponse, on compare en plus toutes les lignes gardées.
    """
    racine = sqlglot.parse_one(sql, read="duckdb")
    ctes = [c.sql(dialect="duckdb") for c in racine.find_all(exp.CTE)]
    erreurs = []
    for select in racine.find_all(exp.Select):
        limite, ordre = select.args.get("limit"), select.args.get("order")
        est_racine = select is racine
        if not limite and not (est_racine and ordre_compte):
            continue
        if not ordre:
            erreurs.append("LIMIT ou ordre_compte sans ORDER BY")
            continue
        copie = select.copy()
        for cle in ("limit", "with", "with_"):
            copie.set(cle, None)
        n_sorties = len(copie.expressions)
        for i, terme in enumerate(ordre.expressions):
            expression = terme.this.copy()
            copie = copie.select(exp.alias_(expression, f"_cle_{i}"))
        prefixe = f"WITH {', '.join(ctes)} " if ctes else ""
        lignes = con.execute(prefixe + copie.sql(dialect="duckdb")).fetchall()
        cles = [ligne[n_sorties:] for ligne in lignes]
        n = int(limite.expression.name) if limite else len(cles)
        if limite and len(cles) > n and cles[n - 1] == cles[n]:
            erreurs.append(f"ex æquo à la coupure du LIMIT {n} : {cles[n]}")
        if est_racine and ordre_compte and len(set(cles[:n])) < len(cles[:n]):
            erreurs.append("ex æquo dans un résultat dont l'ordre compte")
    return erreurs


def executer(
    questions: list[dict], con: duckdb.DuckDBPyConnection, schema: str
) -> tuple[dict[str, list[tuple]], list[str]]:
    """Exécute toutes les requêtes. Renvoie (résultats de référence par id, problèmes)."""
    con.execute(f"SET search_path = '{schema}'")
    resultats, erreurs = {}, []
    for q in questions:
        for i, sql in enumerate(_requetes(q)):
            try:
                lignes = con.execute(sql).fetchall()
                problemes = _ex_aequo(con, sql, q["ordre_compte"])
            except duckdb.Error as e:
                erreurs.append(f"{q['id']} : ne s'exécute pas : {e}")
                continue
            if not lignes or all(v is None for ligne in lignes for v in ligne):
                problemes.append("résultat vide")
            erreurs += [f"{q['id']} : {p}" for p in problemes]
            if i == 0:
                resultats[q["id"]] = lignes
    return resultats, erreurs


def main(argv: list[str] | None = None) -> int:
    parseur = argparse.ArgumentParser(description="Vérifie le golden set.")
    parseur.add_argument("--afficher", action="store_true")
    args = parseur.parse_args(argv)
    cat = charger()
    dev, test = lire(CHEMIN_GOLDEN), lire(CHEMIN_GOLDEN_TEST)
    erreurs = valider(dev + test, cat)
    if erreurs:
        print("\n".join(erreurs))
        return 1
    if CHEMIN_ENTREPOT.exists():
        with duckdb.connect(str(CHEMIN_ENTREPOT), read_only=True) as con:
            resultats, erreurs = executer(dev + test, con, cat.schema)
        if (
            args.afficher
        ):  # jamais les questions de test : elles doivent rester inconnues
            for q in dev:
                print(f"\n{q['id']} (niveau {q['niveau']}) {q['question']}")
                for ligne in resultats.get(q["id"], [])[:15]:
                    print("   ", ligne)
    else:
        print("Entrepôt absent : requêtes non exécutées.")
    print("\n".join(erreurs))
    for nom, lot in (("golden", dev), ("golden_test", test)):
        niveaux = sorted(Counter(q["niveau"] for q in lot).items())
        print(f"{nom} : {len(lot)} questions, par niveau {dict(niveaux)}")
    print("ÉCHEC" if erreurs else "OK")
    return 1 if erreurs else 0


if __name__ == "__main__":
    sys.exit(main())
