"""Relecture du SQL final par le modèle : chaque condition de la question y est-elle ?

La campagne de l'étape 1.7 a montré l'erreur la plus fréquente : la réponse annonce une condition
(« un samedi », « les conducteurs ») que la requête n'applique pas. Rien n'échoue, donc rien
n'alerte l'agent.

Le relecteur ne voit ni la conversation ni la réponse : seulement la question et la requête, pour
ne pas être influencé. Il reçoit les mêmes consignes système que l'agent, catalogue compris : il
connaît ainsi le sens des codes, et Ollama réutilise un prompt déjà lu.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from datapilot.modeles import Modele, Tour

DEMANDE = """RELECTURE. N'appelle aucun outil et ne réponds pas à la question : vérifie seulement la requête.

Question : {question}

Requête :
{sql}

Pour chaque condition de la question (période, lieu, catégorie de personnes, de véhicule ou de
route, chose comptée), écris une ligne : la condition, puis la partie de la requête qui
l'applique, ou ABSENTE.
Termine par une seule ligne :
CONFORME
ou
MANQUE : ce qu'il faut corriger dans la requête"""

# Le petit modèle glisse souvent son verdict dans une phrase au lieu de l'isoler sur la dernière
# ligne (50 fois sur 71 à l'essai). On retient donc le dernier mot-clé en majuscules.
_VERDICT = re.compile(r"\b(CONFORME|NON CONFORME|MANQUE|MANQUANTE?)\b")
MAX_REMARQUE = 600


@dataclass(frozen=True)
class Avis:
    conforme: bool
    probleme: str
    tour: Tour


def relire(
    modele: Modele, consignes: str, schemas: list[dict], question: str, sql: str
) -> Avis:
    """Sans verdict lisible, la requête est acceptée : le relecteur ne doit rien bloquer seul."""
    tour = modele.converser(
        [
            {"role": "system", "content": consignes},
            {"role": "user", "content": DEMANDE.format(question=question, sql=sql)},
        ],
        schemas,
    )
    verdicts = list(_VERDICT.finditer(tour.contenu))
    if not verdicts or verdicts[-1][0] == "CONFORME":
        return Avis(True, "", tour)
    suite = tour.contenu[verdicts[-1].end() :].strip(" *:\n")
    if len(suite) < 20:  # l'explication précède le verdict
        suite = tour.contenu[-MAX_REMARQUE:]
    return Avis(False, suite[:MAX_REMARQUE], tour)
