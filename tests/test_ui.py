from datetime import date
from decimal import Decimal

from app.models import (
    BasislijstVersion,
    Batch,
    Beer,
    Fermenter,
    FinishedGoodLot,
    Ingredient,
    IngredientAlias,
    IngredientLot,
)
from app.seed import seed_demo


def test_seed_and_ui_pages(db, client):
    seed_demo(db)
    assert db.query(Batch).filter_by(batch_number="DEMO-001").first() is not None
    assert db.query(FinishedGoodLot).filter_by(lot_code="DEMO-FG-001").first() is not None
    for path in [
        "/",
        "/batches",
        "/inventory",
        "/incoming",
        "/basislijsten",
        "/fermenters",
        "/finished-goods",
        "/reports",
        "/reports/all",
        "/reports/basislijst",
        "/reports/brouwaangifte",
        "/reports/verliezen",
        "/reports/ac4",
        "/traceability",
        "/shipments",
        "/configuration",
    ]:
        response = client.get(path)
        assert response.status_code == 200, path
    response = client.get("/traceability", params={"ingredient_lot_id": 1})
    assert response.status_code == 200
    assert "DEMO-001" in response.text


def test_ui_stylesheet_is_served(client):
    response = client.get("/static/styles.css")
    assert response.status_code == 200
    assert "--font-display" in response.text
    assert "@media (max-width: 800px)" in response.text
    assert "@media (max-width: 1200px)" in response.text
    assert "table-layout: fixed" in response.text
    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert "slice(0, 5)" in script.text
    assert "data-add-row" in script.text
    assert "data-drop-zone" in script.text
    assert "setupWarehouseFilter" in script.text


def test_batch_ui_automatically_uses_only_active_basislijst(db, client):
    seed_demo(db)
    chili = Beer(name="Chili IPA")
    db.add(chili)
    db.flush()
    active = BasislijstVersion(
        beer_id=chili.id,
        version_number="1",
        status="ACTIVE",
        effective_from=date(2026, 1, 1),
    )
    inactive = BasislijstVersion(
        beer_id=chili.id,
        version_number="2",
        status="INACTIVE",
        effective_from=date(2026, 1, 1),
    )
    db.add_all([active, inactive])
    db.commit()
    page = client.get("/batches")
    assert page.status_code == 200
    assert 'name="basislijst_version_id"' not in page.text
    assert "automatisch gekoppeld" in page.text
    fermenter = db.query(Fermenter).first()
    payload = {
        "batch_number": "UI-CHILI-AUTO",
        "beer_id": str(chili.id),
        "fermenter_id": str(fermenter.id),
        "planned_volume_hl": "10",
        "production_date": "2026-02-01",
    }
    response = client.post("/ui/batches/plan", data=payload, follow_redirects=False)
    assert response.status_code == 303, response.text
    batch = db.query(Batch).filter_by(batch_number="UI-CHILI-AUTO").one()
    assert batch.beer_id == chili.id
    assert batch.basislijst_version_id == active.id
    assert batch.basislijst_version_id != inactive.id
    second_active = BasislijstVersion(
        beer_id=chili.id,
        version_number="3",
        status="ACTIVE",
        effective_from=date(2026, 1, 1),
    )
    db.add(second_active)
    db.commit()
    payload["batch_number"] = "UI-MULTIPLE-ACTIVE"
    response = client.post("/ui/batches/plan", data=payload, follow_redirects=False)
    assert response.status_code == 409
    assert "meerdere actieve of goedgekeurde basislijsten" in response.text
    assert db.query(Batch).filter_by(batch_number="UI-MULTIPLE-ACTIVE").first() is None


def test_batch_ui_requires_an_active_basislijst(db, client):
    seed_demo(db)
    beer = Beer(name="Zonder Basislijst")
    db.add(beer)
    db.commit()
    response = client.post(
        "/ui/batches/plan",
        data={
            "batch_number": "UI-NO-ACTIVE",
            "beer_id": str(beer.id),
            "fermenter_id": str(db.query(Fermenter).first().id),
            "planned_volume_hl": "1",
            "production_date": "2026-02-01",
        },
        follow_redirects=False,
    )
    assert response.status_code == 409
    assert "geen actieve of goedgekeurde basislijst" in response.text
    assert db.query(Batch).filter_by(batch_number="UI-NO-ACTIVE").first() is None


def test_basislijst_conflict_can_be_resolved(db, client):
    beer = Beer(name="Conflictbier")
    db.add(beer)
    db.flush()
    first = BasislijstVersion(
        beer_id=beer.id,
        version_number="1",
        status="ACTIVE",
        effective_from=date(2026, 1, 1),
    )
    second = BasislijstVersion(
        beer_id=beer.id,
        version_number="2",
        status="APPROVED",
        effective_from=date(2026, 2, 1),
    )
    db.add_all([first, second])
    db.commit()

    page = client.get("/basislijsten")
    assert page.status_code == 200
    assert "Meerdere actieve basislijsten" in page.text
    token = client.cookies.get("brewfather_csrf")
    assert token
    response = client.post(
        f"/ui/basislijsten/{beer.id}/resolve-active",
        data={"version_id": str(second.id), "_csrf": token},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.refresh(first)
    db.refresh(second)
    assert first.status == "INACTIVE"
    assert second.status == "APPROVED"
    assert "Meerdere actieve basislijsten" not in client.get("/basislijsten").text


def test_ui_ingredient_and_lot_forms(db, client):
    response = client.post(
        "/ui/ingredients",
        data={"name": "UI Mout", "category": "mout", "unit": "kg", "min_stock": "0"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    ingredient = db.query(Ingredient).filter_by(name="UI Mout").one()
    response = client.post(
        "/ui/ingredient-lots",
        data={
            "ingredient_id": str(ingredient.id),
            "lot_code": "UI-LOT-001",
            "quantity": "25.5",
            "unit": "kg",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    lot = db.query(IngredientLot).filter_by(lot_code="UI-LOT-001").one()
    assert lot.ingredient_id == ingredient.id
    response = client.post(
        "/ui/ingredients/alias",
        data={"ingredient_id": str(ingredient.id), "alias_name": "UI Pilsen", "source": "MANUAL", "supplier_id": ""},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert db.query(IngredientAlias).count() == 1
    assert client.get("/inventory").status_code == 200


def test_ingredient_list_search_and_pagination(db, client):
    db.add_all(
        Ingredient(name=f"Zone {index:02d}", category="mout", unit="kg")
        for index in range(25)
    )
    db.commit()

    first_page = client.get("/inventory?section=ingredients")
    assert first_page.status_code == 200
    assert 'name="q"' in first_page.text
    assert 'data-label="Actie"' in first_page.text
    assert "pagina 1 van 2" in first_page.text
    assert "Zone 00" in first_page.text
    assert "Zone 24" not in first_page.text
    assert "page=2" in first_page.text

    filtered = client.get("/inventory?section=ingredients&q=Zone")
    assert "pagina 1 van 2" in filtered.text
    assert "q=Zone&amp;page=2" in filtered.text

    second_page = client.get("/inventory?section=ingredients&page=2")
    assert second_page.status_code == 200
    assert "Zone 24" in second_page.text
    assert "Zone 00" not in second_page.text
    assert "pagina 2 van 2" in second_page.text

    search = client.get("/inventory?section=ingredients&q=Zone+24")
    assert search.status_code == 200
    assert "Zone 24" in search.text
    assert "Zone 00" not in search.text
    assert "pagina 1 van 1" in search.text


def test_ingredient_details_can_be_edited_inline(db, client):
    ingredient = Ingredient(
        name="Oud",
        category="mout",
        unit="kg",
        min_stock=1,
        fermentable=False,
    )
    db.add(ingredient)
    db.commit()
    page = client.get("/inventory?section=ingredients&q=Oud")
    assert page.status_code == 200
    token = client.cookies.get("brewfather_csrf")
    assert token
    payload = {
        "name": "Nieuw",
        "category": "malt",
        "unit": "g",
        "min_stock": "2.5",
        "fermentable": "true",
        "q": "Oud",
        "page": "1",
    }
    rejected = client.post(
        f"/ui/ingredients/{ingredient.id}/details",
        data=payload,
        follow_redirects=False,
    )
    assert rejected.status_code == 403

    response = client.post(
        f"/ui/ingredients/{ingredient.id}/details",
        data={**payload, "_csrf": token},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "/inventory?section=ingredients&q=Oud"
    db.refresh(ingredient)
    assert ingredient.name == "Nieuw"
    assert ingredient.category == "malt"
    assert ingredient.unit == "g"
    assert ingredient.min_stock == Decimal("2.5")
    assert ingredient.fermentable is True
    updated = client.get("/inventory?section=ingredients&q=Nieuw")
    assert 'value="Nieuw"' in updated.text
    assert 'name="fermentable"' in updated.text


def test_alias_overview_shows_all_items_and_suggestion_form(db, client):
    pils = Ingredient(name="Alias Pilsmout", category="mout", unit="kg")
    hop = Ingredient(name="Alias Hop", category="hop", unit="kg")
    db.add_all([pils, hop])
    db.flush()
    db.add(
        IngredientAlias(
            ingredient_id=pils.id,
            alias_name="Leveranciersmout",
            normalized_name="leveranciersmout",
            source="MANUAL",
        )
    )
    db.commit()

    aliases = client.get("/inventory?section=aliases")
    assert aliases.status_code == 200
    assert "Alle items en aliasvoorstellen" in aliases.text
    overview = client.get("/inventory?section=alias-overview")
    assert overview.status_code == 200
    assert "Alias Pilsmout" in overview.text
    assert "Alias Hop" in overview.text
    assert "Leveranciersmout" in overview.text
    assert 'action="/ui/ingredients/map-suggest"' in overview.text
    assert 'name="alias_name"' in overview.text


def test_reports_show_item_names_in_movements_and_stock_fiches(db, client):
    seed_demo(db)
    reports = client.get("/reports")
    assert reports.status_code == 200
    assert "Demo Mout" in reports.text
    assert "Demo Blond" in reports.text

    consolidated = client.get("/reports/all")
    assert consolidated.status_code == 200
    raw_materials = consolidated.text.split("4. Voorraadfiche grondstoffen", 1)[1].split(
        "5. Werkregister", 1
    )[0]
    assert "Demo Mout" in raw_materials
    movements = consolidated.text.split("5. Werkregister", 1)[1].split(
        "6. Voorraadfiche", 1
    )[0]
    assert "Demo Mout" in movements
    assert "Demo Blond" in movements
    finished_goods = consolidated.text.split("6. Voorraadfiche", 1)[1].split(
        "7. Verliezen", 1
    )[0]
    assert "Demo Blond" in finished_goods


def test_excise_reports_exclude_non_fermentable_stock(db, client):
    seed_demo(db)
    mout = db.query(Ingredient).filter_by(name="Demo Mout").one()
    hop = db.query(Ingredient).filter_by(name="Demo Hop").one()
    mout.fermentable = True
    hop.fermentable = False
    db.commit()

    reports = client.get("/reports")
    assert reports.status_code == 200
    assert "Demo Mout" in reports.text
    assert "Demo Hop" not in reports.text
    assert "Demo Blond" in reports.text

    consolidated = client.get("/reports/all")
    raw_materials = consolidated.text.split("4. Voorraadfiche grondstoffen", 1)[1].split(
        "5. Werkregister", 1
    )[0]
    assert "Demo Mout" in raw_materials
    assert "Demo Hop" not in raw_materials
    movements = consolidated.text.split("5. Werkregister", 1)[1].split(
        "6. Voorraadfiche", 1
    )[0]
    assert "Demo Mout" in movements
    assert "Demo Hop" not in movements
    assert "Demo Blond" in movements


def test_dashboard_links_to_mistral_admin_panel(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Mistral PAYG-budget" in response.text
    assert "https://admin.mistral.ai/organization/usage" in response.text
    assert "https://admin.mistral.ai/organization/spending-limits" in response.text


def test_workflow_sidebar_and_basislijst_sections(db, client):
    seed_demo(db)
    dashboard = client.get("/")
    assert dashboard.status_code == 200
    assert 'id="sidebar"' in dashboard.text
    assert "data-sidebar-toggle" in dashboard.text
    assert "Workflows" in dashboard.text
    assert "/static/styles.css?v=workflow-12" in dashboard.text
    assert "/static/app.js?v=workflow-12" in dashboard.text
    batches = client.get("/batches")
    assert "data-batch-form" in batches.text
    overview = client.get("/basislijsten?section=overview")
    assert overview.status_code == 200
    assert "data-add-row" not in overview.text
    assert "data-drop-zone" not in overview.text
    recipe = client.get("/basislijsten?section=receptuur")
    assert recipe.status_code == 200
    assert "data-add-row" in recipe.text
    assert "data-drop-zone" not in recipe.text


def test_focused_form_sections(db, client):
    seed_demo(db)
    checks = [
        ("/configuration?section=integrations", 'action="/ui/brewfather-api/credentials"', 'action="/ui/breweries"'),
        ("/incoming?section=upload", 'action="/ui/incoming/upload"', 'action="/ui/incoming/import-file"'),
        ("/inventory?section=receipts", 'action="/ui/ingredient-lots"', 'action="/ui/ingredients"'),
        ("/fermenters?section=wip", 'action="/ui/transfers"', 'action="/ui/fermenters"'),
        ("/finished-goods?section=releases", 'action="/ui/releases"', 'action="/ui/finished-goods"'),
        ("/shipments?section=customers", 'action="/ui/customers"', 'action="/ui/shipments"'),
    ]
    for path, present, absent in checks:
        response = client.get(path)
        assert response.status_code == 200, path
        assert present in response.text, path
        assert absent not in response.text, path
