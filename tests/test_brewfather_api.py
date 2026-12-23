from copy import deepcopy

import httpx
import pytest

from app import services
from app.models import BasislijstVersion, IncomingDocument, Ingredient


def recipe_payload():
    return {
        "_id": "bf-1",
        "_versionNumber": "1",
        "_rev": "rev-1",
        "name": "API Bier",
        "batchSize": 20,
        "og": 1.050,
        "efficiency": 75,
        "style": {"name": "Teststijl"},
        "fermentables": [{"name": "Pale Malt", "amount": 5, "type": "Grain"}],
        "hops": [{"name": "Citra", "amount": 30, "use": "Boil"}],
        "yeasts": [{"name": "US-05", "amount": 1, "unit": "pkg"}],
    }


@pytest.fixture
def brewfather_api(monkeypatch):
    state = {"recipes": [recipe_payload()], "requests": []}

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get(self, url, headers=None, params=None):
            state["requests"].append({"url": url, "headers": headers, "params": params})
            if url.endswith("/recipes"):
                return FakeResponse(state["recipes"])
            recipe_id = url.rsplit("/", 1)[-1]
            recipe = next(item for item in state["recipes"] if item["_id"] == recipe_id)
            return FakeResponse(recipe)

    monkeypatch.setattr(httpx, "Client", FakeClient)
    return state


def test_brewfather_credentials_are_configured_without_rendering_key(db, client):
    response = client.post(
        "/ui/brewfather-api/credentials",
        data={"user_id": "user-1", "api_key": "test-only-key"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    page = client.get("/configuration")
    assert page.status_code == 200
    assert "Brewfather API" in page.text
    assert "test-only-key" not in page.text
    services.save_brewfather_credentials(db, "user-1", "")
    assert services.get_brewfather_credentials(db) == ("user-1", "test-only-key")


def test_brewfather_api_selection_and_import(db, client, brewfather_api):
    services.save_brewfather_credentials(db, "user-1", "test-only-key")
    page = client.get("/basislijsten/brewfather-api")
    assert page.status_code == 200
    assert "API Bier" in page.text
    assert 'name="recipe_ids"' in page.text
    response = client.post(
        "/ui/brewfather-api/import",
        data={"recipe_ids": ["bf-1"], "status": "DRAFT"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    version = db.query(BasislijstVersion).one()
    assert version.brewfather_recipe_id == "bf-1"
    assert version.brewfather_version_number == "1"
    assert version.brewfather_content_hash
    assert version.document_reference.startswith("BREWFATHER_API:")
    lines = version.lines
    assert len(lines) == 3
    quantities = {
        db.get(Ingredient, line.ingredient_id).name: line.quantity_per_hl
        for line in lines
    }
    assert quantities["Pale Malt"] == 25
    assert quantities["Citra"] == 150
    assert quantities["US-05"] == 5
    assert version.beer.plato is not None
    assert db.query(Ingredient).filter_by(name="Pale Malt").one().fermentable is True
    assert db.query(IncomingDocument).filter_by(document_type="BREWFATHER_API").one().status == "IMPORTED"
    assert brewfather_api["requests"][0]["headers"]["Authorization"].startswith("Basic ")


def test_brewfather_check_warns_for_new_version_and_difference(db, client, brewfather_api):
    services.save_brewfather_credentials(db, "user-1", "test-only-key")
    raw_recipe = recipe_payload()
    document = IncomingDocument(
        document_type="BREWFATHER_API",
        file_name="API Bier.json",
        content_type="application/json",
        file_data=b"{}",
        status="REVIEW",
    )
    db.add(document)
    db.commit()
    version = services.import_brewfather_recipe(
        db,
        document,
        services.brewfather_recipe_from_api(raw_recipe),
    )
    assert services.check_brewfather_recipes(db) == []
    changed = deepcopy(raw_recipe)
    changed["_versionNumber"] = "2"
    changed["_rev"] = "rev-2"
    changed["fermentables"][0]["amount"] = 6
    brewfather_api["recipes"] = [changed]
    warnings = services.check_brewfather_recipes(db)
    assert {warning["type"] for warning in warnings} == {"NEW_VERSION", "DIFFERS"}
    db.refresh(version)
    assert {warning["type"] for warning in version.brewfather_warning} == {"NEW_VERSION", "DIFFERS"}
    page = client.get("/basislijsten")
    assert "Brewfather-waarschuwing" in page.text
    assert "Nieuwe Brewfather-versie" in page.text
    assert "wijkt af" in page.text


def test_brewfather_check_warns_for_local_basislijst_changes(db, brewfather_api):
    services.save_brewfather_credentials(db, "user-1", "test-only-key")
    raw_recipe = recipe_payload()
    document = IncomingDocument(
        document_type="BREWFATHER_API",
        file_name="API Bier.json",
        content_type="application/json",
        file_data=b"{}",
        status="REVIEW",
    )
    db.add(document)
    db.commit()
    version = services.import_brewfather_recipe(
        db,
        document,
        services.brewfather_recipe_from_api(raw_recipe),
    )
    version.lines[0].quantity_per_hl += 1
    db.commit()
    warnings = services.check_brewfather_recipes(db)
    assert {warning["type"] for warning in warnings} == {"DIFFERS"}
    db.refresh(version)
    assert {warning["type"] for warning in version.brewfather_warning} == {"DIFFERS"}
