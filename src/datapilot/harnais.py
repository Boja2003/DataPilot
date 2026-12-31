"""Harnais d'évaluation (étape 1.7) : plusieurs systèmes, mêmes questions, plusieurs fois.

    uv run python -m datapilot.harnais C            # une exécution du bras C
    uv run python -m datapilot.harnais A B C --n 3  # trois exécutions de chaque
    uv run python -m datapilot.harnais A B C --n 3 --heures 8  # s'arrête seul après 8 h
    uv run python -m datapilot.rapport              # tableau et graphique

Une exécution dure de 40 minutes à plusieurs heures en local. Chaque réponse est donc écrite
sur le disque dès qu'elle arrive : après une coupure, la même commande reprend où elle en était.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import duckdb

from datapilot import baseline
from datapilot.agent import Agent
from datapilot.config import (
    CHEMIN_CATALOGUE,
    CHEMIN_ENTREPOT,
    CHEMIN_GOLDEN,
    DOSSIER_CAMPAGNE,
)
from datapilot.entrepot import connexion
from datapilot.evaluation import ERREUR_API, Reponse, evaluer
from datapilot.golden import lire
from datapilot.graphe import AgentGraphe
from datapilot.modeles import ArretEvaluation, Modele, creer_modele
from datapilot.outils import Outils

# Le comportement de l'agent dépend aussi de son code, pas seulement de ses consignes.
CODE_AGENT = [
    "agent.py",
    "aide_sql.py",
    "documentation.py",
    "entrepot.py",
    "garde_fous.py",
    "graphiques.py",
    "modeles.py",
    "outils.py",
    "recherche.py",
    "schema.py",
]
MAX_PANNES = 3  # d'affilée : le modèle est en panne, inutile d'insister


class PauseCampagne(Exception):
    """Temps imparti écoulé : la même commande reprendra à la question suivante."""


@contextmanager
def sans_veille() -> Iterator[None]:
    """Empêche la mise en veille de Windows pendant la campagne, PC branché et capot ouvert.

    La veille fausse aussi les durées : une question avait « duré » 41 minutes. Rien n'est changé
    dans les réglages du PC, et la demande disparaît avec le programme. L'écran peut s'éteindre.
    """
    if sys.platform != "win32":
        yield
        return
    continu, systeme = 0x80000000, 0x00000001
    demander = ctypes.windll.kernel32.SetThreadExecutionState
    demander.argtypes, demander.restype = [ctypes.c_uint32], ctypes.c_uint32
    if not demander(continu | systeme):
        print("ATTENTION : la mise en veille n'a pas pu être bloquée.")
    try:
        yield
    finally:
        demander(continu)


@dataclass(frozen=True)
class Bras:
    description: str
    modele: str
    agent: bool = True
    catalogue_complet: bool = False
    graphe: bool = False
    relecteur: bool = False


BRAS = {
    "A": Bras("Baseline, un seul appel", "qwen3.5:4b", agent=False),
    "B": Bras("Agent, catalogue complet", "qwen3.5:4b", catalogue_complet=True),
    "C": Bras("Agent complet", "qwen3.5:4b"),
    "L": Bras("B en LangGraph", "qwen3.5:4b", catalogue_complet=True, graphe=True),
    "E": Bras(
        "L avec relecture du SQL",
        "qwen3.5:4b",
        catalogue_complet=True,
        graphe=True,
        relecteur=True,
    ),
    "A9": Bras("Baseline, modèle 9b", "qwen3.5:9b", agent=False),
    "B9": Bras("Agent, catalogue complet, 9b", "qwen3.5:9b", catalogue_complet=True),
    "D": Bras("Agent complet, modèle 9b", "qwen3.5:9b"),
}


def construire(
    bras: Bras, con: duckdb.DuckDBPyConnection, modele: Modele | None = None
) -> tuple[Callable[[str], Reponse], str]:
    """Le système à tester, et une empreinte de tout ce qui définit son comportement."""
    if bras.agent:
        modele = modele or creer_modele("ollama", bras.modele)
        options = {"catalogue_complet": bras.catalogue_complet}
        if bras.graphe:
            systeme = AgentGraphe(
                modele, Outils(con), relecteur=bras.relecteur, **options
            )
        else:
            systeme = Agent(modele, Outils(con), **options)
        definition = [systeme.consignes, systeme.schemas, systeme.max_etapes]
        definition += [
            Path(__file__).with_name(f).read_text(encoding="utf-8") for f in CODE_AGENT
        ]
        if bras.graphe:
            definition.append(bras.relecteur)
            definition += [
                Path(__file__).with_name(f).read_text(encoding="utf-8")
                for f in ("graphe.py", "cout.py", "relecture.py")
            ]
    else:
        modele = modele or creer_modele("ollama", bras.modele, baseline.SCHEMA_REPONSE)
        systeme = baseline.Baseline(modele)
        definition = [systeme.systeme, baseline.SCHEMA_REPONSE]
    definition += [bras.modele, modele.reglages]
    texte = json.dumps(definition, ensure_ascii=False, sort_keys=True)
    return systeme, hashlib.sha256(texte.encode()).hexdigest()[:12]


def chemin_execution(nom: str, numero: int, dossier: Path = DOSSIER_CAMPAGNE) -> Path:
    return dossier / f"{nom}_{numero}.jsonl"


def lire_execution(chemin: Path) -> tuple[dict, list[dict]]:
    """En-tête et fiches. Une dernière ligne coupée par un arrêt brutal est ignorée."""
    lignes = []
    for ligne in chemin.read_text(encoding="utf-8").splitlines():
        try:
            lignes.append(json.loads(ligne))
        except json.JSONDecodeError:
            break
    if not lignes:
        raise ArretEvaluation(f"Fichier vide ou illisible : {chemin}")
    return lignes[0], lignes[1:]


def _ligne(objet: dict) -> str:
    return json.dumps(objet, ensure_ascii=False, default=str) + "\n"


def executer(
    nom: str,
    numero: int,
    questions: list[dict],
    con: duckdb.DuckDBPyConnection,
    dossier: Path = DOSSIER_CAMPAGNE,
    modele: Modele | None = None,
    fin: float | None = None,
) -> Path:
    """Fait, ou reprend, l'exécution n° numero d'un bras. S'arrête à l'instant fin."""
    systeme, empreinte = construire(BRAS[nom], con, modele)
    entete = {
        "bras": nom,
        "execution": numero,
        "modele": BRAS[nom].modele,
        "systeme": empreinte,
        "catalogue": baseline._empreinte(CHEMIN_CATALOGUE),
        "golden": baseline._empreinte(CHEMIN_GOLDEN),
    }
    chemin = chemin_execution(nom, numero, dossier)
    faites: set[str] = set()
    if chemin.exists():
        ancien, fiches = lire_execution(chemin)
        differences = [c for c in entete if ancien.get(c) != entete[c]]
        if differences:
            raise ArretEvaluation(
                f"{chemin.name} vient d'une autre version ({', '.join(differences)}). "
                "Mélanger les deux fausserait le score : déplace ce fichier pour refaire "
                "l'exécution."
            )
        faites = {f["id"] for f in fiches}
        # Réécrit sans l'éventuelle ligne coupée, pour ne pas coller la suivante derrière.
        chemin.write_text("".join(map(_ligne, [ancien, *fiches])), encoding="utf-8")
    else:
        dossier.mkdir(parents=True, exist_ok=True)
        entete |= {
            "date": datetime.now().isoformat(timespec="seconds"),
            "commit": baseline._commit(),
        }
        chemin.write_text(_ligne(entete), encoding="utf-8")

    restantes = [q for q in questions if q["id"] not in faites]
    debut, faits, pannes = time.monotonic(), 0, 0

    def suivi(fiche: dict) -> None:
        nonlocal faits, pannes
        if (
            fiche["verdict"] == ERREUR_API
        ):  # non écrite : elle sera refaite à la reprise
            pannes += 1
            print(f"{nom}_{numero} {fiche['id']} : panne, {fiche['detail'][:150]}")
            if pannes >= MAX_PANNES:
                raise ArretEvaluation(f"{MAX_PANNES} pannes d'affilée.")
            return
        pannes = 0
        with chemin.open("a", encoding="utf-8") as f:
            f.write(_ligne(fiche))
        faits += 1
        reste = (time.monotonic() - debut) / faits * (len(restantes) - faits) / 60
        print(
            f"{nom}_{numero} {len(faites) + faits}/{len(questions)} {fiche['id']} "
            f"{fiche['verdict']} ({fiche['latence_s']:.0f} s), reste {reste:.0f} min",
            flush=True,
        )
        if fin and time.monotonic() >= fin:
            raise PauseCampagne

    if restantes:
        evaluer(restantes, systeme, con, suivi)
    return chemin


def main(argv: list[str] | None = None) -> int:
    parseur = argparse.ArgumentParser(description="Évalue un ou plusieurs bras.")
    parseur.add_argument("bras", nargs="+", choices=BRAS)
    parseur.add_argument("--n", type=int, default=1, help="exécutions par bras")
    parseur.add_argument("--heures", type=float, help="arrêt propre après cette durée")
    args = parseur.parse_args(argv)
    if not CHEMIN_ENTREPOT.exists():
        print(f"Entrepôt introuvable : {CHEMIN_ENTREPOT}")
        return 1
    questions = lire(CHEMIN_GOLDEN)  # jamais golden_test.yaml ici
    fin = time.monotonic() + args.heures * 3600 if args.heures else None
    incompletes = []
    try:
        with sans_veille(), connexion() as con:
            # Tous les bras une fois, puis une deuxième : un arrêt laisse des bras comparables.
            for numero in range(1, args.n + 1):
                for nom in args.bras:
                    # Second passage : refait les questions perdues par une panne passagère.
                    for _ in range(2):
                        chemin = executer(nom, numero, questions, con, fin=fin)
                        faites = len(lire_execution(chemin)[1])
                        if faites == len(questions):
                            break
                    if faites < len(questions):
                        incompletes.append(chemin.name)
                    print(f"{chemin.name} : {faites}/{len(questions)} questions")
    except PauseCampagne:
        print("\nTemps écoulé. Relance la même commande pour continuer.")
        return 0
    except ArretEvaluation as e:
        print(f"Évaluation arrêtée : {e}")
        return 1
    except KeyboardInterrupt:
        print("\nInterrompu. Relance la même commande pour reprendre.")
        return 1
    if incompletes:
        print(f"INCOMPLET : {', '.join(incompletes)}. Relance la même commande.")
        return 1
    print("CAMPAGNE TERMINÉE.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
