"""Les outils, testés sans modèle ni réseau, cas d'erreur compris."""

import json
from datetime import date
from pathlib import Path

import duckdb
import pytest
import yaml

from datapilot import documentation, schema
from datapilot.catalogue import charger
from datapilot.config import CHEMIN_CATALOGUE, CHEMIN_GOLDEN, RACINE
from datapilot.entrepot import connexion
from datapilot.golden import lire
from datapilot.graphiques import GraphiqueImpossible, tracer
from datapilot.outils import MAX_CELLULE, Outils

GOLDEN = lire(CHEMIN_GOLDEN)
DOCS = yaml.safe_load((RACINE / "eval" / "golden_docs.yaml").read_text("utf-8"))


@pytest.fixture(scope="module")
def entrepot(tmp_path_factory) -> Path:
    """Mini-entrepôt aux colonnes du catalogue : les conseils y sont testés en CI."""
    chemin = tmp_path_factory.mktemp("outils") / "agent.duckdb"
    cat = charger()
    with duckdb.connect(str(chemin)) as con:
        con.execute("CREATE SCHEMA gold")
        for table in cat.tables:
            colonnes = ", ".join(
                f'"{c}" {d["type"]}' for c, d in cat.colonnes(table).items()
            )
            con.execute(f"CREATE TABLE gold.{table} ({colonnes})")
        con.execute(
            "INSERT INTO gold.fact_accidents (num_acc, annee, nb_tues) "
            "SELECT range, 2019 + range % 7, range % 3 FROM range(120)"
        )
    return chemin


@pytest.fixture
def outils(entrepot, tmp_path):
    with connexion(entrepot) as con:
        yield Outils(con, tmp_path / "graphiques", delai_s=1)


# --- search_schema


def test_schema_donne_toutes_les_tables_attendues():
    rates = [
        q["id"]
        for q in GOLDEN
        if set(q["tables_attendues"]) - set(schema.tables_utiles(q["question"]))
    ]
    assert not rates


def test_schema_est_nettement_plus_court_que_le_catalogue():
    tailles = [len(schema.search_schema(q["question"])) for q in GOLDEN]
    catalogue = len(CHEMIN_CATALOGUE.read_text("utf-8"))
    assert sum(tailles) / len(tailles) < 0.55 * catalogue


def test_schema_contient_codes_jointures_et_tables_ecartees(outils):
    texte = outils.appeler("search_schema", {"question": "tués sur autoroute"}).texte
    assert "1 = Autoroute" in texte
    assert "fact_accidents.route_key = dim_route.route_key" in texte
    for table in charger().tables:  # une table écartée reste au moins citée
        assert table in texte


# --- run_sql


def test_sql_affiche_50_lignes_et_le_total(outils):
    retour = outils.appeler("run_sql", {"sql": "SELECT num_acc FROM fact_accidents"})
    assert retour.ok
    assert retour.texte.startswith("120 ligne(s)")
    assert len(retour.texte.splitlines()) == 2 + 50
    assert len(retour.resultat.lignes) == 120  # l'évaluation, elle, voit tout


def test_sql_signale_un_resultat_tronque(outils):
    sql = "SELECT a.num_acc FROM fact_accidents a CROSS JOIN fact_accidents b"
    assert outils.appeler("run_sql", {"sql": sql}).texte.startswith("plus de 1000")


def test_sql_raccourcit_une_cellule_enorme(outils):
    texte = outils.appeler("run_sql", {"sql": "SELECT repeat('a', 100000)"}).texte
    assert len(texte) < MAX_CELLULE + 100


@pytest.mark.parametrize(
    ("sql", "attendu"),
    [
        # Les trois premières viennent des erreurs réelles de la baseline.
        (
            "SELECT count(*) FROM fact_accidents WHERE type_collision = 'Sans collision'",
            "Jointure : dim_conditions.cond_key = fact_accidents.cond_key",
        ),
        (
            "SELECT d.annee FROM fact_accidents f GROUP BY d.annee",
            "« d » est utilisé mais n'apparaît ni dans FROM",
        ),
        (
            "SELECT d.trimestre_libelle FROM dim_date d",
            "colonnes proches : dim_date.trimestre",
        ),
        ("SELECT zzzzzz FROM dim_date", "appelle search_schema"),
        ("DROP TABLE dim_date", "Seules les requêtes de lecture"),
        ("SELECT * FROM accidents", "Tables disponibles"),
        ("SELECT count(*) FROM range(1000000000000)", "interrompue après 1 s"),
    ],
)
def test_sql_erreur_utile(outils, sql, attendu):
    retour = outils.appeler("run_sql", {"sql": sql})
    assert not retour.ok
    assert retour.texte.startswith("ERREUR")
    assert attendu in retour.texte


@pytest.mark.parametrize(
    ("condition", "alerte"),
    [
        ("meteo = 'Pluie'", True),
        ("'Pluie' = meteo", True),
        ("meteo IN ('Pluie légère', 'Averse')", True),
        ("meteo = 'Pluie légère'", False),
        ("meteo = 'Non renseigné'", False),
        ("cond_key = 3", False),
    ],
)
def test_sql_signale_une_valeur_inexistante(outils, condition, alerte):
    sql = f"SELECT count(*) FROM dim_conditions WHERE {condition}"
    texte = outils.appeler("run_sql", {"sql": sql}).texte
    assert ("ATTENTION" in texte) == alerte
    assert not alerte or "Pluie légère" in texte.split("ATTENTION")[1]


# --- make_chart

SQL_ANNEES = "SELECT annee, sum(nb_tues) AS tues FROM fact_accidents GROUP BY annee"
GRAPHIQUE = {
    "sql": SQL_ANNEES,
    "type": "ligne",
    "x": "annee",
    "y": "tues",
    "titre": "Tués, un $ et un _ dans le titre",
}


@pytest.mark.parametrize("type_", ["ligne", "barres"])
def test_graphique_cree_un_png(outils, type_):
    retour = outils.appeler("make_chart", GRAPHIQUE | {"type": type_})
    assert retour.ok, retour.texte
    assert retour.fichier.read_bytes().startswith(b"\x89PNG")
    assert retour.fichier.parent == outils.dossier


def test_graphique_accepte_des_dates_et_des_noms(tmp_path):
    jours = [(date(2024, 1, j), j) for j in range(1, 5)]
    tracer(["j", "n"], jours, "ligne", "j", "n", "t", tmp_path)
    tracer(["j", "n"], [("Nord", 1), ("Var", 0)], "barres", "j", "n", "t", tmp_path)


@pytest.mark.parametrize(
    ("changement", "attendu"),
    [
        ({"y": "morts"}, "Colonnes : annee, tues"),
        ({"sql": SQL_ANNEES + " HAVING annee > 2030"}, "Aucune ligne"),
        ({"sql": "SELECT annee, nb_tues AS tues FROM fact_accidents"}, "GROUP BY"),
        ({"sql": "SELECT num_acc AS annee, 1 AS tues FROM fact_accidents"}, "120"),
        ({"type": "camembert"}, "type"),
        ({"sql": "SELECT 'a' AS annee, 'b' AS tues"}, "numérique"),
        ({"sql": "DROP TABLE dim_date"}, "lecture"),
    ],
)
def test_graphique_erreur_utile(outils, changement, attendu):
    retour = outils.appeler("make_chart", {**GRAPHIQUE, "type": "barres"} | changement)
    assert not retour.ok
    assert attendu in retour.texte
    assert not outils.dossier.exists()


def test_ligne_refuse_des_categories(tmp_path):
    with pytest.raises(GraphiqueImpossible, match="barres"):
        tracer(["a", "b"], [("Nord", 1), ("Var", 2)], "ligne", "a", "b", "t", tmp_path)


# --- search_docs


@pytest.mark.parametrize("q", DOCS, ids=lambda q: q["question"][:40])
def test_docs_trouve_la_bonne_page(q):
    assert q["page"] in [p.page for p in documentation.chercher(q["question"])]


def test_docs_cite_la_page_et_avoue_l_absence(outils):
    trouve = outils.appeler("search_docs", {"question": "codes de catv"}).texte
    assert ".pdf, p. 8]" in trouve
    rien = outils.appeler("search_docs", {"question": "recette tiramisu"}).texte
    assert rien.startswith("Aucun passage")


# --- appels mal formés


@pytest.mark.parametrize(
    ("nom", "arguments", "attendu"),
    [
        ("rm_rf", "{}", "Outils : search_schema, run_sql"),
        ("run_sql", "{pas du json", "JSON attendu"),
        ("run_sql", "[1]", "Arguments incorrects"),
        ("run_sql", "{}", "sql : "),
        ("run_sql", {"sql": "SELECT 1", "base": "x"}, "base : "),
        ("run_sql", {"sql": "  "}, "sql : "),
    ],
)
def test_appel_mal_forme(outils, nom, arguments, attendu):
    retour = outils.appeler(nom, arguments)
    assert not retour.ok
    assert attendu in retour.texte


def test_arguments_en_json_ou_deja_decodes(outils):
    arguments = {"sql": "SELECT 1 AS un"}
    for forme in (arguments, json.dumps(arguments)):
        assert outils.appeler("run_sql", forme).resultat.lignes == [(1,)]


def test_schemas_des_outils(outils):
    schemas = {s["function"]["name"]: s["function"] for s in outils.schemas}
    assert set(schemas) == {"search_schema", "run_sql", "make_chart", "search_docs"}
    assert schemas["run_sql"]["parameters"]["required"] == ["sql"]
    types = schemas["make_chart"]["parameters"]["properties"]["type"]
    assert types["enum"] == ["barres", "ligne"]
