"""Évaluation par exécution : on compare les RÉSULTATS des requêtes, pas leur texte.

Deux SQL différents peuvent être justes tous les deux. On exécute donc celui du modèle et
celui de référence, puis on compare les lignes obtenues.

Le même code évaluera la baseline (étape 1.3) puis l'agent (étape 1.7) : il ne connaît du
système testé qu'une fonction question -> Reponse.
"""

from __future__ import annotations

import math
import random
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import permutations

import duckdb

from datapilot.entrepot import executer_sql

MAX_COLONNES = 8  # au-delà, l'essai de toutes les correspondances devient trop long

# Verdicts. Seul JUSTE compte dans l'exactitude d'exécution (EX).
JUSTE = "juste"
COLONNES_EN_TROP = "colonnes_en_trop"  # bonnes valeurs, plus des colonnes non demandées
INTERPRETATION_TUE = "interpretation_tue"  # lecture acceptable, mais non annoncée
RESULTAT_DIFFERENT = "resultat_different"
ERREUR_SQL = "erreur_sql"
DELAI = "delai_depasse"
REPONSE_ILLISIBLE = "reponse_illisible"
SANS_REPONSE = "sans_reponse"  # l'agent a épuisé son budget ou n'a pas donné de SQL
ERREUR_API = "erreur_api"  # panne, pas une erreur du modèle : l'exécution est à refaire


@dataclass
class Reponse:
    """Ce que renvoie un système testé pour une question."""

    sql: str | None = None
    interpretation: str = ""
    erreur: str | None = None  # REPONSE_ILLISIBLE, SANS_REPONSE ou ERREUR_API
    detail: str = ""
    modele: str = ""
    tokens_entree: int = 0
    tokens_sortie: int = 0
    trace: dict = field(
        default_factory=dict
    )  # chemin suivi par l'agent, s'il y en a un


def normaliser(valeur):
    """5, 5.0 et Decimal('5.00') sont la même réponse ; un NaN équivaut à un NULL."""
    if isinstance(valeur, bool):
        return valeur
    if isinstance(valeur, (int, float, Decimal)):
        nombre = float(valeur)
        return None if math.isnan(nombre) else round(nombre, 2)
    if isinstance(valeur, datetime) and valeur.time() == datetime.min.time():
        return valeur.date()
    return valeur


def comparer(
    obtenu: list[tuple], attendu: list[tuple], ordre_compte: bool = False
) -> str:
    """Compare deux résultats sans tenir compte du nom ni de l'ordre des colonnes.

    On cherche une correspondance entre colonnes qui rend les lignes identiques. Elle est la
    même pour toutes les lignes : intervertir deux valeurs sur une seule ligne reste une erreur.
    """
    if len(obtenu) != len(attendu):
        return RESULTAT_DIFFERENT
    if not attendu:
        return JUSTE
    obtenu = [tuple(normaliser(v) for v in ligne) for ligne in obtenu]
    attendu = [tuple(normaliser(v) for v in ligne) for ligne in attendu]
    n_obtenu, n_attendu = len(obtenu[0]), len(attendu[0])
    if n_obtenu < n_attendu or n_obtenu > MAX_COLONNES:
        return RESULTAT_DIFFERENT
    forme = list if ordre_compte else Counter
    cible = forme(attendu)
    for colonnes in permutations(range(n_obtenu), n_attendu):
        if forme([tuple(ligne[i] for i in colonnes) for ligne in obtenu]) == cible:
            return JUSTE if n_obtenu == n_attendu else COLONNES_EN_TROP
    return RESULTAT_DIFFERENT


def juger(q: dict, rep: Reponse, con: duckdb.DuckDBPyConnection) -> dict:
    """Verdict pour une question, avec de quoi relire l'erreur à la main."""
    attendu = executer_sql(con, q["sql_reference"])
    fiche = {"verdict": rep.erreur, "detail": rep.detail, "attendu": attendu[:5]}
    if rep.erreur:
        return fiche
    try:
        obtenu = executer_sql(con, rep.sql)
    except duckdb.InterruptException:
        return {**fiche, "verdict": DELAI}
    except duckdb.Error as e:
        return {**fiche, "verdict": ERREUR_SQL, "detail": str(e)}
    verdict = comparer(obtenu, attendu, q["ordre_compte"])
    if verdict != JUSTE:
        for sql in q.get("sql_alternatives", []):
            if comparer(obtenu, executer_sql(con, sql), q["ordre_compte"]) == JUSTE:
                verdict = JUSTE if rep.interpretation else INTERPRETATION_TUE
                break
    return {**fiche, "verdict": verdict, "obtenu": obtenu[:5]}


def evaluer(
    questions: list[dict],
    repondre: Callable[[str], Reponse],
    con: duckdb.DuckDBPyConnection,
    suivi: Callable[[dict], None] = lambda fiche: None,
) -> list[dict]:
    fiches = []
    for q in questions:
        debut = time.perf_counter()
        rep = repondre(q["question"])
        latence = round(time.perf_counter() - debut, 3)
        fiche = {
            "id": q["id"],
            "niveau": q["niveau"],
            "question": q["question"],
            **juger(q, rep, con),
            "sql": rep.sql,
            "interpretation": rep.interpretation,
            "modele": rep.modele,
            "latence_s": latence,
            "tokens_entree": rep.tokens_entree,
            "tokens_sortie": rep.tokens_sortie,
            **({"trace": rep.trace} if rep.trace else {}),
        }
        fiches.append(fiche)
        suivi(fiche)
    return fiches


def intervalle(succes: list[float], tirages: int = 2000) -> tuple[float, float]:
    """Intervalle de confiance à 95 % par bootstrap (rééchantillonnage des questions).

    Avec plusieurs exécutions, donner la moyenne de chaque question : trois essais sur la même
    question ne sont pas trois questions, et l'intervalle serait artificiellement étroit.
    """
    alea = random.Random(0)
    n = len(succes)
    taux = sorted(sum(alea.choices(succes, k=n)) / n for _ in range(tirages))
    return taux[int(0.025 * tirages)], taux[int(0.975 * tirages) - 1]


def resumer(fiches: list[dict]) -> dict:
    """Exactitude globale et par niveau. Les pannes d'API sont exclues et comptées à part."""
    valides = [f for f in fiches if f["verdict"] != ERREUR_API]
    lots = {"global": valides}
    for niveau in sorted({f["niveau"] for f in valides}):
        lots[f"niveau {niveau}"] = [f for f in valides if f["niveau"] == niveau]
    lignes = {}
    for nom, lot in lots.items():
        if lot:
            succes = [f["verdict"] == JUSTE for f in lot]
            bas, haut = intervalle(succes)
            lignes[nom] = {
                "n": len(lot),
                "justes": sum(succes),
                "ex": round(sum(succes) / len(lot), 4),
                "ic95": [round(bas, 4), round(haut, 4)],
            }
    latences = sorted(f["latence_s"] for f in valides) or [0.0]
    return {
        "exactitude": lignes,
        "verdicts": dict(Counter(f["verdict"] for f in fiches).most_common()),
        "pannes_api": len(fiches) - len(valides),
        "latence_p50_s": latences[len(latences) // 2],
        "latence_p95_s": latences[math.ceil(0.95 * len(latences)) - 1],
        "tokens_entree": sum(f["tokens_entree"] for f in valides),
        "tokens_sortie": sum(f["tokens_sortie"] for f in valides),
    }


def tableau(resume: dict) -> str:
    lignes = ["| Questions | n | Justes | EX | IC 95 % |", "|---|---|---|---|---|"]
    for nom, r in resume["exactitude"].items():
        bas, haut = r["ic95"]
        lignes.append(
            f"| {nom} | {r['n']} | {r['justes']} | {r['ex']:.1%} | {bas:.0%} - {haut:.0%} |"
        )
    return "\n".join(lignes)
