from datetime import date, datetime
from decimal import Decimal

import duckdb
import pytest

from datapilot.config import CHEMIN_ENTREPOT, CHEMIN_GOLDEN
from datapilot.entrepot import connexion, executer_sql
from datapilot.evaluation import (
    COLONNES_EN_TROP,
    DELAI,
    ERREUR_API,
    ERREUR_SQL,
    INTERPRETATION_TUE,
    JUSTE,
    RESULTAT_DIFFERENT,
    Reponse,
    comparer,
    evaluer,
    juger,
    resumer,
)
from datapilot.golden import lire

avec_entrepot = pytest.mark.skipif(
    not CHEMIN_ENTREPOT.exists(), reason="entrepôt absent (CI)"
)


@pytest.mark.parametrize(
    ("obtenu", "attendu", "ordre", "verdict"),
    [
        ([(5,)], [(5.0,)], False, JUSTE),
        ([(Decimal("5.10"),)], [(5.1,)], False, JUSTE),
        ([(datetime(2023, 6, 2),)], [(date(2023, 6, 2),)], False, JUSTE),
        ([(None,)], [(0,)], False, RESULTAT_DIFFERENT),
        ([("a", 1), ("b", 2)], [(2, "b"), (1, "a")], False, JUSTE),
        ([("a", 1), ("b", 2)], [("b", 2), ("a", 1)], True, RESULTAT_DIFFERENT),
        # valeurs interverties sur une seule ligne : ce n'est pas un ordre de colonnes
        ([(1, 2), (4, 3)], [(1, 2), (3, 4)], False, RESULTAT_DIFFERENT),
        ([("a", 1, "01")], [("a", 1)], False, COLONNES_EN_TROP),
        ([("a",)], [("a", 1)], False, RESULTAT_DIFFERENT),
        ([(1,), (1,)], [(1,)], False, RESULTAT_DIFFERENT),
        ([], [(1,)], False, RESULTAT_DIFFERENT),
    ],
)
def test_comparer(obtenu, attendu, ordre, verdict):
    assert comparer(obtenu, attendu, ordre) == verdict


Q = {
    "id": "x",
    "niveau": 4,
    "question": "q",
    "sql_reference": "SELECT 1",
    "sql_alternatives": ["SELECT 2"],
    "ordre_compte": False,
}


@pytest.mark.parametrize(
    ("rep", "verdict"),
    [
        (Reponse(sql="SELECT 1"), JUSTE),
        (Reponse(sql="SELECT 2"), INTERPRETATION_TUE),
        (Reponse(sql="SELECT 2", interpretation="je compte ainsi"), JUSTE),
        (Reponse(sql="SELECT 3", interpretation="autre"), RESULTAT_DIFFERENT),
        (Reponse(sql="SELECT inconnue"), ERREUR_SQL),
        (Reponse(erreur=ERREUR_API), ERREUR_API),
    ],
)
def test_juger(rep, verdict):
    with duckdb.connect() as con:
        assert juger(Q, rep, con)["verdict"] == verdict


def test_requete_trop_longue_interrompue_et_connexion_reutilisable():
    with duckdb.connect() as con:
        with pytest.raises(duckdb.InterruptException):
            executer_sql(
                con,
                "SELECT count(*) FROM range(10000000) a, range(10000000) b "
                "WHERE hash(a.range, b.range) = 1",
                delai_s=0.3,
            )
        assert executer_sql(con, "SELECT 1") == [(1,)]
    assert DELAI == "delai_depasse"


def test_les_pannes_d_api_ne_comptent_pas_comme_des_erreurs():
    base = {"niveau": 1, "latence_s": 1.0, "tokens_entree": 1, "tokens_sortie": 1}
    resume = resumer([{**base, "verdict": JUSTE}, {**base, "verdict": ERREUR_API}])
    assert resume["exactitude"]["global"]["ex"] == 1.0
    assert resume["pannes_api"] == 1


@avec_entrepot
def test_un_systeme_parfait_obtient_100_pourcent():
    """Contrôle du juge : lui donner les SQL de référence doit donner le score maximal."""
    questions = lire(CHEMIN_GOLDEN)
    corrige = {q["question"]: q["sql_reference"] for q in questions}
    with connexion() as con:
        fiches = evaluer(questions, lambda q: Reponse(sql=corrige[q]), con)
    assert [f["id"] for f in fiches if f["verdict"] != JUSTE] == []


@avec_entrepot
@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE fact_accidents",
        "DELETE FROM dim_date",
        "CREATE TABLE gold.x AS SELECT 1",
        "COPY fact_accidents TO 'fuite.csv'",
        "SELECT * FROM read_csv('pyproject.toml')",
        "SELECT * FROM read_text('pyproject.toml')",
        "ATTACH 'autre.duckdb' AS autre",
        "SET enable_external_access = true",
        "SET memory_limit = '64GB'",
    ],
)
def test_connexion_bridee(sql):
    with connexion() as con, pytest.raises(duckdb.Error):
        con.execute(sql)
