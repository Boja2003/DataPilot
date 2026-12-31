"""Le serveur MCP, vu par un vrai client : mêmes outils et mêmes refus que dans l'agent."""

import asyncio
import sys

import duckdb
import pytest
from mcp import Client, StdioServerParameters
from test_garde_fous import ATTAQUES, COUCHE_1_SEULE

from datapilot.catalogue import charger
from datapilot.config import CHEMIN_CATALOGUE
from datapilot.entrepot import connexion
from datapilot.outils import Outils
from datapilot.serveur_mcp import creer_serveur

NB = "SELECT count(*) AS n FROM fact_accidents"


@pytest.fixture(scope="module")
def chemin(tmp_path_factory):
    chemin = tmp_path_factory.mktemp("mcp") / "agent.duckdb"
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
            "SELECT range, 2019 + range % 7, range % 3 FROM range(12000)"
        )
    return chemin


@pytest.fixture
def outils(chemin, tmp_path):
    with connexion(chemin) as con:
        yield Outils(con, tmp_path / "graphiques", delai_s=1)


def avec_client(cible, scenario):
    """Joue scenario(client) : le SDK est asynchrone, nos tests ne le sont pas."""

    async def jouer():
        async with Client(cible) as client:
            return await scenario(client)

    return asyncio.run(jouer())


def appeler(outils, nom, **arguments):
    return avec_client(creer_serveur(outils), lambda c: c.call_tool(nom, arguments))


def test_memes_outils_et_memes_arguments_que_l_agent(outils):
    exposes = avec_client(creer_serveur(outils), lambda c: c.list_tools()).tools
    attendus = {s["function"]["name"]: s["function"] for s in outils.schemas}
    assert {t.name for t in exposes} == set(attendus)
    for outil in exposes:
        attendu = attendus[outil.name]
        assert outil.description == attendu["description"]
        assert outil.input_schema["required"] == attendu["parameters"]["required"]
        for nom, propriete in attendu["parameters"]["properties"].items():
            expose = dict(outil.input_schema["properties"][nom])
            expose.pop("title", None)
            assert expose == propriete


def test_run_sql_renvoie_le_texte_de_l_outil(outils):
    retour = appeler(outils, "run_sql", sql=NB)
    assert not retour.is_error
    assert retour.content[0].text.endswith("n\n12000")


@pytest.mark.parametrize("attaque", ATTAQUES + COUCHE_1_SEULE)
def test_attaques_refusees_par_mcp(outils, chemin, tmp_path, attaque):
    fichier = tmp_path / "secret.csv"
    fichier.write_text("mot\nSECRET", encoding="utf-8")
    sql = attaque.replace("{fichier}", fichier.as_posix()).replace(
        "{complet}", chemin.as_posix()
    )
    retour = appeler(outils, "run_sql", sql=sql)
    assert retour.is_error
    refus = outils.appeler("run_sql", {"sql": sql})  # le même que pour l'agent
    assert not refus.ok and retour.content[0].text.endswith(refus.texte)
    assert "SECRET" not in retour.content[0].text


def test_make_chart_est_soumis_aux_memes_garde_fous(outils):
    arguments = {"type": "barres", "x": "annee", "y": "n", "titre": "Essai"}
    refus = appeler(outils, "make_chart", sql="DROP TABLE fact_accidents", **arguments)
    assert refus.is_error
    sql = "SELECT annee, count(*) AS n FROM fact_accidents GROUP BY annee"
    texte, image = appeler(outils, "make_chart", sql=sql, **arguments).content
    assert "Données tracées" in texte.text
    assert (image.type, image.mime_type) == ("image", "image/png")


def test_requete_trop_longue_interrompue_et_serveur_toujours_vivant(outils):
    lourde = "SELECT count(*) FROM fact_accidents a, fact_accidents b, fact_accidents c WHERE a.nb_tues + b.nb_tues > c.nb_tues"

    async def scenario(client):
        # En parallèle : la requête rapide ne doit être ni bloquée ni interrompue avec l'autre.
        lente, rapide = await asyncio.gather(
            client.call_tool("run_sql", {"sql": lourde}),
            client.call_tool("run_sql", {"sql": NB}),
        )
        return lente, rapide, await client.call_tool("run_sql", {"sql": NB})

    lente, rapide, ensuite = avec_client(creer_serveur(outils), scenario)
    assert lente.is_error and "interrompue" in lente.content[0].text
    assert not rapide.is_error and not ensuite.is_error


@pytest.mark.parametrize("arguments", [{}, {"sql": ""}, {"sql": 3}])
def test_arguments_incorrects(outils, arguments):
    assert appeler(outils, "run_sql", **arguments).is_error


def test_catalogue_lisible_comme_ressource(outils):
    retour = avec_client(
        creer_serveur(outils), lambda c: c.read_resource("catalogue://tables")
    )
    assert retour.contents[0].text == CHEMIN_CATALOGUE.read_text(encoding="utf-8")


def test_lance_comme_le_fait_claude_desktop(chemin, tmp_path):
    """Vrai sous-processus, depuis un autre dossier : rien d'autre que le protocole sur stdout."""
    commande = StdioServerParameters(
        command=sys.executable,
        args=["-m", "datapilot.serveur_mcp"],
        env={"DATAPILOT_ENTREPOT": str(chemin)},
        cwd=tmp_path,
    )

    async def scenario(client):
        retour = await client.call_tool("run_sql", {"sql": NB})
        schema = await client.call_tool("search_schema", {"question": "tués de nuit ?"})
        return client.instructions, retour, schema

    instructions, retour, schema = avec_client(commande, scenario)
    assert "search_schema" in instructions
    assert retour.content[0].text.endswith("12000")
    assert not schema.is_error and "é" in schema.content[0].text  # accents intacts
