from collections import Counter

import duckdb
import pytest

from datapilot.catalogue import charger
from datapilot.config import CHEMIN_ENTREPOT, CHEMIN_GOLDEN, CHEMIN_GOLDEN_TEST
from datapilot.golden import executer, lire, valider


@pytest.fixture(scope="module")
def catalogue():
    return charger()


@pytest.fixture(scope="module")
def questions():
    return lire(CHEMIN_GOLDEN) + lire(CHEMIN_GOLDEN_TEST)


def _question(sql, **champs):
    base = {
        "id": "x",
        "niveau": 1,
        "question": "q",
        "sql_reference": sql,
        "ordre_compte": False,
        "tables_attendues": ["fact_accidents"],
    }
    return {**base, **champs}


def test_golden_valide(catalogue, questions):
    assert valider(questions, catalogue) == []


def test_repartition_des_niveaux(questions):
    assert Counter(q["niveau"] for q in questions) == {1: 25, 2: 35, 3: 20, 4: 10}
    assert len(lire(CHEMIN_GOLDEN_TEST)) == 18


def test_refuse_une_question_deja_donnee_en_exemple(catalogue):
    q = _question(catalogue.exemples[0]["sql"])
    assert any("exemple" in e for e in valider([q], catalogue))


def test_refuse_une_colonne_inventee_dans_une_cte(catalogue):
    q = _question("WITH t AS (SELECT departement FROM fact_accidents) SELECT * FROM t")
    assert any("departement" in e for e in valider([q], catalogue))


@pytest.mark.parametrize(
    ("sql", "ordre_compte", "ambigu"),
    [
        ("SELECT nom FROM t ORDER BY n DESC LIMIT 1", False, False),
        ("SELECT nom FROM t ORDER BY n DESC LIMIT 2", False, True),  # b et c à égalité
        ("SELECT nom FROM t ORDER BY n DESC LIMIT 3", False, False),
        ("SELECT nom FROM t ORDER BY n DESC LIMIT 3", True, True),
        (
            "WITH x AS (SELECT nom FROM t ORDER BY n DESC LIMIT 2) SELECT * FROM x",
            False,
            True,
        ),
    ],
)
def test_detecte_les_ex_aequo(sql, ordre_compte, ambigu):
    with duckdb.connect() as con:
        con.execute(
            "CREATE TABLE t AS SELECT * FROM "
            "(VALUES ('a', 9), ('b', 5), ('c', 5), ('d', 1)) v(nom, n)"
        )
        _, erreurs = executer([_question(sql, ordre_compte=ordre_compte)], con, "main")
    assert bool(erreurs) == ambigu


@pytest.mark.skipif(not CHEMIN_ENTREPOT.exists(), reason="entrepôt absent (CI)")
def test_toutes_les_references_s_executent(catalogue, questions):
    with duckdb.connect(str(CHEMIN_ENTREPOT), read_only=True) as con:
        resultats, erreurs = executer(questions, con, catalogue.schema)
    assert erreurs == []
    assert len(resultats) == len(questions)
