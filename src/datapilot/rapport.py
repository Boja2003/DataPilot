"""Rapport de la campagne d'évaluation : métriques, tests statistiques, graphique.

uv run python -m datapilot.rapport                  # tableau Markdown et graphique
uv run python -m datapilot.rapport --relecture C    # cas à juger à la main
"""

from __future__ import annotations

import argparse
import math
import random
import sys
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

from matplotlib.figure import Figure
from matplotlib.ticker import PercentFormatter
from sqlglot.errors import SqlglotError

from datapilot.catalogue import tables_citees
from datapilot.config import CHEMIN_GOLDEN, DOSSIER_CAMPAGNE
from datapilot.evaluation import JUSTE, REPONSE_ILLISIBLE, SANS_REPONSE, intervalle
from datapilot.golden import lire
from datapilot.graphiques import BLEU, ENCRE, ENCRE_PALE, GRILLE
from datapilot.harnais import BRAS, lire_execution

Executions = list[list[dict]]  # une liste de fiches par exécution

# Les seules comparaisons qui permettent de conclure, choisies avant de voir les résultats (voir
# eval/plan_campagne.md). Tester toutes les paires finirait par en trouver une « significative »
# par hasard.
COMPARAISONS_PREVUES = [("A", "B"), ("B", "E"), ("B", "B9")]
SEUIL = 0.05


def charger_campagne(
    n_questions: int, dossier: Path = DOSSIER_CAMPAGNE
) -> tuple[dict[str, Executions], list[str]]:
    """Exécutions complètes de chaque bras, et avertissements."""
    campagne: dict[str, Executions] = {}
    avertissements, versions = [], defaultdict(set)
    for nom in BRAS:
        for chemin in sorted(dossier.glob(f"{nom}_*.jsonl")):
            entete, fiches = lire_execution(chemin)
            if len(fiches) < n_questions:
                avertissements.append(
                    f"{chemin.name} incomplet ({len(fiches)}/{n_questions}) : ignoré."
                )
                continue
            campagne.setdefault(nom, []).append(fiches)
            versions["golden"].add(entete["golden"])
            versions["catalogue"].add(entete["catalogue"])
            versions[f"système {nom}"].add(entete["systeme"])
    avertissements += [
        f"Versions différentes de « {quoi} » : résultats non comparables."
        for quoi, valeurs in versions.items()
        if len(valeurs) > 1
    ]
    return campagne, avertissements


def par_question(executions: Executions) -> dict[str, list[dict]]:
    groupes = defaultdict(list)
    for fiches in executions:
        for f in fiches:
            groupes[f["id"]].append(f)
    return dict(groupes)


def verdicts_majoritaires(executions: Executions) -> dict[str, bool]:
    """Juste si plus de la moitié des exécutions le sont (à égalité : faux)."""
    return {
        id_: sum(f["verdict"] == JUSTE for f in fs) * 2 > len(fs)
        for id_, fs in par_question(executions).items()
    }


def mcnemar(a: dict[str, bool], b: dict[str, bool]) -> tuple[int, int, float]:
    """Test exact sur les désaccords. Renvoie (gagnées par b, perdues par b, p)."""
    gagnees = sum(b[i] and not a[i] for i in a)
    perdues = sum(a[i] and not b[i] for i in a)
    n = gagnees + perdues
    if n == 0:
        return 0, 0, 1.0
    queue = sum(math.comb(n, k) for k in range(min(gagnees, perdues) + 1)) / 2**n
    return gagnees, perdues, min(1.0, 2 * queue)


def holm(p: list[float]) -> list[float]:
    """Corrige des p-valeurs pour le nombre de tests (méthode de Holm)."""
    corriges, plancher = [0.0] * len(p), 0.0
    for rang, i in enumerate(sorted(range(len(p)), key=p.__getitem__)):
        plancher = max(plancher, min(1.0, p[i] * (len(p) - rang)))
        corriges[i] = plancher
    return corriges


def _moyenne(valeurs) -> float | None:
    valeurs = list(valeurs)
    return sum(valeurs) / len(valeurs) if valeurs else None


def _centile(valeurs: list[float], part: float) -> float:
    return sorted(valeurs)[math.ceil(part * len(valeurs)) - 1]


def _rappel_tables(sql: str | None, attendues: list[str]) -> float:
    if not sql:
        return 0.0
    try:
        return len(tables_citees(sql) & set(attendues)) / len(attendues)
    except SqlglotError:
        return 0.0


def _appels_inutiles(etapes: list[dict]) -> int:
    """Appels en échec que rien n'a corrigé ensuite, et répétitions refusées."""
    inutiles = 0
    for i, e in enumerate(etapes):
        if e["ok"]:
            continue
        corrige = any(s["ok"] and s["outil"] == e["outil"] for s in etapes[i + 1 :])
        inutiles += "déjà fait exactement cet appel" in e["texte"] or not corrige
    return inutiles


def mesurer(executions: Executions, golden: dict[str, dict]) -> dict:
    fiches = [f for execution in executions for f in execution]
    questions = par_question(executions)
    # Une valeur par question : la part de ses exécutions qui sont justes.
    parts = {
        id_: _moyenne(f["verdict"] == JUSTE for f in fs)
        for id_, fs in questions.items()
    }
    repondues = [
        f for f in fiches if f["verdict"] not in (SANS_REPONSE, REPONSE_ILLISIBLE)
    ]
    traces = [f["trace"]["etapes"] for f in fiches if f.get("trace")]
    erreurs_sql = [
        f
        for f in fiches
        if any(
            e["outil"] == "run_sql" and not e["ok"]
            for e in f.get("trace", {}).get("etapes", [])
        )
    ]
    return {
        "n": len(executions),
        "ex": _moyenne(parts.values()),
        "ic95": intervalle(list(parts.values())),
        "ex_par_execution": [
            _moyenne(f["verdict"] == JUSTE for f in e) for e in executions
        ],
        "niveaux": {
            n: _moyenne(p for i, p in parts.items() if golden[i]["niveau"] == n)
            for n in sorted({golden[i]["niveau"] for i in parts})
        },
        "verdicts": Counter(f["verdict"] for f in fiches),
        "taux_reponse": len(repondues) / len(fiches),
        "precision_si_repond": _moyenne(f["verdict"] == JUSTE for f in repondues),
        "rappel_tables": _moyenne(
            _rappel_tables(f["sql"], golden[f["id"]]["tables_attendues"])
            for f in fiches
        ),
        "outils_moyens": _moyenne(map(len, traces)),
        "inutiles_moyens": _moyenne(map(_appels_inutiles, traces)),
        "avec_erreur_sql": len(erreurs_sql),
        "auto_correction": _moyenne(f["verdict"] == JUSTE for f in erreurs_sql),
        "p50": _centile([f["latence_s"] for f in fiches], 0.5),
        "p95": _centile([f["latence_s"] for f in fiches], 0.95),
        "tokens": _moyenne(f["tokens_entree"] + f["tokens_sortie"] for f in fiches),
        "stabilite": _moyenne(
            len({f["verdict"] for f in fs}) == 1 for fs in questions.values()
        )
        if len(executions) > 1
        else None,
        "interpretation_niveau_4": _moyenne(
            bool(f["interpretation"]) for f in fiches if f["niveau"] == 4
        ),
    }


def _pc(valeur: float | None) -> str:
    return "-" if valeur is None else f"{valeur:.0%}".replace("%", " %")


def _nb(valeur: float | None, decimales: int = 1) -> str:
    return "-" if valeur is None else f"{valeur:.{decimales}f}".replace(".", ",")


def rediger(campagne: dict[str, Executions], mesures: dict[str, dict]) -> str:
    lignes = [
        (
            "| Bras | Exéc. | EX (IC 95 %) | EX niv. 1 / 2 / 3 / 4 | Outils / q | p50 / p95 (s) "
            "| Tokens / q |"
        ),
        "|---|---|---|---|---|---|---|",
    ]
    for nom, m in mesures.items():
        bas, haut = m["ic95"]
        niveaux = " / ".join(_pc(v) for v in m["niveaux"].values())
        lignes.append(
            f"| {nom} : {BRAS[nom].description} | {m['n']} | {_pc(m['ex'])} "
            f"({_pc(bas)} - {_pc(haut)}) | {niveaux} | {_nb(m['outils_moyens'])} "
            f"| {m['p50']:.0f} / {m['p95']:.0f} | {m['tokens']:.0f} |"
        )
    lignes += [
        "",
        (
            "| Bras | Répond | Juste quand il répond | Rappel des tables | Appels inutiles / q "
            "| Auto-correction | Stabilité | Interprétation énoncée (niv. 4) |"
        ),
        "|---|---|---|---|---|---|---|---|",
    ]
    for nom, m in mesures.items():
        correction = "-"
        if m["avec_erreur_sql"]:
            correction = f"{_pc(m['auto_correction'])} de {m['avec_erreur_sql']}"
        lignes.append(
            f"| {nom} | {_pc(m['taux_reponse'])} | {_pc(m['precision_si_repond'])} "
            f"| {_pc(m['rappel_tables'])} | {_nb(m['inutiles_moyens'], 2)} | {correction} "
            f"| {_pc(m['stabilite'])} | {_pc(m['interpretation_niveau_4'])} |"
        )
    lignes += ["", "Verdicts :", ""]
    lignes += [
        f"- {nom} : " + ", ".join(f"{v} {n}" for v, n in m["verdicts"].most_common())
        for nom, m in mesures.items()
    ]
    if len(campagne) > 1:
        majorite = {nom: verdicts_majoritaires(e) for nom, e in campagne.items()}
        tests = {
            paire: mcnemar(majorite[paire[0]], majorite[paire[1]])
            for paire in combinations(campagne, 2)
        }
        # Corrigé pour les trois comparaisons prévues, même si un bras manque encore.
        prevus = [tests[c][2] if c in tests else 1.0 for c in COMPARAISONS_PREVUES]
        corriges = dict(zip(COMPARAISONS_PREVUES, holm(prevus), strict=True))
        lignes += [
            "",
            "Écarts entre bras (McNemar exact, verdict majoritaire de chaque question) :",
            "",
            "| De | Vers | Gagnées | Perdues | p | p corrigé (Holm) | Écart démontré à 5 % ? |",
            "|---|---|---|---|---|---|---|",
        ]
        for (a, b), (gagnees, perdues, p) in tests.items():
            corrige, conclusion = "-", "non prévu, à titre indicatif"
            if (a, b) in corriges:
                corrige = _nb(corriges[a, b], 3)
                conclusion = "oui" if corriges[a, b] < SEUIL else "non"
            lignes.append(
                f"| {a} | {b} | {gagnees} | {perdues} | {_nb(p, 3)} | {corrige} "
                f"| {conclusion} |"
            )
    return "\n".join(lignes)


def tracer(mesures: dict[str, dict], chemin: Path) -> None:
    """À gauche, l'exactitude et son intervalle ; à droite, ce qu'elle coûte en temps."""
    figure = Figure(
        figsize=(10, 1.8 + 0.5 * len(mesures)), dpi=150, layout="constrained"
    )
    gauche, droite = figure.subplots(1, 2, sharey=True, width_ratios=[3, 2])
    noms = list(mesures)
    for i, nom in enumerate(noms):
        m = mesures[nom]
        gauche.plot(m["ic95"], [i, i], color=BLEU, linewidth=2, alpha=0.45)
        gauche.plot(m["ex"], i, "o", color=BLEU, markersize=9)
        gauche.annotate(
            _pc(m["ex"]),
            (m["ex"], i),
            (0, 8),
            textcoords="offset points",
            ha="center",
            color=ENCRE,
        )
    barres = droite.barh(noms, [mesures[n]["p50"] for n in noms], 0.4, color=BLEU)
    droite.bar_label(barres, fmt="%.0f s", padding=4, color=ENCRE)
    gauche.set_yticks(range(len(noms)), [f"{n} : {BRAS[n].description}" for n in noms])
    gauche.set_ylim(len(noms) - 0.4, -0.7)
    gauche.set_xlim(0, 1)
    gauche.xaxis.set_major_formatter(PercentFormatter(1))
    gauche.grid(axis="x", color=GRILLE, linewidth=1)
    gauche.set_title("Réponses justes, IC 95 %", loc="left", color=ENCRE)
    droite.set_title("Temps médian par question", loc="left", color=ENCRE)
    droite.xaxis.set_visible(False)
    droite.margins(x=0.15)
    for axes in (gauche, droite):
        axes.spines[:].set_visible(False)
        axes.tick_params(length=0, labelcolor=ENCRE_PALE)
    figure.savefig(chemin)


def fiche_relecture(fiches: list[dict], golden: dict[str, dict], n: int = 20) -> str:
    """Cas tirés au sort à juger à la main, pour mesurer les erreurs du juge automatique."""
    alea = random.Random(0)
    fausses = [f for f in fiches if f["verdict"] != JUSTE]
    justes = [f for f in fiches if f["verdict"] == JUSTE]
    choisies = alea.sample(fausses, min(n, len(fausses)))
    choisies += alea.sample(justes, min(n // 2, len(justes)))
    blocs = [
        (
            "# Validation du juge\n\nPour chaque cas, écris `juste` ou `faux` après « Humain : » "
            "sans te fier au verdict du juge."
        )
    ]
    for f in sorted(choisies, key=lambda f: f["id"]):
        blocs.append(
            f"## {f['id']} : {f['question']}\n\nHumain : \n\n"
            f"- Juge : {f['verdict']}\n- Attendu : `{f['attendu']}`\n"
            f"- Obtenu : `{f.get('obtenu')}`\n- Interprétation : {f['interpretation'] or '-'}"
            f"\n\n```sql\n-- référence\n{golden[f['id']]['sql_reference'].strip()}\n"
            f"-- système\n{f['sql']}\n```"
        )
    return "\n\n".join(blocs) + "\n"


def main(argv: list[str] | None = None) -> int:
    parseur = argparse.ArgumentParser(description="Rapport de la campagne.")
    parseur.add_argument(
        "--relecture", choices=BRAS, help="prépare la validation du juge"
    )
    args = parseur.parse_args(argv)
    golden = {q["id"]: q for q in lire(CHEMIN_GOLDEN)}
    campagne, avertissements = charger_campagne(len(golden))
    for a in avertissements:
        print(f"ATTENTION : {a}")
    if not campagne:
        print("Aucune exécution complète. Lance : uv run python -m datapilot.harnais C")
        return 1
    if args.relecture:
        if args.relecture not in campagne:
            print(f"Aucune exécution complète du bras {args.relecture}.")
            return 1
        chemin = DOSSIER_CAMPAGNE / f"relecture_{args.relecture}.md"
        if chemin.exists():
            print(f"{chemin} existe déjà : je n'écrase pas tes annotations.")
            return 1
        fiches = campagne[args.relecture][0]
        chemin.write_text(fiche_relecture(fiches, golden), encoding="utf-8")
        print(f"À annoter : {chemin}")
        return 0
    mesures = {nom: mesurer(e, golden) for nom, e in campagne.items()}
    texte = rediger(campagne, mesures)
    print(texte)
    (DOSSIER_CAMPAGNE / "rapport.md").write_text(
        f"# Résultats\n\n{texte}\n\n![Résultats](rapport.png)\n", encoding="utf-8"
    )
    tracer(mesures, DOSSIER_CAMPAGNE / "rapport.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
