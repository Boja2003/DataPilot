"""Traces Langfuse : une trace par question, une étape par appel de modèle et par outil.

Repris de mini_copilot. Sans clés dans l'environnement, tout est désactivé et l'agent tourne à
l'identique. Le reste du code ne parle qu'à ce module, jamais directement au SDK.
"""

from __future__ import annotations

import os
from contextlib import AbstractContextManager, nullcontext
from functools import cache
from typing import Any

from langfuse import Langfuse


class _Muette:
    """Étape de trace qui ne fait rien, quand le traçage est désactivé."""

    def update(self, **_: Any) -> None:
        pass


def actif() -> bool:
    return bool(os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"))


@cache
def _client() -> Langfuse:
    adresse = os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST") or None
    return Langfuse(base_url=adresse)  # clés lues dans l'environnement


def observer(nom: str, type_: str = "span", **attributs: Any) -> AbstractContextManager:
    """Ouvre une étape de la trace en cours, ou une nouvelle trace à la racine."""
    if not actif():
        return nullcontext(_Muette())
    return _client().start_as_current_observation(name=nom, as_type=type_, **attributs)


def envoyer() -> None:
    """Envoie les étapes en attente ; à appeler avant la fin du programme."""
    if actif():
        _client().flush()
