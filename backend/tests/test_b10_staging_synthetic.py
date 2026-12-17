"""M2 B10, staging plan gap 7: invented, labeled records for the staging search store, and nowhere else.

Real local Qdrant (in memory) and deterministic test embeddings, as ``test_specs_v2``.
"""
from __future__ import annotations

import pytest
from qdrant_client import QdrantClient, models

import migrate_v2
import staging_synthetic as synthetic
from qdrant_v2 import ACTIVE_ALIAS, LEGACY_COLLECTION, all_points, configure, upsert_records
from spec_retrieval import SpecificationRefusal, lookup
from tests.test_specs_v2 import Embeddings, extracted, reviewed

COLLECTION = "carvis_specs_v2_staging"

pytestmark = pytest.mark.filterwarnings("ignore:Payload indexes have no effect")


@pytest.fixture
def client():
    db = QdrantClient(":memory:")
    try:
        yield db
    finally:
        db.close()


def load(client, collection=COLLECTION) -> dict:
    return synthetic.load(client, Embeddings(), collection, require_indexes=False)


def payloads(client, collection=COLLECTION) -> list[dict]:
    return [p.payload for p in all_points(client, collection)]


def test_the_records_are_invented_labeled_and_for_the_staging_shop_only(client):
    report = load(client)
    assert report["passed"] and report["verified"] == report["points"] == 2
    assert [c["name"] for c in report["cases"]] == ["oil and filter", "oil only", "another car", "not on file"]
    for payload in payloads(client):
        assert payload["parser_version"] == synthetic.SYNTHETIC_PARSER and synthetic.is_synthetic(payload)
        assert payload["shop_id"] == "shop_staging_synthetic" and payload["verified_by"].startswith("synthetic")
        assert "INVENTED" in payload["source_excerpt"] or "INVENTED" in (payload["source_section"] or "")
        assert (payload["year"], payload["make"], payload["model"]) == ("2030", "carvis", "testbed")


def test_call_3_hears_the_invented_values_and_nothing_for_another_car_or_shop(client):
    load(client)
    ask = lambda query, **change: lookup(client, Embeddings(), COLLECTION, query,  # noqa: E731
                                         synthetic.VEHICLE.model_copy(update=change))
    assert ask("engine oil capacity with filter").answer.endswith("engine oil (oil and filter): 7.7 liters.")
    assert ask("engine oil capacity without filter").records[0].numeric_value == "7.3"
    for change in ({"year": "2029"}, {"make": "subaru"}, {"shop_id": "shop_pilot"}):
        with pytest.raises(SpecificationRefusal):
            ask("engine oil capacity with filter", **change)


def test_loading_twice_changes_nothing(client):
    load(client)
    first = sorted(map(str, payloads(client)))
    load(client)
    assert sorted(map(str, payloads(client))) == first


@pytest.mark.parametrize("collection", ["carvis_specs_v2", "carvis_specs_v2_test", LEGACY_COLLECTION, ACTIVE_ALIAS,
                                        "staging", "carvis_specs_v2_stagin"])
def test_no_other_collection_receives_them(client, collection):
    with pytest.raises(ValueError):
        load(client, collection)
    assert not client.collection_exists(collection)


def test_not_a_collection_behind_an_alias(client):
    configure(client, COLLECTION)
    client.update_collection_aliases(change_aliases_operations=[models.CreateAliasOperation(
        create_alias=models.CreateAlias(alias_name=ACTIVE_ALIAS, collection_name=COLLECTION))])
    with pytest.raises(ValueError):
        load(client)
    assert payloads(client) == []


def test_never_mixed_with_reviewed_evidence(client):
    configure(client, COLLECTION)
    upsert_records(client, Embeddings(), [reviewed(r) for r in extracted()], COLLECTION)
    before = sorted(map(str, payloads(client)))
    with pytest.raises(ValueError, match="not synthetic"):
        load(client)
    assert sorted(map(str, payloads(client))) == before


def test_a_collection_with_synthetic_records_can_never_be_activated(client):
    """Not by the staging loader's collection, and not by one where a synthetic record was copied among real ones."""
    report = load(client)
    assert report["passed"]
    with pytest.raises(ValueError, match="synthetic"):
        migrate_v2.activate(client, Embeddings(), COLLECTION, synthetic.acceptance_suite(), expected_previous=None)
    mixed = "carvis_specs_v2_mixed"
    configure(client, mixed)
    upsert_records(client, Embeddings(), [*synthetic.records(), *(reviewed(r) for r in extracted())], mixed)
    with pytest.raises(ValueError, match="synthetic"):
        migrate_v2.activate(client, Embeddings(), mixed, [], expected_previous=None)
    assert client.get_aliases().aliases == []
