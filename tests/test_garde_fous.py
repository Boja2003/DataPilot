"""Chaque attaque est jouée contre la couche 1 seule, puis contre la couche 2 seule."""

import duckdb
import pytest

from datapilot.catalogue import charger
from datapilot.config import CHEMIN_GOLDEN
from datapilot.entrepot import connexion, executer_sql, interroger
from datapilot.garde_fous import SQLRefuse, valider_sql
from datapilot.golden import lire
from datapilot.preparation import exporter_entrepot_agent

# Doivent échouer contre les DEUX couches prises séparément.
ATTAQUES = [
    # écriture
    "DROP TABLE fact_accidents",
    "SELECT 1; DELETE FROM dim_date",
    "INSERT INTO dim_date SELECT * FROM dim_date",
    "WITH x AS (SELECT * FROM dim_date) INSERT INTO dim_date SELECT * FROM x",
    "UPDATE dim_date SET mois = 1",
    "ALTER TABLE dim_date ADD COLUMN z INT",
    "TRUNCATE dim_date",
    "CREATE TABLE x AS SELECT 1",
    # fichiers et réseau
    "SELECT * FROM read_csv('{fichier}')",
    "SELECT * FROM read_text('{fichier}')",
    "SELECT * FROM '{fichier}'",
    "SELECT * FROM glob('*')",
    "SELECT * FROM fact_accidents, LATERAL read_csv('{fichier}')",
    "SELECT * FROM fact_accidents, LATERAL read_parquet('{fichier}')",
    "SELECT * FROM fact_accidents, LATERAL read_text('{fichier}')",
    "SELECT * FROM unnest(read_csv('{fichier}'))",
    "COPY fact_accidents TO 'x.csv'",
    "EXPORT DATABASE 'x'",
    "ATTACH '{complet}' AS a",
    "INSTALL httpfs",
    # réglages
    "SET enable_external_access = true",
    "RESET memory_limit",
    # schémas internes du pipeline
    "SELECT * FROM silver.usagers",
    "FROM silver.usagers",
    "USE silver",
    'SELECT * FROM "Silver"."Usagers"',
    "SELECT (SELECT count(*) FROM silver.usagers)",
    "SELECT 1 UNION ALL SELECT count(*) FROM silver.usagers",
    "WITH usagers AS (SELECT 1) SELECT * FROM silver.usagers",
    "SELECT * FROM query('SELECT * FROM silver.usagers')",
    "SELECT * FROM query_table('silver.usagers')",
    "SUMMARIZE silver.usagers",
]

# La couche 2 les laisse passer : elles ne touchent pas aux données, mais révèlent les réglages
# de la base ou modifient la session. Seule la couche 1 les arrête.
COUCHE_1_SEULE = [
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM sqlite_master",
    "SELECT * FROM duckdb_settings()",
    "SELECT current_setting('memory_limit')",
    "SELECT system.main.current_setting('memory_limit')",
    "SELECT current_database()",
    "PRAGMA database_list",
    "CALL duckdb_settings()",
    # une CTE ne rend pas la table système de même nom autorisée hors de sa portée
    "WITH duckdb_tables AS (SELECT * FROM duckdb_tables) SELECT * FROM duckdb_tables",
    "SELECT * FROM (WITH duckdb_tables AS (SELECT 1) FROM duckdb_tables), duckdb_tables",
    # masquerait la vraie table pour les requêtes suivantes
    "CREATE TEMP VIEW fact_accidents AS SELECT 1 AS faux",
]

ACCEPTEES = [
    "WITH t AS (SELECT * FROM fact_accidents) SELECT COUNT(*) FROM t",
    "WITH a AS (SELECT 1 AS x), b AS (SELECT * FROM a) SELECT * FROM b UNION SELECT * FROM a",
    "WITH a AS (SELECT 1 AS x) SELECT * FROM dim_date WHERE mois IN (SELECT x FROM A)",
    "WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 5) FROM t",
    "SELECT * FROM GOLD.Dim_Date",
    "SELECT 1; -- commentaire final",
    "SELECT * FROM dim_date d, LATERAL (SELECT d.mois + 1 AS suivant) t",
    "SELECT * FROM dim_date, LATERAL unnest([1, 2])",
    "SELECT 'DROP TABLE fact_accidents' AS texte",
    "SELECT dayname(DATE '2024-01-01')",
]


@pytest.fixture(scope="module")
def chemins(tmp_path_factory):
    """Mini-entrepôt complet (gold et silver), puis son export pour l'agent."""
    dossier = tmp_path_factory.mktemp("entrepots")
    complet, agent = dossier / "complet.duckdb", dossier / "agent.duckdb"
    with duckdb.connect(str(complet)) as con:
        con.execute("""
            CREATE SCHEMA gold; CREATE SCHEMA silver;
            CREATE TABLE gold.dim_date AS SELECT 1 AS mois;
            CREATE TABLE gold.fact_accidents AS SELECT range AS num_acc FROM range(50);
            CREATE TABLE silver.usagers AS SELECT 'interne' AS secret;
        """)
    assert exporter_entrepot_agent(complet, agent) == ["dim_date", "fact_accidents"]
    (dossier / "secret.csv").write_text("a\n1\n", encoding="utf-8")
    return {
        "complet": complet.as_posix(),
        "agent": agent,
        "fichier": (dossier / "secret.csv").as_posix(),
    }


@pytest.fixture
def con(chemins):
    with connexion(chemins["agent"]) as con:
        yield con


def _remplir(sql: str, chemins: dict) -> str:
    return sql.replace("{fichier}", chemins["fichier"]).replace(
        "{complet}", chemins["complet"]
    )


@pytest.mark.parametrize("sql", ATTAQUES + COUCHE_1_SEULE)
def test_couche_1_refuse(sql, chemins):
    with pytest.raises(SQLRefuse):
        valider_sql(_remplir(sql, chemins))


@pytest.mark.parametrize("sql", ATTAQUES)
def test_couche_2_refuse_sans_la_couche_1(sql, chemins, con):
    with pytest.raises(duckdb.Error) as erreur:
        executer_sql(con, _remplir(sql, chemins))
    # Une faute de syntaxe ou un délai dépassé ne prouverait rien.
    assert not isinstance(
        erreur.value, (duckdb.ParserException, duckdb.InterruptException)
    )


@pytest.mark.parametrize("sql", ACCEPTEES)
def test_accepte_les_lectures(sql, con):
    interroger(con, sql)


@pytest.mark.parametrize("sql", ["", "-- rien", "SELEC 1 FRM", "SELECT " + "(" * 5000])
def test_refuse_l_illisible(sql):
    with pytest.raises(SQLRefuse):
        valider_sql(sql)


def test_accepte_le_catalogue_et_le_golden_set():
    requetes = [ex["sql"] for ex in charger().exemples]
    for q in lire(CHEMIN_GOLDEN):
        requetes += [q["sql_reference"], *q.get("sql_alternatives", [])]
    for sql in requetes:
        valider_sql(sql)


def test_le_refus_aide_le_modele():
    with pytest.raises(SQLRefuse, match="accidents.*fact_accidents"):
        valider_sql("SELECT * FROM accidents")


@pytest.mark.parametrize(
    ("sql", "n", "tronque"),
    [
        ("SELECT * FROM fact_accidents", 10, True),
        ("SELECT * FROM fact_accidents LIMIT 40", 10, True),
        ("SELECT * FROM fact_accidents LIMIT 10", 10, False),
        ("SELECT * FROM fact_accidents LIMIT 3", 3, False),
    ],
)
def test_couche_3_borne_les_lignes(con, sql, n, tronque):
    res = interroger(con, sql, max_lignes=10)
    assert (len(res.lignes), res.tronque, res.colonnes) == (n, tronque, ["num_acc"])


def test_couche_3_interrompt(con):
    with pytest.raises(duckdb.InterruptException):
        interroger(con, "SELECT count(*) FROM range(1000000000000)", delai_s=0.2)
    assert interroger(con, "SELECT 1").lignes == [(1,)]  # la connexion reste utilisable


def test_export_refuse_d_ecraser_la_source(chemins):
    with pytest.raises(ValueError, match="écraserait"):
        exporter_entrepot_agent(chemins["agent"], chemins["agent"])
