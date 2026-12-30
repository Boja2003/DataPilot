"""API de l'agent (étape 1.8), en local pour l'instant.

    uv run uvicorn datapilot.api:app

POST /ask            {"question": "..."}   -> réponse, ou demande d'approbation avec un id
POST /approve/{id}   {"approuve": true}    -> reprend la question là où elle s'était arrêtée

Sans clé d'accès ni limite de débit : à ajouter avant toute mise en ligne (étape 1.11).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from threading import Lock

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from datapilot.agent import Execution
from datapilot.entrepot import connexion
from datapilot.graphe import (
    AgentGraphe,
    Attente,
    ConversationInconnue,
    ouvrir_conversations,
)
from datapilot.modeles import ArretEvaluation, PanneModele, creer_modele
from datapilot.outils import Outils


class Question(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500)


class Decision(BaseModel):
    approuve: StrictBool  # « oui » ou 1 ne valent pas accord


def _reponse(sortie: Execution | Attente) -> dict:
    if isinstance(sortie, Attente):
        return {
            "statut": "approbation_requise",
            "id": sortie.id,
            "requetes": sortie.requetes,
        }
    return {
        "statut": "termine" if sortie.reponse else "sans_reponse",
        "reponse": sortie.reponse,
        "interpretation": sortie.interpretation,
        "sql": sortie.sql,
        "erreur": sortie.erreur,
    }


def creer_app(fabrique=None) -> FastAPI:
    @asynccontextmanager
    async def duree_de_vie(app: FastAPI):
        if fabrique:
            app.state.agent = fabrique()
            yield
            return
        conversations = ouvrir_conversations()
        try:
            with connexion() as con:
                app.state.agent = AgentGraphe(
                    creer_modele(),
                    Outils(con),
                    catalogue_complet=True,
                    conversations=conversations,
                )
                yield
        finally:
            conversations.conn.close()

    app = FastAPI(title="DataPilot", lifespan=duree_de_vie)
    # Une question à la fois : le modèle local n'en traite pas deux, et deux approbations
    # simultanées du même identifiant ne doivent pas s'exécuter toutes les deux.
    verrou = Lock()

    def _lancer(action) -> dict:
        try:
            with verrou:
                return _reponse(action())
        except ConversationInconnue as e:
            raise HTTPException(404, "Aucune approbation en attente.") from e
        except (PanneModele, ArretEvaluation) as e:
            raise HTTPException(503, "Le modèle est indisponible.") from e

    @app.post("/ask")
    def ask(corps: Question, requete: Request) -> dict:
        return _lancer(lambda: requete.app.state.agent.demander(corps.question))

    @app.post("/approve/{id_}")
    def approve(id_: str, corps: Decision, requete: Request) -> dict:
        return _lancer(lambda: requete.app.state.agent.reprendre(id_, corps.approuve))

    return app


app = creer_app()
