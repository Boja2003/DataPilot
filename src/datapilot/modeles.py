"""Appel d'un modèle de langue, en local (Ollama) ou en ligne (Mistral).

Les deux fournisseurs ont la même interface : __call__(systeme, question) -> Texte. Le reste
du code ne sait pas lequel est utilisé, ce qui permet de les comparer à conditions égales.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Protocol

import httpx
from mistralai.client import Mistral
from mistralai.client.errors import MistralError, NoResponseError
from mistralai.client.utils import BackoffStrategy, RetryConfig

from datapilot.config import (
    FOURNISSEUR,
    MODELES,
    OLLAMA_CONTEXTE,
    OLLAMA_MAX_SORTIE,
    OLLAMA_URL,
)

# Un token fait en moyenne 3 à 4 caractères en français. Moins d'un token pour 6 caractères
# signifie qu'une partie du prompt a été coupée.
CARACTERES_PAR_TOKEN_MAX = 6


class ArretEvaluation(RuntimeError):
    """Problème qui toucherait toutes les questions : inutile de continuer."""


class PanneModele(RuntimeError):
    """Panne passagère sur une question."""


@dataclass
class Texte:
    contenu: str | None
    modele: str
    tokens_entree: int
    tokens_sortie: int


class Modele(Protocol):
    nom: str
    reglages: dict

    def __call__(self, systeme: str, question: str) -> Texte: ...


def _messages(systeme: str, question: str) -> list[dict]:
    return [
        {"role": "system", "content": systeme},
        {"role": "user", "content": question},
    ]


class ModeleOllama:
    def __init__(self, nom: str, schema: dict | None = None, http=None):
        self.nom, self.schema = nom, schema
        self.http = http or httpx.Client(base_url=OLLAMA_URL, timeout=900)
        self.reglages = {
            "temperature": 0,
            "seed": 0,
            "num_ctx": OLLAMA_CONTEXTE,
            "num_predict": OLLAMA_MAX_SORTIE,
        }

    def __call__(self, systeme: str, question: str) -> Texte:
        try:
            rep = self.http.post(
                "/api/chat",
                json={
                    "model": self.nom,
                    "messages": _messages(systeme, question),
                    "format": self.schema or "json",
                    "think": False,  # pas de raisonnement préalable : un appel simple
                    "stream": False,
                    "keep_alive": "30m",
                    "options": self.reglages,
                },
            )
        except httpx.ConnectError as e:
            raise ArretEvaluation(f"Ollama ne répond pas sur {OLLAMA_URL}.") from e
        except httpx.HTTPError as e:
            raise PanneModele(f"{type(e).__name__} : {e}") from e
        if rep.status_code == 404:
            raise ArretEvaluation(f"Modèle absent. Lance : ollama pull {self.nom}")
        if 400 <= rep.status_code < 500:
            raise ArretEvaluation(f"Requête refusée par Ollama : {rep.text[:300]}")
        if rep.status_code >= 500:
            raise PanneModele(f"Ollama {rep.status_code} : {rep.text[:300]}")
        corps = rep.json()
        lus = corps.get("prompt_eval_count", 0)
        # Ollama coupe sans erreur un prompt plus long que num_ctx : on le détecte ici.
        if lus < len(systeme) / CARACTERES_PAR_TOKEN_MAX:
            raise ArretEvaluation(
                f"Prompt tronqué : {lus} tokens lus pour {len(systeme)} caractères. "
                "Augmente DATAPILOT_CONTEXTE."
            )
        return Texte(
            corps["message"]["content"], corps["model"], lus, corps.get("eval_count", 0)
        )


class ModeleMistral:
    def __init__(self, nom: str, client: Mistral):
        self.nom, self.client = nom, client
        self.reglages = {"temperature": 0}

    def __call__(self, systeme: str, question: str) -> Texte:
        try:
            rep = self.client.chat.complete(
                model=self.nom,
                messages=_messages(systeme, question),
                response_format={"type": "json_object"},
                **self.reglages,
            )
        except (MistralError, NoResponseError, httpx.HTTPError) as e:
            message = f"{type(e).__name__} : {e}"[:500]
            if getattr(e, "status_code", None) in (400, 401, 402, 403, 404):
                raise ArretEvaluation(message) from e
            raise PanneModele(message) from e
        return Texte(
            rep.choices[0].message.content,
            rep.model,
            rep.usage.prompt_tokens or 0,
            rep.usage.completion_tokens or 0,
        )


def creer_modele(
    fournisseur: str = FOURNISSEUR, nom: str | None = None, schema: dict | None = None
) -> Modele:
    if fournisseur not in MODELES:
        raise ArretEvaluation(f"Fournisseur inconnu : {fournisseur}")
    nom = nom or MODELES[fournisseur]
    if fournisseur == "ollama":
        return ModeleOllama(nom, schema)
    cle = os.getenv("MISTRAL_API_KEY")
    if not cle:
        raise ArretEvaluation(
            "MISTRAL_API_KEY absente : remplis .env et lance avec --env-file .env"
        )
    # Le SDK réessaie seul sur les limites de débit (429) et les erreurs serveur.
    reprise = RetryConfig("backoff", BackoffStrategy(2000, 30000, 2.0, 120000), True)
    return ModeleMistral(
        nom, Mistral(api_key=cle, timeout_ms=60000, retry_config=reprise)
    )
