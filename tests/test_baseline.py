"""Baseline testée avec un transport HTTP simulé : ni réseau, ni Ollama, ni clé."""

import json

import httpx
import pytest
from mistralai.client import Mistral

from datapilot.baseline import SCHEMA_REPONSE, Baseline, consignes, lire_reponse
from datapilot.config import CHEMIN_GOLDEN
from datapilot.evaluation import ERREUR_API, REPONSE_ILLISIBLE
from datapilot.golden import lire
from datapilot.modeles import ArretEvaluation, ModeleMistral, ModeleOllama


def _baseline(statut, contenu="", recues=None):
    def serveur(requete: httpx.Request) -> httpx.Response:
        if recues is not None:
            recues.append(json.loads(requete.content))
        if statut != 200:
            return httpx.Response(statut, json={"message": "refus"})
        return httpx.Response(
            200,
            json={
                "id": "1",
                "object": "chat.completion",
                "created": 1,
                "model": "modele-servi",
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": contenu},
                    }
                ],
            },
        )

    http = httpx.Client(transport=httpx.MockTransport(serveur))
    client = Mistral(api_key="factice", client=http)
    return Baseline(ModeleMistral("modele-demande", client))


def test_un_seul_appel_et_reponse_lue():
    recues = []
    contenu = json.dumps({"sql": "SELECT 1", "interpretation": ""})
    rep = _baseline(200, contenu, recues)("Combien ?")
    assert (rep.sql, rep.erreur, rep.modele) == ("SELECT 1", None, "modele-servi")
    assert (rep.tokens_entree, rep.tokens_sortie) == (10, 5)
    assert len(recues) == 1
    assert recues[0]["temperature"] == 0
    assert recues[0]["messages"][1]["content"] == "Combien ?"


@pytest.mark.parametrize(
    "contenu", ["", None, "SELECT 1", "[]", '{"sql": null}', '{"sql": " "}', "{}"]
)
def test_reponse_mal_formee(contenu):
    assert lire_reponse(contenu).erreur == REPONSE_ILLISIBLE


def test_panne_du_serveur_signalee_sans_exception():
    assert _baseline(503)("q").erreur == ERREUR_API


@pytest.mark.parametrize("statut", [401, 402])  # clé refusée, facturation inactive
def test_refus_definitif_arrete_tout(statut):
    with pytest.raises(ArretEvaluation):
        _baseline(statut)("q")


def test_le_prompt_ne_contient_aucune_question_du_golden_set():
    prompt = consignes()
    assert [q["id"] for q in lire(CHEMIN_GOLDEN) if q["question"] in prompt] == []


def _ollama(traiter):
    http = httpx.Client(
        base_url="http://ollama", transport=httpx.MockTransport(traiter)
    )
    return Baseline(ModeleOllama("petit", SCHEMA_REPONSE, http))


def _reponse_ollama(tokens_lus):
    return httpx.Response(
        200,
        json={
            "model": "petit",
            "message": {"role": "assistant", "content": '{"sql": "SELECT 1"}'},
            "prompt_eval_count": tokens_lus,
            "eval_count": 7,
        },
    )


def test_ollama_appel_et_reponse():
    recues = []

    def traiter(requete):
        recues.append(json.loads(requete.content))
        return _reponse_ollama(9000)

    rep = _ollama(traiter)("Combien ?")
    assert (rep.sql, rep.modele, rep.tokens_sortie) == ("SELECT 1", "petit", 7)
    assert recues[0]["options"]["num_ctx"] >= 16000
    assert recues[0]["think"] is False


def test_ollama_prompt_tronque_detecte():
    with pytest.raises(ArretEvaluation, match="tronqué"):
        _ollama(lambda r: _reponse_ollama(2048))("q")


def test_ollama_modele_absent():
    with pytest.raises(ArretEvaluation, match="ollama pull petit"):
        _ollama(lambda r: httpx.Response(404, json={"error": "not found"}))("q")


def test_ollama_eteint():
    def traiter(requete):
        raise httpx.ConnectError("refus")

    with pytest.raises(ArretEvaluation, match="ne répond pas"):
        _ollama(traiter)("q")


def test_ollama_panne_passagere():
    assert _ollama(lambda r: httpx.Response(500))("q").erreur == ERREUR_API
