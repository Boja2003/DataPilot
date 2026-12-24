"""Tracé d'un graphique à partir d'une spécification.

Le modèle choisit QUOI montrer (requête, type, colonnes, titre) ; ce module décide COMMENT.
Le modèle n'écrit jamais de code Python : il n'y a donc rien à exécuter de sa part.
"""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path
from textwrap import fill

from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter, MaxNLocator

from datapilot.config import DOSSIER_GRAPHIQUES

BLEU, ENCRE, ENCRE_PALE, GRILLE = "#257de0", "#191919", "#666666", "#e6e6e6"
SOURCE = "Source : BAAC (ONISR), données 2019-2025"
MAX_BARRES = 30


class GraphiqueImpossible(ValueError):
    """Spécification inadaptée aux données. Le message est destiné au modèle."""


def _nombre(valeur: float, _=None) -> str:
    """Écriture française : 1 234,5"""
    texte = f"{valeur:,.2f}".rstrip("0").rstrip(".")
    return texte.replace(",", "\u202f").replace(".", ",")


def _position(colonnes: list[str], nom: str) -> int:
    noms = [c.lower() for c in colonnes]
    if nom.lower() not in noms:
        raise GraphiqueImpossible(
            f"Colonne « {nom} » absente du résultat. Colonnes : {', '.join(colonnes)}."
        )
    return noms.index(nom.lower())


def _est_nombre(valeur) -> bool:
    return isinstance(valeur, (int, float, Decimal)) and not isinstance(valeur, bool)


def _points(colonnes, lignes, x: str, y: str) -> tuple[list, list[float]]:
    ix, iy = _position(colonnes, x), _position(colonnes, y)
    points = [
        (ligne[ix], ligne[iy])
        for ligne in lignes
        if ligne[ix] is not None and ligne[iy] is not None
    ]
    if not points:
        raise GraphiqueImpossible("Aucune ligne à tracer : résultat vide ou NULL.")
    if not all(_est_nombre(v) for _, v in points):
        raise GraphiqueImpossible(f"La colonne y « {y} » doit être numérique.")
    abscisses = [p[0] for p in points]
    if len(set(abscisses)) < len(abscisses):
        raise GraphiqueImpossible(
            f"Plusieurs lignes ont la même valeur de « {x} » : regroupe-les (GROUP BY) "
            "ou filtre pour ne garder qu'une série."
        )
    return abscisses, [float(p[1]) for p in points]


def _barres(axes, x: list, y: list[float], nom_y: str) -> None:
    if len(x) > MAX_BARRES:
        raise GraphiqueImpossible(
            f"{len(x)} barres, illisible (maximum {MAX_BARRES}). Ajoute un LIMIT ou regroupe."
        )
    etiquettes = [_nombre(v) for v in y]
    if all(_est_nombre(v) or isinstance(v, date) for v in x):
        barres = axes.bar([str(v) for v in x], y, width=0.45, color=BLEU)
        axes.set_ylabel(nom_y)
        axes.yaxis.set_visible(False)  # chaque barre porte déjà sa valeur
    else:  # des noms se lisent à l'horizontale, sans pencher la tête
        barres = axes.barh([str(v) for v in x], y, height=0.6, color=BLEU)
        axes.invert_yaxis()  # première ligne du résultat en haut
        axes.xaxis.set_visible(False)
        axes.spines["bottom"].set_visible(False)
    axes.bar_label(barres, etiquettes, padding=4, color=ENCRE, fontsize=9)
    axes.margins(x=0.1 if axes.yaxis.get_visible() else 0.02)


def _ligne(axes, x: list, y: list[float], nom_y: str) -> None:
    if len(x) < 2:
        raise GraphiqueImpossible("Une ligne demande au moins 2 points.")
    if not (all(map(_est_nombre, x)) or all(isinstance(v, date) for v in x)):
        raise GraphiqueImpossible(
            "Une ligne demande un x numérique ou une date. Utilise type = « barres »."
        )
    x, y = zip(*sorted(zip(x, y, strict=True)), strict=True)
    axes.plot(x, y, color=BLEU, linewidth=2, marker="o" if len(x) <= 31 else None)
    axes.annotate(
        _nombre(y[-1]),
        (x[-1], y[-1]),
        xytext=(8, 0),
        textcoords="offset points",
        va="center",
        color=ENCRE,
    )
    if min(y) >= 0:
        axes.set_ylim(
            0, max(y) * 1.1 or 1
        )  # sans zéro, une petite variation impressionne
    if all(isinstance(v, int) for v in x):
        axes.xaxis.set_major_locator(MaxNLocator(integer=True))
        axes.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0f}"))
    axes.yaxis.set_major_formatter(FuncFormatter(_nombre))
    axes.grid(axis="y", color=GRILLE, linewidth=1)
    axes.margins(x=0.06)


TRACES = {"barres": _barres, "ligne": _ligne}


def tracer(
    colonnes: list[str],
    lignes: list[tuple],
    type_: str,
    x: str,
    y: str,
    titre: str,
    dossier: Path = DOSSIER_GRAPHIQUES,
) -> Path:
    abscisses, valeurs = _points(colonnes, lignes, x, y)
    hauteur = 4.5
    if type_ == "barres" and isinstance(abscisses[0], str):
        hauteur = max(3.0, 1.5 + 0.34 * len(abscisses))
    figure = Figure(figsize=(8, hauteur), dpi=150, layout="constrained")
    axes = figure.add_subplot()
    TRACES[type_](axes, abscisses, valeurs, y)

    axes.spines[["top", "right", "left"]].set_visible(False)
    axes.spines["bottom"].set_color(GRILLE)
    axes.tick_params(length=0, labelcolor=ENCRE_PALE)
    # parse_math : un « $ » dans un titre du modèle ne doit pas être lu comme une formule.
    figure.suptitle(
        fill(titre, 70), x=0.01, ha="left", color=ENCRE, weight="bold", parse_math=False
    )
    axes.set_title(
        f"{y} par {x}", loc="left", color=ENCRE_PALE, fontsize=9, parse_math=False
    )
    figure.supxlabel(SOURCE, x=0.01, ha="left", color=ENCRE_PALE, fontsize=8)

    # Le nom du fichier ne vient pas du modèle : aucun chemin à détourner.
    empreinte = hashlib.sha256(repr((type_, x, y, titre, lignes)).encode()).hexdigest()
    dossier.mkdir(parents=True, exist_ok=True)
    chemin = dossier / f"{empreinte[:12]}.png"
    figure.savefig(chemin)
    return chemin
