"""Appel d'un modèle de langue, en local (Ollama) ou en ligne (Mistral).

Les deux fournisseurs ont la même interface, ce qui permet de les comparer à conditions égales :
- __call__(systeme, question) -> Texte : un appel, une réponse (la baseline) ;
- converser(messages, outils) -> Tour : un tour de l'agent, qui peut demander des outils.

L'agent garde la conversation dans un format neutre (Tour, RetourOutil). Chaque fournisseur la
traduit dans le sien : c'est la seule vraie différence entre eux.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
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
MISTRAL_CONTEXTE = 128_000
# À température 0, un modèle qui se répète refait le même choix indéfiniment. Le hasard ne sert
# qu'à sortir de là, et la graine fixe garde l'exécution reproductible.
TEMPERATURE_RELANCE = 0.7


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


@dataclass(frozen=True)
class Appel:
    """Un outil demandé par le modèle. Les arguments restent tels qu'il les a écrits."""

    nom: str
    arguments: str | dict
    id: str = ""  # Mistral relie ainsi chaque résultat à sa demande


@dataclass
class Tour:
    """Ce que le modèle répond : du texte, des appels d'outils, ou les deux."""

    contenu: str = ""
    appels: list[Appel] = field(default_factory=list)
    modele: str = ""
    tokens_entree: int = 0
    tokens_sortie: int = 0


@dataclass(frozen=True)
class RetourOutil:
    appel: Appel
    texte: str


# Conversation : textes de départ {"role", "content"}, puis tours du modèle et retours d'outils.
Messages = list["dict | Tour | RetourOutil"]


class Modele(Protocol):
    nom: str
    reglages: dict
    contexte: int  # tokens que le modèle peut lire et écrire en un appel

    def __call__(self, systeme: str, question: str) -> Texte: ...

    def converser(
        self, messages: Messages, outils: list[dict], relance: int = 0
    ) -> Tour:
        """relance > 0 : le modèle vient de se répéter, on introduit un peu de hasard."""
        ...


def _messages(systeme: str, question: str) -> list[dict]:
    return [
        {"role": "system", "content": systeme},
        {"role": "user", "content": question},
    ]


class ModeleOllama:
    def __init__(self, nom: str, schema: dict | None = None, http=None):
        self.nom, self.schema = nom, schema
        self.contexte = OLLAMA_CONTEXTE
        self.http = http or httpx.Client(base_url=OLLAMA_URL, timeout=900)
        self.reglages = {
            "temperature": 0,
            "seed": 0,
            "num_ctx": OLLAMA_CONTEXTE,
            "num_predict": OLLAMA_MAX_SORTIE,
        }

    def _poster(self, messages: list[dict], **options) -> dict:
        try:
            rep = self.http.post(
                "/api/chat",
                json={
                    "model": self.nom,
                    "messages": messages,
                    "think": False,  # pas de raisonnement préalable : un appel simple
                    "stream": False,
                    "keep_alive": "30m",
                    "options": self.reglages,
                    **options,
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
        return rep.json()

    def __call__(self, systeme: str, question: str) -> Texte:
        corps = self._poster(_messages(systeme, question), format=self.schema or "json")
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

    @staticmethod
    def _traduire(message) -> dict:
        if isinstance(message, Tour):
            appels = [
                {"function": {"name": a.nom, "arguments": a.arguments}}
                for a in message.appels
            ]
            return {
                "role": "assistant",
                "content": message.contenu,
                "tool_calls": appels,
            }
        if isinstance(message, RetourOutil):
            return {
                "role": "tool",
                "tool_name": message.appel.nom,
                "content": message.texte,
            }
        return message

    def converser(
        self, messages: Messages, outils: list[dict], relance: int = 0
    ) -> Tour:
        reglages = self.reglages
        if relance:
            reglages = {**reglages, "temperature": TEMPERATURE_RELANCE, "seed": relance}
        corps = self._poster(
            [self._traduire(m) for m in messages], tools=outils, options=reglages
        )
        message = corps["message"]
        return Tour(
            contenu=(message.get("content") or "").strip(),
            appels=[
                Appel(a["function"]["name"], a["function"].get("arguments") or {})
                for a in message.get("tool_calls") or []
            ],
            modele=corps["model"],
            tokens_entree=corps.get("prompt_eval_count", 0),
            tokens_sortie=corps.get("eval_count", 0),
        )


class ModeleMistral:
    def __init__(self, nom: str, client: Mistral):
        self.nom, self.client = nom, client
        self.contexte = MISTRAL_CONTEXTE
        self.reglages = {"temperature": 0}

    def _completer(self, messages: list[dict], **options):
        try:
            return self.client.chat.complete(
                model=self.nom, messages=messages, **{**self.reglages, **options}
            )
        except (MistralError, NoResponseError, httpx.HTTPError) as e:
            message = f"{type(e).__name__} : {e}"[:500]
            if getattr(e, "status_code", None) in (400, 401, 402, 403, 404):
                raise ArretEvaluation(message) from e
            raise PanneModele(message) from e

    def __call__(self, systeme: str, question: str) -> Texte:
        rep = self._completer(
            _messages(systeme, question), response_format={"type": "json_object"}
        )
        return Texte(
            rep.choices[0].message.content,
            rep.model,
            rep.usage.prompt_tokens or 0,
            rep.usage.completion_tokens or 0,
        )

    @staticmethod
    def _traduire(message) -> dict:
        if isinstance(message, Tour):
            traduit = {"role": "assistant", "content": message.contenu}
            if message.appels:
                traduit["tool_calls"] = [
                    {
                        "id": a.id,
                        "function": {
                            "name": a.nom,
                            "arguments": a.arguments
                            if isinstance(a.arguments, str)
                            else json.dumps(a.arguments, ensure_ascii=False),
                        },
                    }
                    for a in message.appels
                ]
            return traduit
        if isinstance(message, RetourOutil):
            return {
                "role": "tool",
                "name": message.appel.nom,
                "tool_call_id": message.appel.id,
                "content": message.texte,
            }
        return message

    def converser(
        self, messages: Messages, outils: list[dict], relance: int = 0
    ) -> Tour:
        reglages = {"temperature": TEMPERATURE_RELANCE} if relance else {}
        rep = self._completer(
            [self._traduire(m) for m in messages],
            tools=outils,
            tool_choice="auto",
            **reglages,
        )
        message = rep.choices[0].message
        return Tour(
            contenu=(
                message.content if isinstance(message.content, str) else ""
            ).strip(),
            appels=[
                Appel(a.function.name, a.function.arguments, a.id or "")
                for a in message.tool_calls or []
            ],
            modele=rep.model,
            tokens_entree=rep.usage.prompt_tokens or 0,
            tokens_sortie=rep.usage.completion_tokens or 0,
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
