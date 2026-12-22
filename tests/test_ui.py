from app.models import Batch, FinishedGoodLot, Ingredient, IngredientAlias, IngredientLot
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
