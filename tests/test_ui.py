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
    assert "basislijstOptions" in script.text
    assert 'basislijstSelect.innerHTML = ""' in script.text


def test_batch_ui_links_selected_beer_to_its_basislijst(db, client):
    seed_demo(db)
    chili = Beer(name="Chili IPA")
    db.add(chili)
    db.flush()
    versions = [
        BasislijstVersion(
            beer_id=chili.id,
            version_number=str(version_number),
            status="ACTIVE",
            effective_from=date(2026, 1, 1),
        )
        for version_number in (1, 2)
    ]
    db.add_all(versions)
    db.commit()
    page = client.get("/batches")
    assert page.status_code == 200
    for version in versions:
        assert f'value="{version.id}" data-beer-id="{chili.id}"' in page.text
        assert f"Chili IPA — {version.version_number} (ACTIVE)" in page.text
    fermenter = db.query(Fermenter).first()
    payload = {
        "batch_number": "UI-CHILI-2",
        "beer_id": str(chili.id),
        "basislijst_version_id": str(versions[1].id),
        "fermenter_id": str(fermenter.id),
        "planned_volume_hl": "10",
        "production_date": "2026-02-01",
    }
    response = client.post("/ui/batches/plan", data=payload, follow_redirects=False)
    assert response.status_code == 303, response.text
    batch = db.query(Batch).filter_by(batch_number="UI-CHILI-2").one()
    assert batch.beer_id == chili.id
    assert batch.basislijst_version_id == versions[1].id
    other_version = db.query(BasislijstVersion).filter(BasislijstVersion.beer_id != chili.id).first()
    payload.update({"batch_number": "UI-MISMATCH", "basislijst_version_id": str(other_version.id)})
    response = client.post("/ui/batches/plan", data=payload, follow_redirects=False)
    assert response.status_code == 409
    assert db.query(Batch).filter_by(batch_number="UI-MISMATCH").first() is None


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
