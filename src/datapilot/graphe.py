"""L'agent de l'étape 1.6 réécrit avec LangGraph (étape 1.8).

    uv run python -m datapilot.graphe "Combien de tués en 2023 ?"

    agent -> controle -> [approbation] -> outils -> agent ...
                                          outils -> [relecture] -> agent ou fin

Les outils, les consignes et les contrôles sont ceux de agent.py : seul l'enchaînement change. Le
graphe ajoute deux choses :
- approbation : une requête trop coûteuse met la question en pause. L'état est enregistré dans
  SQLite, la réponse humaine peut donc arriver plus tard, même après un redémarrage ;
- relecture (option) : le SQL final est relu une fois avant de répondre (voir relecture.py).
"""

from __future__ import annotations

import argparse
import copy
import sqlite3
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from datapilot.agent import (
    RAPPEL_REPONDRE,
    Agent,
    Etape,
    Execution,
    _arguments,
    _cle,
    afficher,
)
from datapilot.config import CHEMIN_CONVERSATIONS, CHEMIN_ENTREPOT
from datapilot.cout import SEUIL_APPROBATION, lignes_estimees
from datapilot.entrepot import connexion
from datapilot.modeles import (
    ArretEvaluation,
    Messages,
    PanneModele,
    RetourOutil,
    Tour,
    creer_modele,
)
from datapilot.observabilite import envoyer, observer
from datapilot.outils import Outils, Retour
from datapilot.relecture import relire

# Seules ces classes peuvent être recréées en relisant une conversation enregistrée.
SERIALISATION = JsonPlusSerializer(
    allowed_msgpack_modules=[
        ("datapilot.agent", "Execution"),
        ("datapilot.agent", "Etape"),
        ("datapilot.modeles", "Tour"),
        ("datapilot.modeles", "Appel"),
        ("datapilot.modeles", "RetourOutil"),
    ]
)


class Etat(TypedDict):
    ex: Execution
    messages: Messages
    numero: int
    relance: int
    debut_repetition: int
    position: int  # place du dernier tour du modèle dans messages
    texte_libre: str
    a_approuver: list[dict]
    refusees: list[str]
    relu: bool
    secours: dict  # la réponse d'avant relecture, si la correction n'aboutit pas


@dataclass(frozen=True)
class Attente:
    """La question est en pause : un humain doit accepter ou refuser ces requêtes."""

    id: str
    requetes: list[dict]  # {"sql", "lignes_estimees"}


class ConversationInconnue(LookupError):
    """Aucune approbation en attente sous cet identifiant."""


def ouvrir_conversations(chemin: Path = CHEMIN_CONVERSATIONS) -> SqliteSaver:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    # L'API sert chaque requête dans un fil d'exécution différent.
    con = sqlite3.connect(chemin, check_same_thread=False)
    return SqliteSaver(con, serde=SERIALISATION)


def _sql(appel) -> str:
    """Le SQL qu'un appel d'outil ferait exécuter, vide s'il n'y en a pas."""
    try:
        arguments = _arguments(appel)
    except ValueError:
        return ""
    sql = arguments.get("sql") if isinstance(arguments, dict) else ""
    return sql if isinstance(sql, str) else ""


class AgentGraphe(Agent):
    def __init__(
        self,
        *args,
        relecteur: bool = False,
        conversations=None,
        seuil: int = SEUIL_APPROBATION,
        **options,
    ):
        super().__init__(*args, **options)
        self.relecteur, self.seuil = relecteur, seuil
        self.conversations = conversations or InMemorySaver(serde=SERIALISATION)
        graphe = StateGraph(Etat)
        graphe.add_node("agent", self._noeud_agent)
        graphe.add_node("controle", self._noeud_controle)
        graphe.add_node("approbation", self._noeud_approbation)
        graphe.add_node("outils", self._noeud_outils)
        graphe.add_node("relecture", self._noeud_relecture)
        graphe.add_edge(START, "agent")
        graphe.add_conditional_edges(
            "agent", self._apres_agent, ["controle", "agent", END]
        )
        graphe.add_conditional_edges(
            "controle",
            lambda e: "approbation" if e["a_approuver"] else "outils",
            ["approbation", "outils"],
        )
        graphe.add_edge("approbation", "outils")
        graphe.add_conditional_edges(
            "outils", self._apres_outils, ["agent", "relecture", END]
        )
        graphe.add_conditional_edges("relecture", self._suite, ["agent", END])
        self.graphe = graphe.compile(checkpointer=self.conversations)

    # --- nœuds. Chacun travaille sur une copie : si le nœud échoue, l'état enregistré est intact.

    def _noeud_agent(self, etat: Etat) -> dict:
        ex, messages = copy.deepcopy(etat["ex"]), list(etat["messages"])
        debut = time.perf_counter()
        numero = etat["numero"] + 1
        tour = self._demander(messages, ex, etat["relance"])
        position, texte_libre = len(messages), etat["texte_libre"]
        messages.append(tour)
        if not tour.appels:
            if texte_libre:
                self._conclure_sans_outil(ex, tour.contenu or texte_libre)
            else:
                texte_libre = tour.contenu or "(vide)"
                messages.append({"role": "user", "content": RAPPEL_REPONDRE})
        ex.duree_s += time.perf_counter() - debut
        self._verifier_budget(ex, numero, bool(tour.appels))
        return {
            "ex": self._secourir(ex, etat["secours"]),
            "messages": messages,
            "numero": numero,
            "position": position,
            "texte_libre": texte_libre,
        }

    def _noeud_controle(self, etat: Etat) -> dict:
        """Estime le coût avant toute exécution. Ne modifie rien d'autre que la liste."""
        ex, a_approuver = etat["ex"], []
        for appel in etat["messages"][etat["position"]].appels:
            sql = _sql(appel)
            connues = map(_cle, [*ex.sql_executes, *etat["refusees"]])
            if not sql or _cle(sql) in connues:
                continue
            lignes = lignes_estimees(self.outils.con, sql)
            if lignes > self.seuil:
                a_approuver.append({"sql": sql, "lignes_estimees": lignes})
        return {"a_approuver": a_approuver}

    def _noeud_approbation(self, etat: Etat) -> dict:
        # LangGraph réexécute ce nœud depuis le début à la reprise : il ne fait donc rien d'autre.
        accord = interrupt({"requetes": etat["a_approuver"]})
        if accord is True:
            return {"a_approuver": []}
        nouvelles = [r["sql"] for r in etat["a_approuver"]]
        return {"a_approuver": [], "refusees": [*etat["refusees"], *nouvelles]}

    def _noeud_outils(self, etat: Etat) -> dict:
        ex, messages = copy.deepcopy(etat["ex"]), list(etat["messages"])
        debut = time.perf_counter()
        numero, position, relance = etat["numero"], etat["position"], etat["relance"]
        tour: Tour = messages[position]
        refusees = set(map(_cle, etat["refusees"]))
        repetition = all(self._deja_fait(a, ex) for a in tour.appels)
        for appel in tour.appels:
            if _cle(_sql(appel)) in refusees:
                retour = self._refuser(appel, ex, numero)
            else:
                retour = self._executer(appel, ex, numero)
            if ex.reponse is not None:
                ex.duree_s += time.perf_counter() - debut
                return {"ex": ex, "messages": messages}
            texte = retour.texte
            if numero == self.max_etapes - 1:
                texte += "\n\nDERNIÈRE ÉTAPE : appelle repondre maintenant."
            messages.append(RetourOutil(appel, texte))
        debut_repetition = etat["debut_repetition"]
        if repetition:  # voir agent.py : une seule répétition reste visible
            if relance:
                del messages[debut_repetition:position]
            else:
                debut_repetition = position
        relance = relance + 1 if repetition else 0
        ex.duree_s += time.perf_counter() - debut
        if self._contexte_plein(messages, tour):
            ex.erreur = "contexte épuisé"
        else:
            self._verifier_budget(ex, numero)
        return {
            "ex": self._secourir(ex, etat["secours"]),
            "messages": messages,
            "relance": relance,
            "debut_repetition": debut_repetition,
        }

    def _noeud_relecture(self, etat: Etat) -> dict:
        ex, messages = copy.deepcopy(etat["ex"]), list(etat["messages"])
        debut = time.perf_counter()
        with observer("relecture", "generation", input=ex.sql) as trace:
            avis = relire(
                self.modele, self.consignes, self.schemas, ex.question, ex.sql
            )
            trace.update(output=avis.tour.contenu)
        duree = time.perf_counter() - debut
        ex.appels_modele += 1
        ex.tokens_entree += avis.tour.tokens_entree
        ex.tokens_sortie += avis.tour.tokens_sortie
        ex.duree_s += duree
        etape = Etape(
            etat["numero"],
            "relecture",
            {"sql": ex.sql},
            True,
            avis.tour.contenu,
            round(duree, 3),
        )
        ex.etapes.append(etape)
        self.suivi(etape)
        if avis.conforme:
            return {"ex": ex, "relu": True}
        secours = {c: getattr(ex, c) for c in ("reponse", "sql", "interpretation")}
        ex.reponse, ex.sql, ex.interpretation = None, None, ""
        remarque = (
            f"RELECTURE : la requête semble incomplète. {avis.probleme}\nSi la remarque est "
            "juste, exécute une requête corrigée avec run_sql puis rappelle repondre. Sinon, "
            "rappelle repondre sans rien changer."
        )
        # Chaque appel doit recevoir un retour, y compris ceux que la réponse a interrompus.
        tour: Tour = messages[etat["position"]]
        faits = len(messages) - etat["position"] - 1
        messages += [RetourOutil(appel, remarque) for appel in tour.appels[faits:]]
        if self._contexte_plein(messages, tour):
            ex.erreur = "contexte épuisé"
        return {
            "ex": self._secourir(ex, secours),
            "messages": messages,
            "relu": True,
            "secours": secours,
        }

    # --- aiguillages

    def _apres_agent(self, etat: Etat) -> str:
        if etat["messages"][etat["position"]].appels:
            return "controle"
        return self._suite(etat)

    def _apres_outils(self, etat: Etat) -> str:
        relisible = (
            self.relecteur
            and not etat["relu"]
            and etat["ex"].reponse is not None
            and etat["ex"].sql
            and not etat["ex"].erreur
            and etat["numero"] < self.max_etapes
        )
        return "relecture" if relisible else self._suite(etat)

    @staticmethod
    def _suite(etat: Etat) -> str:
        fini = etat["ex"].reponse is not None or etat["ex"].erreur
        return END if fini else "agent"

    # --- aides

    def _verifier_budget(self, ex: Execution, numero: int, en_cours=False) -> None:
        if numero >= self.max_etapes and ex.reponse is None and not en_cours:
            ex.erreur = "budget d'étapes épuisé"

    @staticmethod
    def _secourir(ex: Execution, secours: dict) -> Execution:
        """Une correction qui n'aboutit pas ne doit pas faire perdre la première réponse."""
        if ex.erreur and ex.reponse is None and secours:
            vars(ex).update(secours)
        return ex

    def _refuser(self, appel, ex: Execution, numero: int) -> Retour:
        retour = Retour(
            "ERREUR : l'utilisateur a refusé cette requête, trop coûteuse : une jointure y "
            "multiplie les lignes. Vérifie les conditions de jointure, ou agrège chaque table "
            "avant de joindre.",
            ok=False,
        )
        etape = Etape(numero, appel.nom, appel.arguments, False, retour.texte, 0.0)
        ex.etapes.append(etape)
        self.suivi(etape)
        return retour

    # --- utilisation

    def _avancer(self, id_: str, entree) -> Execution | Attente:
        reglages = {
            "configurable": {"thread_id": id_},
            "recursion_limit": 5 * self.max_etapes + 10,
        }
        sortie = self.graphe.invoke(entree, reglages, version="v2")
        if sortie.interrupts:
            return Attente(id_, sortie.interrupts[0].value["requetes"])
        self.conversations.delete_thread(id_)  # terminée : plus rien à reprendre
        return sortie.value["ex"]

    def _depart(self, question: str) -> Etat:
        return Etat(
            ex=Execution(question),
            messages=[
                {"role": "system", "content": self.consignes},
                {"role": "user", "content": question},
            ],
            numero=0,
            relance=0,
            debut_repetition=0,
            position=0,
            texte_libre="",
            a_approuver=[],
            refusees=[],
            relu=False,
            secours={},
        )

    def _boucle(self, ex: Execution) -> None:
        """Pour l'évaluation : personne n'est là pour approuver, le délai SQL protège seul."""
        id_ = uuid.uuid4().hex
        sortie = self._avancer(id_, self._depart(ex.question))
        while isinstance(sortie, Attente):
            sortie = self._avancer(id_, Command(resume=True))
        vars(ex).update(vars(sortie))

    def demander(self, question: str) -> Execution | Attente:
        id_ = uuid.uuid4().hex
        with observer("question", "agent", input=question):
            try:
                return self._avancer(id_, self._depart(question))
            except Exception:
                self.conversations.delete_thread(id_)  # l'utilisateur n'a pas reçu l'id
                raise

    def reprendre(self, id_: str, approuve: bool) -> Execution | Attente:
        etat = self.graphe.get_state({"configurable": {"thread_id": id_}})
        if not etat.next:
            raise ConversationInconnue(id_)
        # Après une panne du modèle, la décision est déjà enregistrée : on continue sans elle.
        entree = Command(resume=approuve) if etat.interrupts else None
        with observer("reprise", "agent", input={"approuve": approuve}):
            return self._avancer(id_, entree)


def main(argv: list[str] | None = None) -> int:
    parseur = argparse.ArgumentParser(description="Pose une question à l'agent.")
    parseur.add_argument("question")
    parseur.add_argument("--relecteur", action="store_true", help="relit le SQL final")
    args = parseur.parse_args(argv)
    if not CHEMIN_ENTREPOT.exists():
        print(f"Entrepôt introuvable : {CHEMIN_ENTREPOT}")
        return 1
    try:
        with connexion() as con:
            agent = AgentGraphe(
                creer_modele(),
                Outils(con),
                suivi=afficher,
                catalogue_complet=True,
                relecteur=args.relecteur,
            )
            sortie = agent.demander(args.question)
            while isinstance(sortie, Attente):
                for r in sortie.requetes:
                    print(f"\nRequête coûteuse ({r['lignes_estimees']:,} lignes) :")
                    print(r["sql"])
                accord = input("Exécuter quand même ? [o/N] ").strip().lower() == "o"
                sortie = agent.reprendre(sortie.id, accord)
    except (ArretEvaluation, PanneModele) as e:
        print(f"Arrêt : {e}")
        return 1
    finally:
        envoyer()
    print(f"\n{sortie.reponse or f'Pas de réponse : {sortie.erreur}'}")
    print(f"Interprétation : {sortie.interpretation or '-'}\nSQL : {sortie.sql}")
    return 0 if sortie.reponse else 1


if __name__ == "__main__":
    sys.exit(main())
