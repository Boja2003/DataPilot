"""Le harnais et le rapport, avec un faux modèle : reprise, versions, calcul des métriques."""

import json

import duckdb
import pytest

from datapilot import harnais, rapport
from datapilot.agent import METHODE_CATALOGUE, METHODE_SCHEMA
from datapilot.entrepot import connexion
from datapilot.evaluation import ERREUR_API, JUSTE, RESULTAT_DIFFERENT, SANS_REPONSE
from datapilot.harnais import BRAS, construire, executer, lire_execution
from datapilot.modeles import Appel, ArretEvaluation, PanneModele, Tour
from datapilot.rapport import mcnemar, mesurer, verdicts_majoritaires

SQL = "SELECT count(*) AS n FROM fact_accidents"
REPONSE = {"reponse": "3", "sql": SQL, "interpretation": "Tous les accidents."}
QUESTIONS = [
    {
        "id": f"q{i}",
        "niveau": 1 + i % 2,
        "question": f"Question {i}",
        "sql_reference": "SELECT 3",
        "ordre_compte": False,
        "tables_attendues": ["fact_accidents"],
    }
    for i in range(4)
]
GOLDEN = {q["id"]: q for q in QUESTIONS}


class FauxModele:
    """Exécute SQL puis répond ; tombe en panne sur les questions demandées."""

    nom, contexte = "faux", 16_384

    def __init__(self, pannes=(), reglages=None):
        self.pannes, self.reglages, self.questions = pannes, reglages or {}, []

    def converser(self, messages, outils, relance=0):
        question = messages[1]["content"]
        if question in self.pannes:
            raise PanneModele("coupure")
        if len(messages) == 2:
            self.questions.append(question)
            return Tour(appels=[Appel("run_sql", {"sql": SQL})], tokens_entree=10)
        return Tour(appels=[Appel("repondre", REPONSE)])


@pytest.fixture
def con(tmp_path):
    chemin = tmp_path / "agent.duckdb"
    with duckdb.connect(str(chemin)) as ecriture:
        ecriture.execute("CREATE SCHEMA gold")
        ecriture.execute("CREATE TABLE gold.fact_accidents AS SELECT * FROM range(3)")
    with connexion(chemin) as con:
        yield con


def test_execution_complete(con, tmp_path):
    chemin = executer("C", 1, QUESTIONS, con, tmp_path, FauxModele())
    entete, fiches = lire_execution(chemin)
    assert (entete["bras"], entete["execution"]) == ("C", 1)
    assert [f["id"] for f in fiches] == ["q0", "q1", "q2", "q3"]
    assert {f["verdict"] for f in fiches} == {JUSTE}
    assert [e["outil"] for e in fiches[0]["trace"]["etapes"]] == ["run_sql", "repondre"]


def test_reprise_apres_panne_et_ligne_coupee(con, tmp_path):
    chemin = executer("C", 1, QUESTIONS, con, tmp_path, FauxModele(["Question 2"]))
    assert [f["id"] for f in lire_execution(chemin)[1]] == ["q0", "q1", "q3"]
    # Coupure de courant au milieu d'une écriture : la dernière fiche est perdue.
    texte = chemin.read_text("utf-8")
    chemin.write_text(texte[:-40], encoding="utf-8")

    modele = FauxModele()
    executer("C", 1, QUESTIONS, con, tmp_path, modele)
    assert modele.questions == ["Question 2", "Question 3"]
    assert sorted(f["id"] for f in lire_execution(chemin)[1]) == list(GOLDEN)


def test_arret_apres_trois_pannes(con, tmp_path):
    modele = FauxModele([q["question"] for q in QUESTIONS])
    with pytest.raises(ArretEvaluation, match="3 pannes"):
        executer("C", 1, QUESTIONS, con, tmp_path, modele)


def test_arret_apres_le_temps_imparti_puis_reprise(con, tmp_path):
    with pytest.raises(harnais.PauseCampagne):
        executer("C", 1, QUESTIONS, con, tmp_path, FauxModele(), fin=0.0001)
    assert (
        len(lire_execution(tmp_path / "C_1.jsonl")[1]) == 1
    )  # la question finie est gardée
    executer("C", 1, QUESTIONS, con, tmp_path, FauxModele())
    assert len(lire_execution(tmp_path / "C_1.jsonl")[1]) == len(QUESTIONS)


def test_blocage_de_la_veille_sans_effet_sur_le_reste(capsys):
    with harnais.sans_veille():
        pass
    assert "ATTENTION" not in capsys.readouterr().out


def test_holm():
    assert rapport.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert rapport.holm([0.5, 0.9]) == pytest.approx([1.0, 1.0])


def test_refuse_de_melanger_deux_versions(con, tmp_path):
    executer("C", 1, QUESTIONS[:2], con, tmp_path, FauxModele())
    with pytest.raises(ArretEvaluation, match="autre version.*systeme"):
        executer("C", 1, QUESTIONS, con, tmp_path, FauxModele(reglages={"seed": 1}))


def test_le_bras_b_n_a_que_le_catalogue(con):
    b, empreinte_b = construire(BRAS["B"], con, FauxModele())
    c, empreinte_c = construire(BRAS["C"], con, FauxModele())
    outils_b = {s["function"]["name"] for s in b.schemas}
    outils_c = {s["function"]["name"] for s in c.schemas}
    assert outils_c - outils_b == {"search_schema"}
    assert "search_schema" not in b.consignes.split("CATALOGUE")[0]
    assert METHODE_CATALOGUE in b.consignes
    assert METHODE_SCHEMA in c.consignes
    assert empreinte_b != empreinte_c


# --- métriques


def fiche(id_, verdict, etapes=None, **reste):
    f = {
        "id": id_,
        "niveau": GOLDEN[id_]["niveau"],
        "verdict": verdict,
        "sql": SQL,
        "interpretation": "",
        "latence_s": 10.0,
        "tokens_entree": 100,
        "tokens_sortie": 0,
    }
    if etapes is not None:
        f["trace"] = {
            "etapes": [{"outil": o, "ok": ok, "texte": t} for o, ok, t in etapes]
        }
    return f | reste


def test_mcnemar_ne_regarde_que_les_desaccords():
    a = dict(zip("abcdefgh", [1, 1, 0, 0, 0, 0, 0, 0], strict=True))
    b = dict(zip("abcdefgh", [1, 0, 1, 1, 1, 1, 1, 0], strict=True))
    gagnees, perdues, p = mcnemar(a, b)
    assert (gagnees, perdues) == (5, 1)
    assert p == pytest.approx(2 * (1 + 6) / 2**6)
    assert mcnemar(a, a) == (0, 0, 1.0)


def test_mcnemar_retrouve_la_comparaison_4b_9b():
    """15 gagnées, 9 perdues : p = 0,31, calculé séparément à l'étape 1.3."""
    a = {i: i < 9 for i in range(24)}
    b = {i: i >= 9 for i in range(24)}
    assert mcnemar(a, b)[2] == pytest.approx(0.3075, abs=1e-4)


def test_verdict_majoritaire():
    executions = [
        [fiche("q0", JUSTE), fiche("q1", JUSTE)],
        [fiche("q0", JUSTE), fiche("q1", RESULTAT_DIFFERENT)],
        [fiche("q0", RESULTAT_DIFFERENT), fiche("q1", SANS_REPONSE)],
    ]
    assert verdicts_majoritaires(executions) == {"q0": True, "q1": False}
    assert verdicts_majoritaires(executions[:2])["q1"] is False  # égalité


def test_mesures():
    erreur, bon = ("run_sql", False, "ERREUR"), ("run_sql", True, "")
    repete = ("run_sql", False, "tu as déjà fait exactement cet appel à l'étape 1")
    fin = ("repondre", True, "")
    executions = [
        [
            fiche("q0", JUSTE, [erreur, bon, fin]),
            fiche("q1", RESULTAT_DIFFERENT, [bon, repete, fin], latence_s=50.0),
            fiche("q2", SANS_REPONSE, [erreur], sql=None),
            fiche("q3", JUSTE, [bon, fin], sql="SELECT 1 FROM dim_date"),
        ],
        [
            fiche("q0", JUSTE, [bon, fin]),
            fiche("q1", JUSTE, [bon, fin]),
            fiche("q2", SANS_REPONSE, [erreur], sql=None),
            fiche("q3", JUSTE, [bon, fin]),
        ],
    ]
    m = mesurer(executions, GOLDEN)
    assert m["ex"] == 5 / 8
    assert m["ex_par_execution"] == [0.5, 0.75]
    assert m["niveaux"] == {1: 0.5, 2: 0.75}
    assert m["taux_reponse"] == 6 / 8
    assert m["precision_si_repond"] == 5 / 6
    assert m["rappel_tables"] == 5 / 8
    assert m["avec_erreur_sql"] == 4  # q0, q1 et deux fois q2
    assert m["auto_correction"] == 1 / 4
    assert m["inutiles_moyens"] == 3 / 8  # la répétition et les deux erreurs sans suite
    assert m["stabilite"] == 3 / 4
    assert (m["p50"], m["p95"], m["tokens"]) == (10.0, 50.0, 100)


def test_baseline_sans_trace():
    m = mesurer([[fiche(i, JUSTE) for i in GOLDEN]], GOLDEN)
    assert m["ex"] == 1
    assert m["outils_moyens"] is m["stabilite"] is m["auto_correction"] is None


def _ecrire(dossier, nom, fiches, **entete):
    entete = {"golden": "g", "catalogue": "c", "systeme": nom} | entete
    lignes = [json.dumps(x) for x in (entete, *fiches)]
    (dossier / f"{nom}.jsonl").write_text("\n".join(lignes), encoding="utf-8")


def test_rapport_complet(monkeypatch, tmp_path, capsys):
    details = {"attendu": [[3]], "question": "Combien ?"}
    fiches = [fiche(i, JUSTE, [("run_sql", True, "")], **details) for i in GOLDEN]
    fausses = [fiche(i, RESULTAT_DIFFERENT, **details) for i in GOLDEN]
    _ecrire(tmp_path, "A_1", fausses)
    _ecrire(tmp_path, "B_1", fiches)
    _ecrire(tmp_path, "C_1", fiches)
    _ecrire(tmp_path, "C_2", fiches[:2])  # incomplète
    _ecrire(tmp_path, "D_1", fiches, golden="autre")
    monkeypatch.setattr(rapport, "DOSSIER_CAMPAGNE", tmp_path)
    monkeypatch.setattr(rapport.charger_campagne, "__defaults__", (tmp_path,))
    monkeypatch.setattr(rapport, "lire", lambda _: QUESTIONS)

    assert rapport.main([]) == 0
    sortie = capsys.readouterr().out
    assert "C_2.jsonl incomplet (2/4)" in sortie
    assert "Versions différentes de « golden »" in sortie
    # Prévue : corrigée pour les trois comparaisons du plan. Les autres ne concluent pas.
    assert "| A | B | 4 | 0 | 0,125 | 0,375 | non |" in sortie
    assert "| A | C | 4 | 0 | 0,125 | - | non prévu, à titre indicatif |" in sortie
    assert (tmp_path / "rapport.png").read_bytes().startswith(b"\x89PNG")

    assert rapport.main(["--relecture", "A"]) == 0
    relecture = tmp_path / "relecture_A.md"
    assert relecture.read_text("utf-8").count("Humain : \n") == 4
    relecture.write_text("mes annotations", encoding="utf-8")
    assert rapport.main(["--relecture", "A"]) == 1
    assert relecture.read_text("utf-8") == "mes annotations"


def test_une_panne_n_est_pas_un_echec(con, tmp_path):
    chemin = executer("C", 1, QUESTIONS, con, tmp_path, FauxModele(["Question 0"]))
    assert ERREUR_API not in chemin.read_text("utf-8")


def test_bras_connus():
    assert set(harnais.BRAS) == {"A", "B", "C", "L", "E", "A9", "B9", "D"}
