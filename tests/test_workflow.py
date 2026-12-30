from datetime import date, datetime, timezone
from decimal import Decimal
from xml.etree import ElementTree

from app import services
from app.models import (
    BasislijstLine,
    Batch,
    BatchIngredientAllocation,
    Fermenter,
    FinishedGoodLot,
    Ingredient,
    IngredientLot,
    ReleaseForConsumption,
    StockMovement,
    StorageLocation,
)
from app.schemas import (
    BottlingAromaCreate,
    BatchAllocationCreate,
    BatchCreate,
    BatchStartCreate,
    FermenterTransferCreate,
    FinishedGoodLotCreate,
    IngredientLotCreate,
    ReleaseCreate,
    WipLossCreate,
)
from tests.test_app import seed_master_data


def receive_lot(db, ingredient_id, lot_code, quantity, received_at, unit="kg"):
    return services.receive_ingredient_lot(
        db,
        IngredientLotCreate(
            ingredient_id=ingredient_id,
            lot_code=lot_code,
            quantity=Decimal(quantity),
            unit=unit,
            received_at=received_at,
        ),
    )


def make_batch(db, master, batch_number="WORK-001"):
    receive_lot(db, master["ingredient"].id, f"{batch_number}-MOUT", "100", datetime(2026, 1, 1, tzinfo=timezone.utc))
    return services.create_batch(
        db,
        BatchCreate(
            batch_number=batch_number,
            beer_id=master["beer_type"].id,
            fermenter_id=master["fermenter"].id,
            planned_volume_hl=Decimal("1"),
            production_date=date(2026, 1, 10),
        ),
    )[0]


def add_bottling_stock(db):
    ingredients = {}
    for name, unit, quantity in [
        ("Fles", "pcs", "1000"),
        ("Kroonkurk", "pcs", "1000"),
        ("Suiker", "g", "10000"),
        ("Bottelgist", "g", "10000"),
    ]:
        ingredient = Ingredient(name=name, category="bottling", unit=unit)
        db.add(ingredient)
        db.flush()
        ingredients[name] = ingredient
        receive_lot(db, ingredient.id, f"{name}-LOT", quantity, datetime(2026, 1, 1, tzinfo=timezone.utc), unit)
    db.commit()
    return ingredients


def test_planned_batch_uses_actual_volume_and_fifo_on_receipt(db):
    master = seed_master_data(db)
    old = receive_lot(db, master["ingredient"].id, "OLD", "5", datetime(2026, 1, 1, tzinfo=timezone.utc))
    new = receive_lot(db, master["ingredient"].id, "NEW", "5", datetime(2026, 1, 2, tzinfo=timezone.utc))
    planned, _ = services.plan_batch(
        db,
        BatchCreate(
            batch_number="PLAN-FIFO",
            beer_id=master["beer_type"].id,
            planned_volume_hl=Decimal("1"),
            production_date=date(2026, 1, 10),
        ),
    )
    assert planned.fermenter_id is None
    assert services.lot_balance(db, old.id) == Decimal("5")
    preview = services.preview_batch_production(db, planned, Decimal("50"))
    assert preview["rows"][0]["allocations"][0]["lot"].id == old.id
    assert preview["rows"][0]["allocations"][0]["quantity"] == Decimal("0.5")
    started, _ = services.start_batch(
        db,
        planned.id,
        BatchStartCreate(actual_volume_l=Decimal("50"), fermenter_id=master["fermenter"].id),
    )
    assert started.actual_volume_l == Decimal("50")
    assert services.lot_balance(db, old.id) == Decimal("4.5")
    assert services.lot_balance(db, new.id) == Decimal("5")
    assert services.fermenter_volume(db, master["fermenter"].id) == Decimal("50")


def test_manual_allocation_can_replace_lot_and_quantity(db):
    master = seed_master_data(db)
    first = receive_lot(db, master["ingredient"].id, "FIRST", "10", datetime(2026, 1, 1, tzinfo=timezone.utc))
    second = receive_lot(db, master["ingredient"].id, "SECOND", "10", datetime(2026, 1, 2, tzinfo=timezone.utc))
    planned, _ = services.plan_batch(
        db,
        BatchCreate(
            batch_number="PLAN-MANUAL",
            beer_id=master["beer_type"].id,
            fermenter_id=master["fermenter"].id,
            planned_volume_hl=Decimal("1"),
            production_date=date(2026, 1, 10),
        ),
    )
    services.start_batch(
        db,
        planned.id,
        BatchStartCreate(
            actual_volume_l=Decimal("100"),
            allocations=[BatchAllocationCreate(ingredient_lot_id=second.id, quantity=Decimal("2"))],
        ),
    )
    assert services.lot_balance(db, first.id) == Decimal("10")
    assert services.lot_balance(db, second.id) == Decimal("8")


def test_post_fermentation_recipe_line_is_deferred(db, client):
    master = seed_master_data(db)
    sugar = Ingredient(name="Receptsuiker", category="suiker", unit="g")
    db.add(sugar)
    db.flush()
    db.add(
        BasislijstLine(
            basislijst_version_id=master["version"].id,
            ingredient_id=sugar.id,
            quantity_per_hl=10,
            unit="g",
            post_fermentation=True,
        )
    )
    receive_lot(db, master["ingredient"].id, "MOUT", "100", datetime(2026, 1, 1, tzinfo=timezone.utc))
    sugar_lot = receive_lot(db, sugar.id, "SUGAR", "1000", datetime(2026, 1, 1, tzinfo=timezone.utc), "g")
    batch = services.create_batch(
        db,
        BatchCreate(
            batch_number="DEFERRED",
            beer_id=master["beer_type"].id,
            fermenter_id=master["fermenter"].id,
            planned_volume_hl=Decimal("1"),
            production_date=date(2026, 1, 10),
        ),
    )[0]
    assert db.query(BatchIngredientAllocation).filter_by(batch_id=batch.id).count() == 1
    assert services.lot_balance(db, sugar_lot.id) == Decimal("1000")
    planned, _ = services.plan_batch(
        db,
        BatchCreate(
            batch_number="DEFERRED-CUSTOM",
            beer_id=master["beer_type"].id,
            planned_volume_hl=Decimal("1"),
            production_date=date(2026, 1, 10),
        ),
    )
    sugar_line = db.query(BasislijstLine).filter_by(
        basislijst_version_id=master["version"].id,
        ingredient_id=sugar.id,
    ).one()
    response = client.post(
        f"/api/v1/batches/{planned.id}/start",
        json={
            "actual_volume_l": 100,
            "fermenter_id": master["fermenter"].id,
            "allocations": [
                {
                    "ingredient_lot_id": sugar_lot.id,
                    "quantity": 10,
                    "basislijst_line_id": sugar_line.id,
                }
            ],
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "POST_FERMENTATION_AT_BREWING"
    db.expire_all()
    assert db.query(Batch).filter_by(batch_number="DEFERRED-CUSTOM").one().status == "PLANNED"
    assert services.lot_balance(db, sugar_lot.id) == Decimal("1000")


def test_empty_transfer_updates_tank_and_maintenance(db):
    master = seed_master_data(db)
    batch = make_batch(db, master, "TRANSFER")
    destination = Fermenter(tax_warehouse_id=master["warehouse"].id, name="FV-2", capacity_l=3000)
    db.add(destination)
    db.commit()
    transfer, _ = services.create_transfer(
        db,
        FermenterTransferCreate(
            batch_id=batch.id,
            type="transfer",
            from_fermenter_id=master["fermenter"].id,
            to_fermenter_id=destination.id,
            volume_l=Decimal("100"),
            tank_outcome="EMPTY",
        ),
    )
    assert transfer.tank_outcome == "EMPTY"
    assert services.fermenter_volume(db, master["fermenter"].id) == Decimal("0")
    assert services.fermenter_volume(db, destination.id) == Decimal("100")
    db.refresh(master["fermenter"])
    assert master["fermenter"].cip_required is True
    services.update_fermenter_maintenance(db, master["fermenter"].id, "DONE", "DISINFECTED")
    db.refresh(master["fermenter"])
    assert master["fermenter"].cip_required is False
    assert master["fermenter"].cip_completed_at is not None
    assert master["fermenter"].disinfected_at is not None


def test_measured_loss_is_calculated_and_traceable(db):
    master = seed_master_data(db)
    batch = make_batch(db, master, "LOSS")
    loss = services.create_wip_loss(
        db,
        WipLossCreate(
            batch_id=batch.id,
            fermenter_id=master["fermenter"].id,
            measured_volume_l=Decimal("90"),
            reason="meterverschil",
            reported_by="brouwer",
        ),
    )
    assert loss.quantity == Decimal("10")
    assert loss.stock_movement_id is not None
    movement = db.get(StockMovement, loss.stock_movement_id)
    assert movement.type == "WIP_LOSS"
    assert movement.quantity == Decimal("-10")
    assert services.fermenter_volume(db, master["fermenter"].id) == Decimal("90")
    assert services.fermenter_loss_statistics(db, master["fermenter"].id)["average_per_event_l"] == Decimal("10")


def test_bottle_and_hergisting_consume_packaging_sugar_and_yeast(db):
    master = seed_master_data(db)
    batch = make_batch(db, master, "BOTTLE")
    ingredients = add_bottling_stock(db)
    lot = services.create_finished_good_lot(
        db,
        FinishedGoodLotCreate(
            batch_id=batch.id,
            packaging_code="FLES_33CL",
            lot_code="BOTTLE-001",
            quantity=10,
            hergisting=True,
            manage_stock=True,
        ),
    )
    assert lot.hergisting is True
    assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredients["Fles"].id).one().id) == Decimal("990")
    assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredients["Kroonkurk"].id).one().id) == Decimal("990")
    assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredients["Suiker"].id).one().id) == Decimal("9973.6")
    assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredients["Bottelgist"].id).one().id) == Decimal("9999.835")


def test_vat_without_hergisting_consumes_nothing_but_vat_with_hergisting_consumes_additives(db):
    master = seed_master_data(db)
    batch = make_batch(db, master, "VAT")
    ingredients = add_bottling_stock(db)
    before = {
        name: services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredient.id).one().id)
        for name, ingredient in ingredients.items()
    }
    services.create_finished_good_lot(
        db,
        FinishedGoodLotCreate(
            batch_id=batch.id,
            packaging_code="VAT_20L",
            lot_code="VAT-001",
            quantity=1,
            manage_stock=True,
        ),
    )
    for name, ingredient in ingredients.items():
        assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredient.id).one().id) == before[name]
    services.create_finished_good_lot(
        db,
        FinishedGoodLotCreate(
            batch_id=batch.id,
            packaging_code="VAT_20L",
            lot_code="VAT-002",
            quantity=1,
            hergisting=True,
            manage_stock=True,
        ),
    )
    assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredients["Suiker"].id).one().id) == Decimal("9840")
    assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredients["Bottelgist"].id).one().id) == Decimal("9999")
    assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredients["Fles"].id).one().id) == before["Fles"]
    assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredients["Kroonkurk"].id).one().id) == before["Kroonkurk"]


def test_bulk_entrepot_release_creates_ac4_in_liters(db):
    master = seed_master_data(db)
    batch = make_batch(db, master, "BULK")
    lot = services.create_finished_good_lot(
        db,
        FinishedGoodLotCreate(
            batch_id=batch.id,
            bulk=True,
            volume_l=Decimal("1000"),
            lot_code="BULK-001",
        ),
    )
    assert lot.bulk is True
    assert lot.storage_location_id is not None
    assert db.get(StorageLocation, lot.storage_location_id).name == "Entrepot"
    release, declaration = services.create_release(
        db,
        ReleaseCreate(
            finished_good_lot_id=lot.id,
            release_date=date(2026, 1, 10),
            quantity_l=Decimal("400"),
            bulk=True,
            plato=Decimal("9.4"),
        ),
    )
    assert release.bulk is True
    assert release.quantity_l == Decimal("400")
    assert declaration.lines[0].taxable_liters == 400
    assert declaration.lines[0].packaging_amount == Decimal("0")


def test_optional_aroma_is_consumed_from_its_lot(db):
    master = seed_master_data(db)
    batch = make_batch(db, master, "AROMA")
    add_bottling_stock(db)
    aroma = Ingredient(name="Aroma citrus", category="aroma", unit="g")
    db.add(aroma)
    db.flush()
    aroma_lot = receive_lot(db, aroma.id, "AROMA-LOT", "100", datetime(2026, 1, 1, tzinfo=timezone.utc), "g")
    services.create_finished_good_lot(
        db,
        FinishedGoodLotCreate(
            batch_id=batch.id,
            packaging_code="VAT_20L",
            lot_code="AROMA-001",
            quantity=1,
            manage_stock=True,
            aromas=[BottlingAromaCreate(ingredient_lot_id=aroma_lot.id, quantity_g=Decimal("5"))],
        ),
    )
    assert services.lot_balance(db, aroma_lot.id) == Decimal("95")


def test_workflow_pages_offer_brew_tank_and_bottling_actions(db, client):
    master = seed_master_data(db)
    planned, _ = services.plan_batch(
        db,
        BatchCreate(
            batch_number="UI-WORKFLOW",
            beer_id=master["beer_type"].id,
            planned_volume_hl=Decimal("1"),
            production_date=date(2026, 1, 10),
        ),
    )
    declaration = client.get("/reports/brouwaangifte", params={"beer_id": master["beer_type"].id})
    assert declaration.status_code == 200
    start = client.get(f"/batches/{planned.id}/start")
    assert start.status_code == 200
    assert "Werkelijk gebrouwen volume" in start.text
    assert "allocation_lot_0" in start.text
    tanks = client.get("/fermenters?section=overview")
    assert tanks.status_code == 200
    assert "tank-grid" in tanks.text
    assert "CIP en desinfectie" in tanks.text
    bottling = client.get("/finished-goods?section=lots")
    assert bottling.status_code == 200
    for label in ["Fles 33cl", "Fles 75cl", "Vat 20l", "Vat 30l", "Hergisting ja"]:
        assert label in bottling.text
    assert "8 g suiker per liter" in bottling.text
    assert "25 g bottelgist per 500 l" in bottling.text
    assert client.get("/finished-goods?section=entrepot").status_code == 200


def test_brew_start_ui_confirms_actual_production(db, client):
    master = seed_master_data(db)
    lot = receive_lot(db, master["ingredient"].id, "UI-LOT", "10", datetime(2026, 1, 1, tzinfo=timezone.utc))
    planned, _ = services.plan_batch(
        db,
        BatchCreate(
            batch_number="UI-START",
            beer_id=master["beer_type"].id,
            planned_volume_hl=Decimal("1"),
            production_date=date(2026, 1, 10),
        ),
    )
    page = client.get(f"/batches/{planned.id}/start")
    token = client.cookies.get("brewfather_csrf")
    assert page.status_code == 200
    assert token
    response = client.post(
        f"/ui/batches/{planned.id}/start",
        data={
            "_csrf": token,
            "actual_volume_l": "50",
            "fermenter_id": str(master["fermenter"].id),
            "allocation_lot_0": str(lot.id),
            "allocation_quantity_0": "0.5",
            "allocation_type_0": "MASH",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.expire_all()
    batch = db.query(Batch).filter_by(batch_number="UI-START").one()
    assert batch.status == "IN_PRODUCTION"
    assert batch.actual_volume_l == Decimal("50")
    assert services.lot_balance(db, lot.id) == Decimal("9.5")


def test_brew_rejects_lot_from_another_ingredient(db, client):
    master = seed_master_data(db)
    valid_lot = receive_lot(db, master["ingredient"].id, "MOUT-VALID", "10", datetime(2026, 1, 1, tzinfo=timezone.utc))
    other = Ingredient(name="Hop", category="hop", unit="kg")
    db.add(other)
    db.flush()
    other_lot = receive_lot(db, other.id, "HOP-FOUT", "10", datetime(2026, 1, 1, tzinfo=timezone.utc))
    planned, _ = services.plan_batch(
        db,
        BatchCreate(
            batch_number="UI-LOT-MISMATCH",
            beer_id=master["beer_type"].id,
            fermenter_id=master["fermenter"].id,
            planned_volume_hl=Decimal("1"),
            production_date=date(2026, 1, 10),
        ),
    )
    page = client.get(f"/batches/{planned.id}/start")
    assert page.status_code == 200
    assert valid_lot.lot_code in page.text
    assert other_lot.lot_code not in page.text
    token = client.cookies.get("brewfather_csrf")
    line = db.query(BasislijstLine).filter_by(basislijst_version_id=planned.basislijst_version_id).one()
    response = client.post(
        f"/ui/batches/{planned.id}/start",
        data={
            "_csrf": token,
            "actual_volume_l": "100",
            "fermenter_id": str(master["fermenter"].id),
            "allocation_lot_0": str(other_lot.id),
            "allocation_quantity_0": "1",
            "allocation_line_id_0": str(line.id),
            "allocation_type_0": "MASH",
        },
        follow_redirects=False,
    )
    assert response.status_code == 409
    assert "behoort niet tot het grondstofitem" in response.text
    api_response = client.post(
        f"/api/v1/batches/{planned.id}/start",
        json={
            "actual_volume_l": 100,
            "fermenter_id": master["fermenter"].id,
            "allocations": [
                {
                    "ingredient_lot_id": other_lot.id,
                    "quantity": 1,
                    "ingredient_id": master["ingredient"].id,
                }
            ],
        },
    )
    assert api_response.status_code == 409
    assert api_response.json()["detail"]["code"] == "INGREDIENT_LOT_MISMATCH"
    db.expire_all()
    assert db.query(Batch).filter_by(batch_number="UI-LOT-MISMATCH").one().status == "PLANNED"
    assert services.lot_balance(db, other_lot.id) == Decimal("10")


def test_bottling_ui_uses_selected_packaging_and_defaults(db, client):
    master = seed_master_data(db)
    batch = make_batch(db, master, "UI-BOTTLE")
    ingredients = add_bottling_stock(db)
    page = client.get("/finished-goods?section=lots")
    token = client.cookies.get("brewfather_csrf")
    assert page.status_code == 200
    assert token
    response = client.post(
        "/ui/finished-goods",
        data={
            "_csrf": token,
            "batch_id": str(batch.id),
            "packaging_code": "FLES_33CL",
            "lot_code": "UI-BOTTLE-001",
            "quantity": "2",
            "volume_l": "0.66",
            "tank_outcome": "REMAIN",
            "manage_stock": "true",
            "hergisting": "true",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.expire_all()
    lot = db.query(FinishedGoodLot).filter_by(lot_code="UI-BOTTLE-001").one()
    assert lot.hergisting is True
    assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredients["Fles"].id).one().id) == Decimal("998")
    assert services.lot_balance(db, db.query(IngredientLot).filter_by(ingredient_id=ingredients["Suiker"].id).one().id) == Decimal("9994.72")


def test_bulk_and_release_ui_accept_liters(db, client):
    master = seed_master_data(db)
    batch = make_batch(db, master, "UI-BULK")
    page = client.get("/finished-goods?section=entrepot")
    token = client.cookies.get("brewfather_csrf")
    assert page.status_code == 200
    response = client.post(
        "/ui/finished-goods",
        data={
            "_csrf": token,
            "batch_id": str(batch.id),
            "bulk": "true",
            "manage_stock": "false",
            "volume_l": "1000",
            "lot_code": "UI-BULK-001",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.expire_all()
    lot = db.query(FinishedGoodLot).filter_by(lot_code="UI-BULK-001").one()
    response = client.post(
        "/ui/releases",
        data={
            "_csrf": token,
            "finished_good_lot_id": str(lot.id),
            "release_date": "2026-01-10",
            "quantity_l": "400",
            "bulk": "true",
            "plato": "9.4",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.expire_all()
    release = db.query(ReleaseForConsumption).filter_by(finished_good_lot_id=lot.id).one()
    assert release.quantity_l == Decimal("400")
    assert release.bulk is True


def test_generated_cct_tank_svg_contains_live_information(db, client):
    master = seed_master_data(db)
    master["fermenter"].name = "FV <1> & Co"
    db.commit()
    make_batch(db, master, "SVG-TANK")
    response = client.get(f"/fermenters/{master['fermenter'].id}/image.svg")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert response.headers["cache-control"] == "no-cache"
    root = ElementTree.fromstring(response.content)
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert "FV &lt;1&gt; &amp; Co" in response.text
    assert "SVG-TANK" in response.text
    assert "Bier: Testbier" in response.text
    assert "Batch: SVG-TANK" in response.text
    assert "Volume:" in response.text
    assert "CIP:" in response.text
    assert 'text-anchor="middle"' in response.text
    assert 'x="310"' not in response.text
    page = client.get("/fermenters?section=overview")
    assert page.status_code == 200
    assert 'class="tank-image"' in page.text
    assert "tank-gauge" not in page.text
    assert "main-content-wide" in page.text
    assert f"/fermenters/{master['fermenter'].id}/image.svg?v=workflow-11" in page.text
    stylesheet = client.get("/static/styles.css")
    assert "repeat(auto-fit" in stylesheet.text
    assert "minmax(360px" in stylesheet.text
    assert "repeat(6" not in stylesheet.text
