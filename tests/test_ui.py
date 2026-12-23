from datetime import date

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
    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert "slice(0, 5)" in script.text
    assert "data-add-row" in script.text
    assert "data-drop-zone" in script.text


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
        data={"ingredient_id": str(ingredient.id), "alias_name": "UI Pilsen", "source": "MANUAL"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert db.query(IngredientAlias).count() == 1
    assert client.get("/inventory").status_code == 200


def test_workflow_sidebar_and_basislijst_sections(db, client):
    seed_demo(db)
    dashboard = client.get("/")
    assert dashboard.status_code == 200
    assert 'id="sidebar"' in dashboard.text
    assert "data-sidebar-toggle" in dashboard.text
    assert "Workflows" in dashboard.text
    assert "/static/styles.css?v=workflow-3" in dashboard.text
    assert "/static/app.js?v=workflow-3" in dashboard.text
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
