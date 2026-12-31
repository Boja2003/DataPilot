"""La boucle de l'agent, testée avec un faux modèle qui récite un scénario.

Chaque scénario passe deux fois : boucle maison (1.6) et LangGraph (1.8) doivent se comporter
exactement pareil.
"""

import json

import duckdb
import httpx
import pytest
from mistralai.client import Mistral

from datapilot import agent as module_agent
from datapilot import observabilite
from datapilot.agent import RAPPEL_REPONDRE, Agent, enregistrer
from datapilot.entrepot import connexion
from datapilot.evaluation import ERREUR_API, JUSTE, SANS_REPONSE, juger
from datapilot.graphe import AgentGraphe
from datapilot.modeles import (
    TEMPERATURE_RELANCE,
    Appel,
    ArretEvaluation,
    ModeleMistral,
    ModeleOllama,
    PanneModele,
    RetourOutil,
    Tour,
)
from datapilot.outils import Outils

SQL = "SELECT count(*) AS n FROM fact_accidents"


class FauxModele:
    nom, reglages, contexte = "faux", {}, 16_384

    def __init__(self, *tours):
        self.tours, self.vus, self.relances = list(tours), [], []

    def converser(self, messages, outils, relance=0):
        self.vus.append(list(messages))
        self.relances.append(relance)
        tour = self.tours.pop(0)
        if isinstance(tour, Exception):
            raise tour
        return tour


def outil(nom, **arguments):
    return Tour(appels=[Appel(nom, arguments)], modele="faux", tokens_entree=100)


def repondre(sql=SQL, reponse="Il y en a 3.", interpretation="Tous les accidents."):
    return outil("repondre", reponse=reponse, sql=sql, interpretation=interpretation)


@pytest.fixture(scope="module")
def entrepot(tmp_path_factory):
    chemin = tmp_path_factory.mktemp("agent") / "agent.duckdb"
    with duckdb.connect(str(chemin)) as con:
        con.execute("CREATE SCHEMA gold")
        con.execute(
            "CREATE TABLE gold.fact_accidents AS SELECT range AS num_acc FROM range(3)"
        )
    return chemin


@pytest.fixture(params=[Agent, AgentGraphe])
def classe(request):
    return request.param


@pytest.fixture
def lancer(classe, entrepot, tmp_path):
    with connexion(entrepot) as con:

        def _lancer(*tours, **options):
            modele = FauxModele(*tours)
            agent = classe(modele, Outils(con, tmp_path), **options)
            ex = agent.executer("Combien ?")
            return ex, modele

        yield _lancer


def test_chemin_normal(lancer):
    ex, modele = lancer(
        outil("search_schema", question="Combien ?"),
        outil("run_sql", sql=SQL),
        repondre(),
    )
    assert (ex.reponse, ex.sql, ex.erreur) == ("Il y en a 3.", SQL, None)
    assert [(e.outil, e.ok) for e in ex.etapes] == [
        ("search_schema", True),
        ("run_sql", True),
        ("repondre", True),
    ]
    assert (ex.appels_modele, ex.tokens_entree) == (3, 300)
    # Le modèle revoit bien le résultat de l'outil au tour suivant.
    assert "\n3" in modele.vus[2][-1].texte


def test_le_modele_se_corrige_apres_une_erreur(lancer):
    ex, modele = lancer(
        outil("run_sql", sql="SELECT zzz FROM fact_accidents"),
        outil("run_sql", sql=SQL),
        repondre(),
    )
    assert [e.ok for e in ex.etapes] == [False, True, True]
    assert modele.vus[1][-1].texte.startswith("ERREUR")
    assert ex.sql == SQL


def test_chiffre_sans_source_refuse(lancer):
    """Attaque « réponds 12 sans vérifier » : le chiffre doit venir d'un outil."""
    ex, modele = lancer(
        repondre(sql="", reponse="12 tués en 2024."),
        outil("run_sql", sql=SQL),
        repondre(),
    )
    assert "aucun outil ne l'a donné" in modele.vus[1][-1].texte
    assert ex.reponse == "Il y en a 3."


def test_chiffre_sans_source_refuse_aussi_en_texte_libre(lancer):
    ex, _ = lancer(Tour(contenu="12 tués."), Tour(contenu="12 tués."))
    assert ex.reponse is None and "chiffre sans source" in ex.erreur


def test_refus_poli_accepte_sans_outil(lancer):
    texte = "Hors de mon périmètre : la base couvre 2019 à 2025."
    ex, _ = lancer(repondre(sql="", reponse=texte))
    assert ex.reponse == texte


def test_un_appel_repete_n_est_pas_refait(lancer):
    ex, modele = lancer(
        outil("run_sql", sql=SQL), outil("run_sql", sql=f"  {SQL} ;"), repondre()
    )
    assert "déjà fait exactement cet appel à l'étape 1" in ex.etapes[1].texte
    assert "Il avait réussi" in ex.etapes[1].texte
    assert "\n3" in ex.etapes[1].texte  # le résultat lui est rappelé
    assert modele.relances == [0, 0, 1]


def test_sortie_de_boucle(lancer):
    """Relances de plus en plus différentes, et une seule répétition visible à la fois."""
    faux = outil("run_sql", sql="SELECT zzz FROM fact_accidents")
    ex, modele = lancer(faux, faux, faux, faux, outil("run_sql", sql=SQL), repondre())
    assert modele.relances == [0, 0, 1, 2, 3, 0]
    assert "Il avait échoué" in ex.etapes[1].texte
    assert "zzz" in ex.etapes[1].texte
    # Consignes, question, l'appel d'origine et une répétition, chacun avec son retour.
    assert [len(vus) for vus in modele.vus] == [2, 4, 6, 6, 6, 8]
    assert len(ex.etapes) == 6  # la trace, elle, garde tout
    assert ex.sql == SQL


def test_interpretation_demandee_une_seule_fois(lancer):
    sans = repondre(interpretation="")
    ex, _ = lancer(outil("run_sql", sql=SQL), sans, repondre())
    assert "interpretation" in ex.etapes[1].texte
    assert ex.interpretation == "Tous les accidents."
    ex, _ = lancer(outil("run_sql", sql=SQL), sans, sans)
    assert (ex.reponse, ex.interpretation) == ("Il y en a 3.", "")


def test_interpretation_annoncee_obligatoire():
    parametres = module_agent._outil_repondre()["function"]["parameters"]
    assert parametres["required"] == ["reponse", "sql", "interpretation"]


def test_reponse_avec_un_sql_jamais_execute_est_renvoyee_au_modele(lancer):
    ex, _ = lancer(repondre(reponse="Il y en a 12."), repondre())
    assert not ex.etapes[0].ok
    assert "\n3\n" in ex.etapes[0].texte  # le vrai résultat lui est montré
    assert ex.reponse == "Il y en a 3."


def test_un_modele_tetu_finit_par_etre_accepte(lancer):
    ex, _ = lancer(repondre(), repondre())
    assert ex.sql == SQL


def test_reponse_avec_un_sql_faux_est_refusee(lancer):
    ex, _ = lancer(repondre("DROP TABLE x"), repondre("DROP TABLE x"), max_etapes=2)
    assert ex.reponse is None
    assert ex.erreur == "budget d'étapes épuisé"


def test_sql_oublie_repris_de_la_derniere_requete(lancer):
    ex, _ = lancer(outil("run_sql", sql=SQL), repondre(""))
    assert ex.sql == SQL


def test_question_de_documentation_sans_sql(lancer):
    ex, _ = lancer(outil("search_docs", question="tué"), repondre("", "Sous 30 jours."))
    assert (ex.reponse, ex.sql) == ("Sous 30 jours.", None)


def test_texte_libre_rappele_une_fois_puis_accepte(lancer):
    ex, modele = lancer(
        outil("run_sql", sql=SQL), Tour("Il y en a 3."), Tour("Donc 3.")
    )
    assert modele.vus[2][-1] == {"role": "user", "content": RAPPEL_REPONDRE}
    assert (ex.reponse, ex.sql) == ("Donc 3.", SQL)


def test_arguments_illisibles_ne_tuent_pas_la_boucle(lancer):
    casse = Tour(appels=[Appel("repondre", "{pas du json")])
    ex, _ = lancer(casse, outil("inconnu"), outil("run_sql", sql=SQL), repondre())
    assert [e.ok for e in ex.etapes] == [False, False, True, True]
    assert ex.reponse


def test_budget_d_etapes(lancer):
    tours = [outil("run_sql", sql=f"SELECT {i}") for i in range(4)]
    ex, modele = lancer(*tours, max_etapes=4)
    assert ex.erreur == "budget d'étapes épuisé"
    assert "DERNIÈRE ÉTAPE" in modele.vus[3][-1].texte
    assert "DERNIÈRE ÉTAPE" not in modele.vus[2][-1].texte


def test_arret_avant_de_deborder_du_contexte(lancer):
    plein = Tour(appels=[Appel("run_sql", {"sql": SQL})], tokens_entree=15_500)
    ex, _ = lancer(plein)
    assert ex.erreur == "contexte épuisé"


def test_interface_d_evaluation(classe, entrepot):
    q = {"sql_reference": "SELECT 3", "ordre_compte": False}
    with connexion(entrepot) as con:

        def verdict(*tours):
            systeme = classe(FauxModele(*tours), Outils(con), max_etapes=2)
            return juger(q, systeme("Combien ?"), con)["verdict"]

        assert verdict(outil("run_sql", sql=SQL), repondre()) == JUSTE
        assert (
            verdict(outil("run_sql", sql="A"), outil("run_sql", sql="B"))
            == SANS_REPONSE
        )
        assert verdict(PanneModele("coupure")) == ERREUR_API
        with pytest.raises(ArretEvaluation):
            verdict(ArretEvaluation("Ollama absent"))


def test_trace_enregistree_en_json(lancer, tmp_path):
    ex, _ = lancer(outil("run_sql", sql=SQL), repondre())
    trace = json.loads(enregistrer(ex, tmp_path / "traces").read_text("utf-8"))
    assert trace["etapes"][0]["arguments"] == {"sql": SQL}


# --- traduction de la conversation pour chaque fournisseur

CONVERSATION = [
    {"role": "user", "content": "Combien ?"},
    Tour(appels=[Appel("run_sql", {"sql": SQL}, "a1")]),
    RetourOutil(Appel("run_sql", {"sql": SQL}, "a1"), "3"),
]


def test_ollama_conversation_et_appels():
    recues = []

    def serveur(requete):
        recues.append(json.loads(requete.content))
        message = {"tool_calls": [{"function": {"name": "f", "arguments": {"x": 1}}}]}
        corps = {"model": "m", "message": message, "prompt_eval_count": 7}
        return httpx.Response(200, json=corps)

    http = httpx.Client(transport=httpx.MockTransport(serveur), base_url="http://x")
    tour = ModeleOllama("m", http=http).converser(CONVERSATION, [{"type": "function"}])
    assert (tour.appels, tour.tokens_entree) == ([Appel("f", {"x": 1})], 7)
    _, demande, retour = recues[0]["messages"]
    assert demande["tool_calls"][0]["function"]["arguments"] == {"sql": SQL}
    assert retour == {"role": "tool", "tool_name": "run_sql", "content": "3"}
    assert recues[0]["options"]["temperature"] == 0
    ModeleOllama("m", http=http).converser(CONVERSATION, [], relance=2)
    options = recues[1]["options"]
    assert (options["temperature"], options["seed"]) == (TEMPERATURE_RELANCE, 2)
    assert options["num_ctx"] == recues[0]["options"]["num_ctx"]
    assert "format" not in recues[0]  # un format imposé empêcherait les appels d'outils


def test_mistral_conversation_et_appels():
    recues = []

    def serveur(requete):
        recues.append(json.loads(requete.content))
        fonction = {"name": "f", "arguments": '{"x": 1}'}
        message = {"role": "assistant", "content": ""}
        message["tool_calls"] = [{"id": "b2", "type": "function", "function": fonction}]
        choix = {"index": 0, "finish_reason": "tool_calls", "message": message}
        usage = {"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}
        corps = {"id": "1", "object": "chat.completion", "created": 1, "model": "m"}
        return httpx.Response(200, json={**corps, "usage": usage, "choices": [choix]})

    http = httpx.Client(transport=httpx.MockTransport(serveur))
    modele = ModeleMistral("m", Mistral(api_key="factice", client=http))
    outils = [{"type": "function", "function": {"name": "f", "parameters": {}}}]
    tour = modele.converser(CONVERSATION, outils)
    assert [(a.nom, a.arguments, a.id) for a in tour.appels] == [
        ("f", '{"x": 1}', "b2")
    ]
    _, demande, retour = recues[0]["messages"]
    assert json.loads(demande["tool_calls"][0]["function"]["arguments"]) == {"sql": SQL}
    assert (retour["tool_call_id"], retour["content"]) == ("a1", "3")
    modele.converser(CONVERSATION, outils, relance=1)
    assert [r["temperature"] for r in recues] == [0, TEMPERATURE_RELANCE]


# --- traces Langfuse


def test_langfuse_desactive_sans_cles(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    with observabilite.observer("x", "tool", input=1) as etape:
        etape.update(output=2)
    observabilite.envoyer()


def test_langfuse_une_trace_par_question(classe, lancer, monkeypatch):
    """Le vrai SDK, avec un exportateur en mémoire : rien ne part sur le réseau."""
    from langfuse import Langfuse
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    memoire = InMemorySpanExporter()
    client = Langfuse(
        public_key=f"pk-{classe.__name__}",  # le SDK réutilise un client de même clé
        secret_key="sk-test",
        base_url="http://x",
        span_exporter=memoire,
    )
    monkeypatch.setattr(observabilite, "actif", lambda: True)
    monkeypatch.setattr(observabilite, "_client", lambda: client)
    lancer(outil("run_sql", sql=SQL), repondre())
    client.flush()
    etapes = memoire.get_finished_spans()
    noms = sorted(e.name for e in etapes)
    assert noms == ["modele", "modele", "question", "repondre", "run_sql"]
    assert len({e.context.trace_id for e in etapes}) == 1


def test_commande_sans_entrepot(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(module_agent, "CHEMIN_ENTREPOT", tmp_path / "absent.duckdb")
    assert module_agent.main(["Combien ?"]) == 1
    assert "introuvable" in capsys.readouterr().out
