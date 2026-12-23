import duckdb
import pytest

from datapilot.catalogue import charger, comparer_a_l_entrepot, valider_structure
from datapilot.config import CHEMIN_ENTREPOT


@pytest.fixture(scope="module")
def catalogue():
    return charger()


def test_catalogue_structure_coherente(catalogue):
    assert valider_structure(catalogue) == []


def test_catalogue_contient_exemples_et_pieges(catalogue):
    assert len(catalogue.exemples) >= 10
    assert len(catalogue.brut["pieges"]) >= 5


def test_validation_detecte_une_colonne_inventee(catalogue):
    """Le validateur doit attraper l'erreur qu'un LLM ferait (ici, une colonne inexistante)."""
    faux = {
        **catalogue.brut,
        "exemples": [
            {"question": "q", "sql": "SELECT departement FROM fact_accidents"}
        ],
    }
    erreurs = valider_structure(type(catalogue)(faux))
    assert any("departement" in e for e in erreurs)


@pytest.mark.skipif(not CHEMIN_ENTREPOT.exists(), reason="entrepôt absent (CI)")
def test_catalogue_conforme_a_l_entrepot(catalogue):
    with duckdb.connect(str(CHEMIN_ENTREPOT), read_only=True) as con:
        assert comparer_a_l_entrepot(catalogue, con) == []
