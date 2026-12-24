"""Outil search_docs : passages de la notice officielle (PDF de l'ONISR), avec leur page.

Reprend le découpage et la citation par page de mini_copilot, sans Postgres ni embeddings.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from pypdf import PdfReader

from datapilot.config import DOSSIER_DOCS
from datapilot.recherche import Index

TAILLE_PASSAGE = 900  # caractères
RECOUVREMENT = 3  # lignes répétées quand un texte suivi est coupé
NB_PASSAGES = 3
# Nom de variable : un seul mot sans accent, en minuscules ou avec « _ » (lum, secu1, Num_Acc).
RE_VARIABLE = re.compile(r"^([a-z]+\d?|[A-Za-z]+_[A-Za-z]+|V\d)$")


@dataclass(frozen=True)
class Passage:
    document: str
    page: int
    texte: str


def _nettoyer(texte: str) -> list[str]:
    texte = unicodedata.normalize("NFKC", texte)
    lignes = [re.sub(r"\s+", " ", ligne).strip() for ligne in texte.splitlines()]
    return [ligne for ligne in lignes if ligne and not ligne.isdigit()]


def decouper(pages: list[list[str]]) -> list[tuple[int, str]]:
    """Découpe un document en passages (page, texte).

    La notice est surtout un dictionnaire : un nom de variable seul sur sa ligne (« catv »),
    puis sa description et ses codes. On fait un passage par variable. Une liste coupée par
    un changement de page rappelle son titre, sinon ses codes n'auraient plus de sens.
    """
    passages: list[tuple[int, str]] = []
    titre: list[str] = []  # nom de la variable en cours et sa description
    dictionnaire = False  # vrai après l'introduction, qui est un texte suivi
    for numero, lignes in enumerate(pages, 1):
        courant = [f"{' : '.join(titre)} (suite)"] if titre else []
        debut = len(courant)
        for ligne in lignes:
            rubrique = ligne.startswith("La rubrique ")
            dictionnaire = dictionnaire or rubrique
            variable = dictionnaire and RE_VARIABLE.match(ligne)
            nouvelle = rubrique or variable
            if nouvelle or sum(map(len, courant)) + len(ligne) > TAILLE_PASSAGE:
                if len(courant) > debut:
                    passages.append((numero, "\n".join(courant)))
                if nouvelle:
                    titre, courant = [], []
                else:
                    rappel = [f"{' : '.join(titre)} (suite)"] if titre else []
                    courant = rappel or courant[-RECOUVREMENT:]
                debut = len(courant)
            if RE_VARIABLE.match(ligne):
                titre, debut = (
                    [ligne],
                    1,
                )  # un nom sans description n'est pas un passage
            elif len(titre) == 1:
                titre.append(ligne.rstrip(" :"))
            courant.append(ligne)
        if len(courant) > debut:
            passages.append((numero, "\n".join(courant)))
    return passages


@cache
def _index(dossier: Path) -> tuple[list[Passage], Index]:
    passages = [
        Passage(pdf.name, numero, texte)
        for pdf in sorted(dossier.glob("*.pdf"))
        for numero, texte in decouper(
            [_nettoyer(page.extract_text()) for page in PdfReader(pdf).pages]
        )
    ]
    if not passages:
        raise FileNotFoundError(f"Aucun PDF lisible dans {dossier}")
    # Le titre compte triple : « catv » doit mener à sa définition, pas à un texte qui le cite.
    return passages, Index(
        [f"{p.texte.splitlines()[0]} " * 2 + p.texte for p in passages]
    )


def chercher(question: str, k: int = NB_PASSAGES) -> list[Passage]:
    passages, index = _index(DOSSIER_DOCS)
    return [passages[i] for i in index.chercher(question, k)]


def search_docs(question: str) -> str:
    trouves = chercher(question)
    if not trouves:
        return "Aucun passage de la documentation ne correspond à cette question."
    return "\n\n".join(f"[{p.document}, p. {p.page}]\n{p.texte}" for p in trouves)
