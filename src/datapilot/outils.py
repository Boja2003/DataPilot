"""Les quatre outils que le modèle peut appeler.

Chaque outil a un modèle Pydantic pour ses arguments. Il sert deux fois : à produire le schéma
JSON envoyé au modèle, et à vérifier ce que le modèle renvoie. Les deux ne peuvent pas diverger.

Outils.appeler ne lève jamais d'exception pour une erreur du modèle : il la renvoie en texte,
avec un conseil, pour que la boucle de l'agent (étape 1.6) continue.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import duckdb
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from datapilot.aide_sql import conseil_erreur, conseils_valeurs
from datapilot.catalogue import charger
from datapilot.config import (
    CARACTERES_RESULTAT,
    DELAI_SQL_S,
    DOSSIER_GRAPHIQUES,
    LIGNES_POUR_LE_MODELE,
    MAX_LIGNES,
)
from datapilot.documentation import search_docs
from datapilot.entrepot import Resultat, interroger
from datapilot.garde_fous import SQLRefuse
from datapilot.graphiques import GraphiqueImpossible, tracer
from datapilot.schema import search_schema

MAX_CELLULE = 200  # caractères


@dataclass(frozen=True)
class Retour:
    texte: str  # ce que lit le modèle
    ok: bool = True
    resultat: Resultat | None = None  # pour le code : évaluation, interface
    fichier: Path | None = None


class _Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ArgsSchema(_Arguments):
    question: str = Field(min_length=1, description="La question de l'utilisateur")


class ArgsDocs(_Arguments):
    question: str = Field(min_length=1, description="Ce qu'il faut trouver")


class ArgsSQL(_Arguments):
    sql: str = Field(min_length=1, description="Requête SELECT DuckDB complète")


class ArgsGraphique(_Arguments):
    sql: str = Field(
        min_length=1, description="Requête SELECT : une ligne par point du graphique"
    )
    type: Literal["barres", "ligne"] = Field(
        description="barres pour comparer des catégories, ligne pour une évolution"
    )
    x: str = Field(description="Colonne du résultat placée en abscisse")
    y: str = Field(description="Colonne numérique du résultat")
    titre: str = Field(
        min_length=1, max_length=200, description="Titre lu par l'utilisateur"
    )


def _cellule(valeur) -> str:
    if valeur is None:
        return "NULL"
    texte = str(valeur).replace("\n", " ").replace("|", "/")
    return texte if len(texte) <= MAX_CELLULE else texte[:MAX_CELLULE] + "..."


def formater(res: Resultat) -> str:
    """Tableau compact : bien moins de tokens que du JSON, qui répète les noms de colonnes."""
    n = len(res.lignes)
    total = f"plus de {n} lignes" if res.tronque else f"{n} ligne(s)"
    entete = f"{total}, {res.duree_s} s"
    if n > LIGNES_POUR_LE_MODELE:
        entete += (
            f". Seules les {LIGNES_POUR_LE_MODELE} premières sont affichées : "
            "agrège ou filtre pour voir le reste"
        )
    lignes = [" | ".join(res.colonnes)]
    lignes += [
        " | ".join(map(_cellule, ligne)) for ligne in res.lignes[:LIGNES_POUR_LE_MODELE]
    ]
    tableau = "\n".join(lignes)
    if len(tableau) > CARACTERES_RESULTAT:
        tableau = tableau[:CARACTERES_RESULTAT].rsplit("\n", 1)[0]
        entete += ". Affichage coupé : sélectionne moins de colonnes"
    return f"{entete}\n{tableau}"


class Outils:
    def __init__(
        self,
        con: duckdb.DuckDBPyConnection,
        dossier_graphiques: Path = DOSSIER_GRAPHIQUES,
        delai_s: float = DELAI_SQL_S,
    ):
        self.con, self.dossier, self.delai_s = con, dossier_graphiques, delai_s
        self.cat = charger()
        self.registre: dict[str, tuple[type[_Arguments], str, Callable]] = {
            "search_schema": (
                ArgsSchema,
                (
                    "Donne les tables, colonnes, codes, jointures et pièges utiles à une "
                    "question. À appeler avant d'écrire du SQL."
                ),
                lambda a: Retour(search_schema(a.question)),
            ),
            "run_sql": (
                ArgsSQL,
                (
                    "Exécute UNE requête SELECT DuckDB sur l'entrepôt des accidents de la route "
                    "et renvoie le résultat. En cas d'erreur, corrige la requête et rappelle."
                ),
                self._run_sql,
            ),
            "make_chart": (
                ArgsGraphique,
                (
                    "Produit un graphique (PNG) à partir d'une requête SELECT. À utiliser "
                    "seulement si l'utilisateur demande un graphique."
                ),
                self._make_chart,
            ),
            "search_docs": (
                ArgsDocs,
                (
                    "Cherche dans la notice officielle des données BAAC (définitions, méthode, "
                    "sens d'une variable). Ne contient aucun chiffre d'accidents."
                ),
                lambda a: Retour(search_docs(a.question)),
            ),
        }

    @property
    def schemas(self) -> list[dict]:
        """Description des outils au format attendu par Mistral et par Ollama."""
        return [
            {
                "type": "function",
                "function": {
                    "name": nom,
                    "description": description,
                    "parameters": _schema_json(modele),
                },
            }
            for nom, (modele, description, _) in self.registre.items()
        ]

    def appeler(self, nom: str, arguments: str | dict) -> Retour:
        """Exécute un appel demandé par le modèle (arguments en JSON ou déjà décodés)."""
        if nom not in self.registre:
            noms = ", ".join(self.registre)
            return _echec(f"Outil inconnu « {nom} ». Outils : {noms}.")
        modele, _, executer = self.registre[nom]
        try:
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
            args = modele.model_validate(arguments)
        except json.JSONDecodeError as e:
            return _echec(f"Arguments illisibles, JSON attendu : {e}")
        except ValidationError as e:
            details = " ; ".join(
                f"{'.'.join(map(str, x['loc'])) or 'arguments'} : {x['msg']}"
                for x in e.errors()
            )
            return _echec(f"Arguments incorrects pour {nom} : {details}")
        try:
            return executer(args)
        except (SQLRefuse, GraphiqueImpossible) as e:
            return _echec(str(e))
        except duckdb.InterruptException:
            return _echec(
                f"Requête interrompue après {self.delai_s:g} s. Vérifie les conditions de "
                "jointure, filtre par année ou agrège plus tôt."
            )
        except duckdb.Error as e:
            # La fin du message (LINE 1: ...) ne fait que recopier le SQL.
            message = str(e).split("\n\nLINE")[0].strip()
            if conseil := conseil_erreur(self.cat, args.sql, str(e)):
                # Nos conseils remplacent les « Candidate bindings » de DuckDB, trompeurs.
                message = f"{message.splitlines()[0]}\nConseil : {conseil}"
            return _echec(message)

    def _run_sql(self, args: ArgsSQL) -> Retour:
        res = interroger(self.con, args.sql, self.delai_s, MAX_LIGNES)
        texte = formater(res)
        for conseil in conseils_valeurs(self.cat, res.sql):
            texte += f"\nATTENTION : {conseil}"
        return Retour(texte, resultat=res)

    def _make_chart(self, args: ArgsGraphique) -> Retour:
        res = interroger(self.con, args.sql, self.delai_s, MAX_LIGNES)
        if res.tronque:
            raise GraphiqueImpossible(
                f"Plus de {MAX_LIGNES} lignes : agrège avant de tracer."
            )
        chemin = tracer(
            res.colonnes,
            res.lignes,
            args.type,
            args.x,
            args.y,
            args.titre,
            self.dossier,
        )
        texte = (
            f"Graphique enregistré : {chemin.name}\nDonnées tracées : {formater(res)}"
        )
        return Retour(texte, resultat=res, fichier=chemin)


def _echec(message: str) -> Retour:
    return Retour(f"ERREUR : {message}", ok=False)


def _schema_json(modele: type[_Arguments]) -> dict:
    schema = modele.model_json_schema()
    schema.pop("title", None)
    for propriete in schema["properties"].values():
        propriete.pop("title", None)  # bruit : répète le nom de l'argument
    return schema
