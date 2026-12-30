"""Ce que LangGraph ajoute : pause pour approbation, reprise après redémarrage, relecture."""

from dataclasses import asdict

import duckdb
import pytest
from fastapi.testclient import TestClient

from datapilot.agent import Agent
from datapilot.api import creer_app
from datapilot.cout import SEUIL_APPROBATION, lignes_estimees
from datapilot.entrepot import connexion
from datapilot.graphe import (
    AgentGraphe,
    Attente,
    ConversationInconnue,
    ouvrir_conversations,
)
from datapilot.modeles import Appel, PanneModele, RetourOutil, Tour
from datapilot.outils import Outils
from datapilot.relecture import relire

SQL = "SELECT count(*) AS n FROM fact_accidents"
COUTEUX = (
    "SELECT count(*) AS n FROM fact_accidents a, fact_accidents b, fact_accidents c"
)
SEUIL = 1_000


class FauxModele:
    nom, reglages, contexte = "faux", {}, 16_384

    def __init__(self, *tours):
        self.tours, self.vus = list(tours), []

    def converser(self, messages, outils, relance=0):
        self.vus.append(list(messages))
        tour = self.tours.pop(0)
        if isinstance(tour, Exception):
            raise tour
        return tour


def outil(nom, **arguments):
    return Tour(appels=[Appel(nom, arguments)], modele="faux", tokens_entree=100)


def repondre(sql=SQL, reponse="Il y en a 20."):
    return outil("repondre", reponse=reponse, sql=sql, interpretation="Tous.")


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    chemin = tmp_path_factory.mktemp("graphe") / "agent.duckdb"
    with duckdb.connect(str(chemin)) as ecriture:
        ecriture.execute("CREATE SCHEMA gold")
        ecriture.execute(
            "CREATE TABLE gold.fact_accidents AS SELECT range AS num_acc FROM range(20)"
        )
    with connexion(chemin) as con:
        yield con


def creer(con, *tours, **options):
    modele = FauxModele(*tours)
    return AgentGraphe(modele, Outils(con), seuil=SEUIL, **options), modele


# --- coût


def test_cout_estime(con):
    assert lignes_estimees(con, "SELECT * FROM fact_accidents") == 20
    assert lignes_estimees(con, COUTEUX) == 20**3  # DuckDB ne l'affiche pas lui-même
    assert lignes_estimees(con, "SELECT zzz FROM fact_accidents") == 0
    assert lignes_estimees(con, "DROP TABLE fact_accidents") == 0


# --- approbation


def test_requete_normale_sans_approbation(con):
    agent, _ = creer(con, outil("run_sql", sql=SQL), repondre())
    assert agent.demander("Combien ?").sql == SQL


def test_accord(con):
    agent, modele = creer(con, outil("run_sql", sql=COUTEUX), repondre(COUTEUX))
    attente = agent.demander("Combien ?")
    assert attente.requetes == [{"sql": COUTEUX, "lignes_estimees": 8000}]
    assert len(modele.vus) == 1  # rien n'avance pendant l'attente
    ex = agent.reprendre(attente.id, True)
    assert (ex.sql, ex.sql_executes) == (COUTEUX, [COUTEUX])
    assert "\n8000" in modele.vus[1][-1].texte


def test_refus_la_requete_n_est_jamais_executee(con):
    agent, modele = creer(
        con,
        outil("run_sql", sql=COUTEUX),
        repondre(f"{COUTEUX} ;"),  # contournement : la glisser dans la réponse
        outil("run_sql", sql=SQL),
        repondre(),
    )
    attente = agent.demander("Combien ?")
    ex = agent.reprendre(attente.id, False)
    assert ex.sql_executes == [SQL]
    assert [e.ok for e in ex.etapes] == [False, False, True, True]
    assert "a refusé cette requête" in modele.vus[1][-1].texte


@pytest.mark.parametrize("nom", ["repondre", "make_chart"])
def test_les_autres_outils_sql_sont_aussi_controles(con, nom):
    agent, _ = creer(con, outil(nom, sql=COUTEUX))
    assert isinstance(agent.demander("Combien ?"), Attente)


def test_reprise_apres_redemarrage(con, tmp_path):
    chemin = tmp_path / "conversations.sqlite"
    avant = ouvrir_conversations(chemin)
    agent, _ = creer(con, outil("run_sql", sql=COUTEUX), conversations=avant)
    attente = agent.demander("Combien ?")
    avant.conn.close()

    apres = ouvrir_conversations(chemin)
    agent, _ = creer(con, repondre(COUTEUX), conversations=apres)
    ex = agent.reprendre(attente.id, True)
    assert (ex.question, ex.reponse) == ("Combien ?", "Il y en a 20.")
    assert [e.outil for e in ex.etapes] == ["run_sql", "repondre"]
    with pytest.raises(ConversationInconnue):  # une approbation ne sert qu'une fois
        agent.reprendre(attente.id, True)
    apres.conn.close()


def test_panne_apres_accord_puis_nouvel_essai(con):
    agent, _ = creer(
        con, outil("run_sql", sql=COUTEUX), PanneModele("x"), repondre(COUTEUX)
    )
    attente = agent.demander("Combien ?")
    with pytest.raises(PanneModele):
        agent.reprendre(attente.id, True)
    ex = agent.reprendre(attente.id, True)  # reprend après la requête déjà exécutée
    assert ex.sql_executes == [COUTEUX]
    assert [e.outil for e in ex.etapes] == ["run_sql", "repondre"]


def test_l_evaluation_approuve_seule(con):
    agent, _ = creer(con, outil("run_sql", sql=COUTEUX), repondre(COUTEUX))
    assert agent.executer("Combien ?").sql == COUTEUX


# --- relecture


def relu(texte):
    return Tour(texte, modele="faux", tokens_entree=50)


def test_relecture_conforme(con):
    agent, modele = creer(
        con,
        outil("run_sql", sql=SQL),
        repondre(),
        relu("accidents : count(*)\nCONFORME"),
        relecteur=True,
    )
    ex = agent.executer("Combien ?")
    assert (ex.sql, ex.appels_modele, ex.tokens_entree) == (SQL, 3, 250)
    # Le relecteur a les consignes, la question et le SQL, mais pas la conversation.
    systeme, demande = modele.vus[2]
    assert systeme == modele.vus[0][0]
    assert "Combien ?" in demande["content"]
    assert SQL in demande["content"]


def test_relecture_qui_fait_corriger(con):
    corrige = f"{SQL} WHERE num_acc > 5"
    agent, modele = creer(
        con,
        outil("run_sql", sql=SQL),
        repondre(),
        relu("**MANQUE** : le filtre num_acc > 5"),
        outil("run_sql", sql=corrige),
        repondre(corrige, "Il y en a 14."),
        relecteur=True,
    )
    ex = agent.executer("Combien au-delà de 5 ?")
    assert (ex.reponse, ex.sql) == ("Il y en a 14.", corrige)
    remarque = modele.vus[3][-1]
    assert isinstance(remarque, RetourOutil)
    assert "le filtre num_acc > 5" in remarque.texte
    assert not modele.tours  # une seule relecture par question


def test_une_correction_ratee_garde_la_premiere_reponse(con):
    agent, _ = creer(
        con,
        outil("run_sql", sql=SQL),
        repondre(),
        relu("MANQUE : quelque chose"),
        outil("run_sql", sql="SELECT zzz FROM fact_accidents"),
        relecteur=True,
        max_etapes=3,
    )
    ex = agent.executer("Combien ?")
    assert (ex.reponse, ex.sql) == ("Il y en a 20.", SQL)


@pytest.mark.parametrize(
    ("texte", "conforme", "extrait"),
    [
        ("période : annee = 2025\nCONFORME", True, ""),
        ("La requête est **CONFORME**.\n- Lieu : ABSENTE, non demandé.", True, ""),
        ("MANQUE : le filtre sur le samedi, week-end entier.", False, "le samedi"),
        ("La requête est **MANQUE** : elle garde le dimanche.", False, "le dimanche"),
        ("Il manque le samedi, elle est NON CONFORME", False, "le samedi"),
        ("MANQUE ? Non, tout y est. CONFORME", True, ""),
        ("Aucun avis.", True, ""),
    ],
)
def test_lecture_du_verdict(texte, conforme, extrait):
    avis = relire(FauxModele(Tour(texte)), "", [], "Combien ?", SQL)
    assert avis.conforme is conforme
    assert extrait in avis.probleme


def test_avis_illisible_ne_bloque_rien(con):
    agent, _ = creer(
        con, outil("run_sql", sql=SQL), repondre(), relu("Hum."), relecteur=True
    )
    assert agent.executer("Combien ?").sql == SQL


def test_meme_trace_que_la_boucle_maison(con):
    """Au-delà du résultat : mêmes messages lus par le modèle, même trace."""
    tours = [
        outil("run_sql", sql="SELECT zzz FROM fact_accidents"),
        outil("run_sql", sql="SELECT zzz FROM fact_accidents"),
        Tour("Je réfléchis."),
        Tour(
            appels=[Appel("search_docs", {"question": "tué"}), *repondre("").appels],
            modele="faux",
        ),
        outil("run_sql", sql=SQL),
        repondre(),
    ]
    maison, graphe = FauxModele(*tours), FauxModele(*tours)
    a = asdict(Agent(maison, Outils(con)).executer("Combien ?"))
    b = asdict(AgentGraphe(graphe, Outils(con)).executer("Combien ?"))
    # Les textes contiennent la durée des requêtes, qui varie d'une exécution à l'autre.
    chemins = [
        [(e["numero"], e["outil"], e["arguments"], e["ok"]) for e in trace["etapes"]]
        for trace in (a, b)
    ]
    assert chemins[0] == chemins[1]
    assert [len(v) for v in maison.vus] == [len(v) for v in graphe.vus]
    assert (a["reponse"], a["sql"], a["erreur"]) == (
        b["reponse"],
        b["sql"],
        b["erreur"],
    )


# --- API


def test_api_demande_puis_accord(con):
    tours = [outil("run_sql", sql=COUTEUX), repondre(COUTEUX)]
    with TestClient(creer_app(lambda: creer(con, *tours)[0])) as client:
        r = client.post("/ask", json={"question": "Combien ?"}).json()
        assert r["statut"] == "approbation_requise"
        assert r["requetes"][0]["sql"] == COUTEUX
        url = f"/approve/{r['id']}"
        assert client.post(url, json={"approuve": "oui"}).status_code == 422
        fin = client.post(url, json={"approuve": True}).json()
        assert (fin["statut"], fin["reponse"]) == ("termine", "Il y en a 20.")
        assert client.post(url, json={"approuve": True}).status_code == 404


def test_api_erreurs(con):
    with TestClient(creer_app(lambda: creer(con, PanneModele("secret"))[0])) as client:
        assert client.post("/ask", json={"question": "  "}).status_code == 422
        r = client.post("/ask", json={"question": "Combien ?"})
        assert r.status_code == 503
        assert "secret" not in r.text


def test_le_seuil_laisse_passer_les_lectures_completes():
    assert SEUIL_APPROBATION > 871_534  # la plus grande table
