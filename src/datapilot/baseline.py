"""Baseline (étape 1.3) : UN appel au modèle, sans outil ni seconde chance.

Le modèle reçoit tout le catalogue et la question, et renvoie un SQL. C'est le score que
l'agent devra battre pour justifier sa complexité.

    uv run python -m datapilot.baseline --limite 3    # essai, avec Ollama
    uv run python -m datapilot.baseline               # les 72 questions
    uv run --env-file .env python -m datapilot.baseline --fournisseur mistral
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from datapilot.config import (
    CHEMIN_CATALOGUE,
    CHEMIN_ENTREPOT,
    CHEMIN_GOLDEN,
    DOSSIER_RESULTATS,
    FOURNISSEUR,
    MODELES,
    RACINE,
)
from datapilot.entrepot import connexion
from datapilot.evaluation import (
    ERREUR_API,
    JUSTE,
    REPONSE_ILLISIBLE,
    Reponse,
    evaluer,
    resumer,
    tableau,
)
from datapilot.golden import lire
from datapilot.modeles import ArretEvaluation, Modele, PanneModele, creer_modele

CONSIGNES = """Tu es un analyste de données. Tu traduis une question en français en UNE requête
SELECT DuckDB sur l'entrepôt décrit par le catalogue ci-dessous.

Règles :
1. N'utilise que les tables et colonnes du catalogue, et respecte ses pièges.
2. Renvoie exactement les informations demandées : pas de colonne supplémentaire.
3. Si la question demande un libellé (département, région, météo...), renvoie le nom, pas le code.
4. Si la question est ambiguë, choisis une interprétation raisonnable et énonce-la.

Réponds par un objet JSON et rien d'autre :
{"sql": "la requête", "interpretation": "l'interprétation choisie, ou une chaîne vide si la question est claire"}

CATALOGUE
"""


SCHEMA_REPONSE = {
    "type": "object",
    "properties": {"sql": {"type": "string"}, "interpretation": {"type": "string"}},
    "required": ["sql", "interpretation"],
}


def consignes(chemin: Path = CHEMIN_CATALOGUE) -> str:
    return CONSIGNES + chemin.read_text(encoding="utf-8")


def lire_reponse(contenu) -> Reponse:
    """Extrait le SQL du JSON renvoyé. Le modèle peut ne pas respecter le format demandé."""
    try:
        objet = json.loads(contenu)
        sql = objet["sql"].strip()
        interpretation = str(objet.get("interpretation") or "").strip()
    except (TypeError, ValueError, KeyError, AttributeError):
        return Reponse(erreur=REPONSE_ILLISIBLE, detail=str(contenu)[:500])
    if not sql:
        return Reponse(erreur=REPONSE_ILLISIBLE, detail="SQL vide")
    return Reponse(sql=sql, interpretation=interpretation)


class Baseline:
    def __init__(self, modele: Modele):
        self.modele, self.systeme = modele, consignes()

    def __call__(self, question: str) -> Reponse:
        try:
            texte = self.modele(self.systeme, question)
        except PanneModele as e:
            return Reponse(erreur=ERREUR_API, detail=str(e))
        rep = lire_reponse(texte.contenu)
        rep.modele = texte.modele
        rep.tokens_entree = texte.tokens_entree
        rep.tokens_sortie = texte.tokens_sortie
        return rep


def _empreinte(chemin: Path) -> str:
    texte = chemin.read_text(encoding="utf-8")  # insensible aux fins de ligne CRLF/LF
    return hashlib.sha256(texte.encode()).hexdigest()[:12]


def _commit() -> str:
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=RACINE, capture_output=True, text=True, check=False
        ).stdout.strip()

    return git("rev-parse", "--short", "HEAD") + (
        "+modifs" if git("status", "--porcelain") else ""
    )


def main(argv: list[str] | None = None) -> int:
    parseur = argparse.ArgumentParser(description="Évalue la baseline à un seul appel.")
    parseur.add_argument("--fournisseur", choices=MODELES, default=FOURNISSEUR)
    parseur.add_argument("--modele", help="défaut : celui du fournisseur")
    parseur.add_argument("--limite", type=int, help="n premières questions (essai)")
    parseur.add_argument("--pause", type=float, default=0, help="secondes entre appels")
    args = parseur.parse_args(argv)
    if not CHEMIN_ENTREPOT.exists():
        print(f"Entrepôt introuvable : {CHEMIN_ENTREPOT}")
        return 1

    questions = lire(CHEMIN_GOLDEN)[: args.limite]  # jamais golden_test.yaml ici

    def suivi(fiche: dict) -> None:
        print(
            f"{fiche['id']} niveau {fiche['niveau']} : {fiche['verdict']} "
            f"({fiche['latence_s']:.0f} s)",
            flush=True,
        )
        time.sleep(args.pause)  # hors de la latence mesurée

    try:
        modele = creer_modele(args.fournisseur, args.modele, SCHEMA_REPONSE)
        with connexion() as con:
            fiches = evaluer(questions, Baseline(modele), con, suivi)
    except ArretEvaluation as e:
        print(f"Évaluation arrêtée : {e}")
        return 1

    resume = resumer(fiches)
    maintenant = datetime.now()
    resultat = {
        "bras": "A_baseline",
        "date": maintenant.isoformat(timespec="seconds"),
        "fournisseur": args.fournisseur,
        "modele_demande": modele.nom,
        "modeles_servis": sorted({f["modele"] for f in fiches if f["modele"]}),
        "reglages": modele.reglages,
        "commit": _commit(),
        "catalogue": _empreinte(CHEMIN_CATALOGUE),
        "golden": _empreinte(CHEMIN_GOLDEN),
        "complet": args.limite is None and resume["pannes_api"] == 0,
        "resume": resume,
        "fiches": fiches,
    }
    DOSSIER_RESULTATS.mkdir(parents=True, exist_ok=True)
    nom = "baseline" if resultat["complet"] else "baseline_partiel"
    chemin = DOSSIER_RESULTATS / f"{maintenant:%Y%m%d-%H%M%S}_{nom}.json"
    chemin.write_text(
        json.dumps(resultat, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )

    for f in fiches:
        if f["verdict"] != JUSTE:
            print(f"\n{f['id']} [{f['verdict']}] {f['question']}\n{f['sql']}")
            print(f"  attendu : {f['attendu']}\n  obtenu  : {f.get('obtenu')}")
            if f["detail"]:
                print(f"  détail  : {f['detail'][:300]}")
    print(f"\n{tableau(resume)}\n\nVerdicts : {resume['verdicts']}")
    print(
        f"Latence p50 {resume['latence_p50_s']} s, p95 {resume['latence_p95_s']} s ; "
        f"tokens {resume['tokens_entree']} en entrée, {resume['tokens_sortie']} en sortie"
    )
    if resume["pannes_api"]:
        print(f"ATTENTION : {resume['pannes_api']} pannes d'API, exécution à refaire.")
    print(f"Résultats : {chemin}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
