"""Recherche par mots-clés (BM25), commune à search_schema et search_docs.

BM25 donne du poids aux mots rares (« verglacée ») et peu aux mots présents partout
(« accident »). Pas d'embeddings : sur neuf tables et une notice de 13 pages, les mots-clés
suffisent (mesuré par les tests), sans second modèle à charger à côté de celui de l'agent.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter

K1, B = 1.2, 0.5  # saturation des répétitions, correction de la longueur

_VIDES = (
    "a au aux avec c ce ces cet cette combien comment d dans de des du elle en entre est et "
    "etre eu il ils j je l la le les leur m mais meme n ne nombre on ont ou par pas plus "
    "moins pour qu quand que quel quelle quelles quels qui s sa se ses si son sont sur t "
    "tu un une y chaque null"
)
MOTS_VIDES = frozenset(_VIDES.split())
SUFFIXES = (
    *("ements", "ement", "ations", "ation", "euses", "euse", "eurs", "eur"),
    *("ees", "ee", "es", "e", "s", "x"),
)


def _racine(mot: str) -> str:
    """Rapproche les formes d'un mot : tué, tués, tuées. Volontairement grossier."""
    for suffixe in SUFFIXES:
        if mot.endswith(suffixe) and len(mot) - len(suffixe) >= 3:
            return mot[: -len(suffixe)]
    return mot


def mots(texte: str) -> list[str]:
    texte = unicodedata.normalize("NFKD", texte.lower())
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    return [_racine(m) for m in re.findall(r"[a-z0-9]+", texte) if m not in MOTS_VIDES]


class Index:
    def __init__(self, textes: list[str]):
        self.sacs = [Counter(mots(t)) for t in textes]
        self.longueur_moyenne = sum(s.total() for s in self.sacs) / len(self.sacs)
        self.presence = Counter(m for sac in self.sacs for m in sac)

    def _score(self, requete: set[str], sac: Counter) -> float:
        norme = K1 * (1 - B + B * sac.total() / self.longueur_moyenne)
        score = 0.0
        for mot in requete & sac.keys():
            n = self.presence[mot]
            rarete = math.log(1 + (len(self.sacs) - n + 0.5) / (n + 0.5))
            score += rarete * sac[mot] * (K1 + 1) / (sac[mot] + norme)
        return score

    def chercher(self, requete: str, k: int) -> list[int]:
        """Positions des k meilleurs textes ; ceux sans aucun mot commun sont exclus."""
        cherches = set(mots(requete))
        scores = [(self._score(cherches, sac), -i) for i, sac in enumerate(self.sacs)]
        return [-i for score, i in sorted(scores, reverse=True)[:k] if score > 0]
