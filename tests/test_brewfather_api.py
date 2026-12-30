from copy import deepcopy

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app import services
from app import ui as ui_module
from app.main import app
from app.models import AppSetting, BasislijstVersion, Beer, IncomingDocument, Ingredient


@pytest.fixture(autouse=True)
def brewfather_secret_key(monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", Fernet.generate_key().decode("ascii"))


@pytest.fixture(autouse=True)
def clear_brewfather_cache():
    ui_module._BREWFATHER_RECIPES_CACHE["recipes"] = []
    ui_module._BREWFATHER_RECIPES_CACHE["expires_at"] = 0.0
    ui_module._BREWFATHER_RECIPES_CACHE["folder"] = None


def recipe_payload():
    return {
        "_id": "bf-1",
        "_versionNumber": "1",
        "_rev": "rev-1",
        "name": "API Bier",
        "path": "/Masters",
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


def csrf_token(client, path):
    response = client.get(path)
    assert response.status_code == 200
    return client.cookies.get("brewfather_csrf")


def test_brewfather_credentials_are_configured_without_rendering_key(db, client):
    token = csrf_token(client, "/configuration")
    rejected = client.post(
        "/ui/brewfather-api/credentials",
        data={"user_id": "user-1", "api_key": "test-only-key", "_csrf": "wrong"},
        follow_redirects=False,
    )
    assert rejected.status_code == 403
    response = client.post(
        "/ui/brewfather-api/credentials",
        data={"user_id": "user-1", "api_key": "test-only-key", "_csrf": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    page = client.get("/configuration")
    assert page.status_code == 200
    assert "Brewfather API" in page.text
    assert "test-only-key" not in page.text
    stored_key = db.query(AppSetting).filter_by(key="brewfather.api_key").one()
    assert stored_key.data_type == "secret_encrypted"
    assert stored_key.value != "test-only-key"
    services.save_brewfather_credentials(db, "user-1", "")
    assert services.get_brewfather_credentials(db) == ("user-1", "test-only-key")


def test_mistral_credentials_are_encrypted_and_not_rendered(db, client, monkeypatch):
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    token = csrf_token(client, "/configuration")
    rejected = client.post(
        "/ui/mistral-api/credentials",
        data={"api_key": "test-mistral-key", "_csrf": "wrong"},
        follow_redirects=False,
    )
    assert rejected.status_code == 403
    response = client.post(
        "/ui/mistral-api/credentials",
        data={"api_key": "test-mistral-key", "_csrf": token},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    stored_key = db.query(AppSetting).filter_by(key="mistral.api_key").one()
    assert stored_key.data_type == "secret_encrypted"
    assert stored_key.value != "test-mistral-key"
    assert services.get_mistral_api_key(db) == "test-mistral-key"
    services.save_mistral_api_key(db, "")
    assert services.get_mistral_api_key(db) == "test-mistral-key"
    page = client.get("/configuration?section=integrations")
    assert page.status_code == 200
    assert "Mistral AI" in page.text
    assert "console.mistral.ai/api-keys" in page.text
    assert "test-mistral-key" not in page.text
    assert "AI-extractie is niet geconfigureerd" not in client.get("/incoming").text


def test_mistral_settings_key_precedes_environment(db, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "environment-key")
    assert services.get_mistral_api_key(db) == "environment-key"
    services.save_mistral_api_key(db, "settings-key")
    assert services.get_mistral_api_key(db) == "settings-key"


def test_brewfather_folder_configuration_is_limited_to_masters(db, client):
    token = csrf_token(client, "/configuration")
    page = client.get("/configuration")
    assert 'name="folder"' in page.text
    assert "Masters (inclusief submappen)" in page.text
    response = client.post(
        "/ui/brewfather-api/credentials",
        data={
            "user_id": "user-1",
            "api_key": "test-only-key",
            "folder": "Masters",
            "_csrf": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    setting = db.query(AppSetting).filter_by(key="brewfather.folder").one()
    assert setting.value == "Masters"
    assert services.brewfather_connection_info(db)["brewfather_folder"] == "Masters"
    rejected = client.post(
        "/ui/brewfather-api/credentials",
        data={
            "user_id": "user-1",
            "api_key": "",
            "folder": "Private",
            "_csrf": token,
        },
        follow_redirects=False,
    )
    assert rejected.status_code == 409
    assert "Alleen de Brewfather-map Masters is toegestaan" in rejected.text
    assert db.query(AppSetting).filter_by(key="brewfather.folder").one().value == "Masters"


def test_legacy_master_folder_setting_uses_masters(db):
    db.add(AppSetting(key="brewfather.folder", value="Master", data_type="string"))
    db.commit()
    assert services.brewfather_connection_info(db)["brewfather_folder"] == "Masters"


def test_brewfather_folder_filter_handles_paths_and_legacy_recipes():
    assert services.brewfather_recipe_matches_folder({"path": "Masters"}, "Masters")
    assert services.brewfather_recipe_matches_folder({"path": "/Masters/Archief"}, "Masters")
    assert services.brewfather_recipe_matches_folder({}, "Masters")
    assert not services.brewfather_recipe_matches_folder({"path": "/Master"}, "Masters")
    assert not services.brewfather_recipe_matches_folder({"path": "/Private"}, "Masters")
    assert not services.brewfather_recipe_matches_folder({"path": ""}, "Masters")
    assert not services.brewfather_recipe_matches_folder({"path": "/Default"}, "Masters")


def test_brewfather_selection_only_shows_masters_and_subfolders(db, client, brewfather_api):
    nested = deepcopy(recipe_payload())
    nested.update({"_id": "bf-nested", "name": "Nested Beer", "path": "/Masters/Archief"})
    private = deepcopy(recipe_payload())
    private.update({"_id": "bf-private", "name": "Private Beer", "path": "/Private"})
    default = deepcopy(recipe_payload())
    default.update({"_id": "bf-default", "name": "Default Beer", "path": ""})
    brewfather_api["recipes"] = [recipe_payload(), nested, private, default]
    services.save_brewfather_credentials(db, "user-1", "test-only-key")
    page = client.get("/basislijsten/brewfather-api")
    assert page.status_code == 200
    assert "API Bier" in page.text
    assert "Nested Beer" in page.text
    assert "Private Beer" not in page.text
    assert "Default Beer" not in page.text
    assert "Geselecteerde map: <strong>Masters</strong>" in page.text


def test_brewfather_import_rejects_recipe_outside_masters(db, client, brewfather_api):
    private = recipe_payload()
    private.update({"_id": "bf-private", "name": "Private Beer", "path": "/Private"})
    brewfather_api["recipes"] = [private]
    services.save_brewfather_credentials(db, "user-1", "test-only-key")
    token = csrf_token(client, "/configuration")
    response = client.post(
        "/ui/brewfather-api/import",
        data={"recipe_ids": ["bf-private"], "status": "DRAFT", "_csrf": token},
        follow_redirects=False,
    )
    assert response.status_code == 409
    assert "Alleen recepten uit de map Masters kunnen worden geïmporteerd" in response.text
    assert db.query(BasislijstVersion).count() == 0
    assert db.query(IncomingDocument).count() == 0


def test_brewfather_api_selection_and_import(db, client, brewfather_api):
    services.save_brewfather_credentials(db, "user-1", "test-only-key")
    page = client.get("/basislijsten/brewfather-api")
    assert page.status_code == 200
    assert "API Bier" in page.text
    assert 'name="recipe_ids"' in page.text
    assert "Pale Malt" in page.text
    token = client.cookies.get("brewfather_csrf")
    assert token
    response = client.post(
        "/ui/brewfather-api/import",
        data={"recipe_ids": ["bf-1"], "status": "DRAFT", "_csrf": token},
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


def test_brewfather_api_malt_names_are_fermentable_and_correct_existing(db):
    raw_recipe = recipe_payload()
    raw_recipe["fermentables"] = [
        {
            "name": "Pilsen MD",
            "amount": 5,
            "type": "Grain",
            "grainCategory": "Pilsner",
        },
        {
            "name": "Melanoin",
            "amount": 1,
            "type": "Grain",
            "grainCategory": "Melanoidin",
        },
    ]
    recipe = services.brewfather_recipe_from_api(raw_recipe)
    malt_items = {
        item.ingredient: item.fermentable
        for item in recipe.items
        if item.ingredient in {"Pilsen MD", "Melanoin"}
    }
    assert malt_items == {"Pilsen MD": True, "Melanoin": True}

    for name in malt_items:
        db.add(Ingredient(name=name, category="MISC", unit="kg", fermentable=False))
    db.commit()
    document = IncomingDocument(
        document_type="BREWFATHER_API",
        file_name="mout.json",
        content_type="application/json",
        file_data=b"{}",
        status="REVIEW",
    )
    db.add(document)
    db.commit()
    services.import_brewfather_recipe(db, document, recipe)

    assert db.query(Ingredient).filter_by(name="Pilsen MD").one().fermentable is True
    assert db.query(Ingredient).filter_by(name="Melanoin").one().fermentable is True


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


def test_api_draft_import_preserves_existing_beer_values(db):
    beer = Beer(name="API Bier", plato=10, brewing_yield=80)
    db.add(beer)
    db.commit()
    document = IncomingDocument(
        document_type="BREWFATHER_API",
        file_name="API Bier.json",
        content_type="application/json",
        file_data=b"{}",
        status="REVIEW",
    )
    db.add(document)
    db.commit()
    services.import_brewfather_recipe(
        db,
        document,
        services.brewfather_recipe_from_api(recipe_payload()),
        status="DRAFT",
    )
    db.refresh(beer)
    assert beer.plato == 10
    assert beer.brewing_yield == 80


def test_duplicate_long_version_numbers_get_unique_suffixes(db):
    payload = services.brewfather_recipe_from_api(recipe_payload())
    payload.beer_name = "LongVersionBeer"
    payload.version_number = "x" * 50
    documents = []
    for _ in range(2):
        document = IncomingDocument(
            document_type="BREWFATHER_API",
            file_name="long.json",
            content_type="application/json",
            file_data=b"{}",
            status="REVIEW",
        )
        db.add(document)
        db.commit()
        db.refresh(document)
        documents.append(document)
    services.import_brewfather_recipe(db, documents[0], payload)
    services.import_brewfather_recipe(db, documents[1], payload)
    versions = db.query(BasislijstVersion).all()
    assert len(versions) == 2
    assert len({version.version_number for version in versions}) == 2
    assert all(len(version.version_number) <= 50 for version in versions)


def test_nullable_ingredient_is_skipped_with_review_warning(db):
    raw_recipe = recipe_payload()
    raw_recipe["yeasts"][0]["amount"] = None
    recipe = services.brewfather_recipe_from_api(raw_recipe)
    assert len(recipe.items) == 2
    assert recipe.warnings
    document = IncomingDocument(
        document_type="BREWFATHER_API",
        file_name="nullable.json",
        content_type="application/json",
        file_data=b"{}",
        status="REVIEW",
    )
    db.add(document)
    db.commit()
    version = services.import_brewfather_recipe(db, document, recipe)
    assert len(version.lines) == 2
    assert version.brewfather_warning[0]["type"] == "IMPORT_WARNING"
    services.check_brewfather_recipes(db, current_recipes=[raw_recipe])
    db.refresh(version)
    assert any(warning["type"] == "IMPORT_WARNING" for warning in version.brewfather_warning)


def test_metadata_only_change_does_not_change_recipe_hash():
    first = recipe_payload()
    second = deepcopy(first)
    second["notes"] = "alleen metadata"
    assert services.brewfather_content_hash(first) == services.brewfather_content_hash(second)
    second["fermentables"][0]["amount"] = 6
    assert services.brewfather_content_hash(first) != services.brewfather_content_hash(second)


def test_unlinked_basislijst_is_compared_by_unique_beer_name(db, brewfather_api):
    raw_recipe = recipe_payload()
    payload = services.brewfather_recipe_from_api(raw_recipe)
    payload.source_recipe_id = None
    payload.source_hash = None
    document = IncomingDocument(
        document_type="BREWFATHER_PDF",
        file_name="legacy.pdf",
        content_type="application/pdf",
        file_data=b"%PDF",
        status="REVIEW",
    )
    db.add(document)
    db.commit()
    version = services.import_brewfather_recipe(db, document, payload)
    assert services.check_brewfather_recipes(db, current_recipes=[raw_recipe]) == []
    version.lines[0].quantity_per_hl += 1
    db.commit()
    warnings = services.check_brewfather_recipes(db, current_recipes=[raw_recipe])
    assert {warning["type"] for warning in warnings} == {"DIFFERS"}


def test_api_import_is_all_or_nothing(db, client, brewfather_api):
    services.save_brewfather_credentials(db, "user-1", "test-only-key")
    first = recipe_payload()
    second = deepcopy(first)
    second["_id"] = "bf-2"
    second["name"] = "Second Beer"
    second["hops"].append({"name": "ConflictHop", "amount": 10, "use": "Boil"})
    brewfather_api["recipes"] = [first, second]
    db.add(Ingredient(name="ConflictHop", category="HOP", unit="kg"))
    db.commit()
    token = csrf_token(client, "/configuration")
    response = client.post(
        "/ui/brewfather-api/import",
        data={"recipe_ids": ["bf-1", "bf-2"], "status": "DRAFT", "_csrf": token},
        follow_redirects=False,
    )
    assert response.status_code == 409
    assert db.query(BasislijstVersion).count() == 0
    assert db.query(IncomingDocument).count() == 0
    assert db.query(Beer).count() == 0


def test_non_loopback_cannot_open_sensitive_configuration():
    with TestClient(app, client=("203.0.113.10", 50000)) as remote_client:
        assert remote_client.get("/configuration").status_code == 403


def test_plaintext_brewfather_key_is_not_used(db):
    db.add(AppSetting(key="brewfather.user_id", value="user-1", data_type="string"))
    db.add(AppSetting(key="brewfather.api_key", value="plaintext", data_type="secret"))
    db.commit()
    assert services.get_brewfather_credentials(db) is None
    assert services.brewfather_connection_info(db)["brewfather_configured"] is False


def test_api_page_refreshes_warnings_automatically(db, client, brewfather_api):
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
    changed = deepcopy(raw_recipe)
    changed["_versionNumber"] = "2"
    changed["fermentables"][0]["amount"] = 6
    brewfather_api["recipes"] = [changed]
    response = client.get("/basislijsten/brewfather-api")
    assert response.status_code == 200
    assert "Nieuwe Brewfather-versie" in response.text
    db.refresh(version)
    assert version.brewfather_warning is None
