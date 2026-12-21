from datetime import date
from decimal import Decimal

import pytest

from app.models import (
    BasislijstLine,
    BasislijstVersion,
    BeerType,
    Brewery,
    ExciseRateVersion,
    Fermenter,
    Ingredient,
    PackagingRule,
    PackagingType,
    PlatoCategory,
    TaxWarehouse,
)
from app.schemas import (
    BatchCreate,
    FinishedGoodLotCreate,
    IngredientLotCreate,
    ReleaseCreate,
    WipLossCreate,
)
from app import services


def seed_master_data(db, capacity_l=3000):
    brewery = Brewery(name="Testbrouwerij", annual_production_hl=1000, independent_small_brewery=False)
    db.add(brewery)
    db.flush()
    warehouse = TaxWarehouse(
        brewery_id=brewery.id,
        permit_number="TW-TEST",
        status="ACTIVE",
        valid_from=date(2020, 1, 1),
    )
    db.add(warehouse)
    db.flush()
    fermenter = Fermenter(tax_warehouse_id=warehouse.id, name="FV-1", capacity_l=capacity_l)
    ingredient = Ingredient(name="Mout", category="mout", unit="kg")
    beer_type = BeerType(name="Testbier", plato=9.4)
    db.add_all([fermenter, ingredient, beer_type])
    db.flush()
    version = BasislijstVersion(
        beer_type_id=beer_type.id,
        version_number="1.0",
        status="ACTIVE",
        effective_from=date(2020, 1, 1),
    )
    db.add(version)
    db.flush()
    db.add(
        BasislijstLine(
            basislijst_version_id=version.id,
            ingredient_id=ingredient.id,
            quantity_per_hl=1,
            unit="kg",
        )
    )
    packaging = PackagingType(name="Fles 25cl", unit_volume_l=Decimal("0.25"), individual_packaging=True, reusable=False)
    db.add(packaging)
    db.flush()
    db.add(
        ExciseRateVersion(
            effective_from=date(2020, 1, 1),
            rate_type="STANDARD",
            ordinary_rate=Decimal("0.7933"),
            special_rate=Decimal("1.2110"),
            source_reference="test",
        )
    )
    db.add(
        PlatoCategory(
            min_plato=9,
            max_plato=10,
            category_plato=10,
            effective_from=date(2020, 1, 1),
        )
    )
    db.add(
        PackagingRule(
            packaging_type_id=packaging.id,
            rule_type="STANDARD",
            rate_eur_per_hl=Decimal("9.86"),
            effective_from=date(2020, 1, 1),
        )
    )
    db.commit()
    return {
        "brewery": brewery,
        "warehouse": warehouse,
        "fermenter": fermenter,
        "ingredient": ingredient,
        "beer_type": beer_type,
        "version": version,
        "packaging": packaging,
    }


def receive_stock(db, ingredient_id, quantity="1000"):
    return services.receive_ingredient_lot(
        db,
        IngredientLotCreate(
            ingredient_id=ingredient_id,
            lot_code="LOT-001",
            quantity=Decimal(quantity),
            unit="kg",
        ),
    )


def create_test_batch(db, master, planned_hl="21", batch_number="B-001"):
    return services.create_batch(
        db,
        BatchCreate(
            batch_number=batch_number,
            beer_type_id=master["beer_type"].id,
            basislijst_version_id=master["version"].id,
            fermenter_id=master["fermenter"].id,
            planned_volume_hl=Decimal(planned_hl),
            production_date=date(2024, 1, 1),
        ),
    )


def test_batch_traceability_and_ac4_calculation(db):
    master = seed_master_data(db)
    lot = receive_stock(db, master["ingredient"].id, "100")
    batch, warnings = create_test_batch(db, master)
    assert warnings == []
    finished = services.create_finished_good_lot(
        db,
        FinishedGoodLotCreate(
            batch_id=batch.id,
            packaging_type_id=master["packaging"].id,
            lot_code="FG-001",
            quantity=8394,
        ),
    )
    release, declaration = services.create_release(
        db,
        ReleaseCreate(
            finished_good_lot_id=finished.id,
            release_date=date(2024, 1, 1),
            quantity=8394,
            plato=Decimal("9.4"),
        ),
    )
    line = declaration.lines[0]
    assert line.taxable_liters == 2098
    assert line.taxable_hl == Decimal("20.98")
    assert line.hl_plato == 209
    assert line.ordinary_amount == Decimal("165.80")
    assert line.special_amount == Decimal("253.10")
    assert line.packaging_amount == Decimal("206.86")
    assert line.total_amount == Decimal("625.76")
    assert declaration.payment_due_date == date(2024, 1, 11)
    trace = services.trace_ingredient_lot(db, lot.id)
    assert trace["batches"] == [batch.batch_number]
    assert trace["finished_good_lots"] == [finished.lot_code]
    backward = services.trace_finished_good_lot(db, finished.id)
    assert backward["ingredient_lots"][0]["ingredient_lot_id"] == lot.id


def test_overfill_warning_and_configurable_limit(db):
    master = seed_master_data(db, capacity_l=1000)
    receive_stock(db, master["ingredient"].id, "100")
    batch, warnings = create_test_batch(db, master, planned_hl="11")
    assert batch.id is not None
    assert warnings[0]["code"] == "FERMENTER_OVERFILL_WARNING"
    assert services.fermenter_volume(db, master["fermenter"].id) == Decimal("1100")
    services.set_overfill_percent(db, Decimal("10"), updated_by="test")
    with pytest.raises(services.BusinessRuleError) as error:
        create_test_batch(db, master, planned_hl="11", batch_number="B-002")
    assert error.value.code == "FERMENTER_CAPACITY_EXCEEDED"


def test_exact_overfill_maximum_is_allowed(db):
    master = seed_master_data(db, capacity_l=1000)
    receive_stock(db, master["ingredient"].id, "100")
    _, warnings = create_test_batch(db, master, planned_hl="12")
    assert warnings[0]["code"] == "FERMENTER_OVERFILL_WARNING"
    with pytest.raises(services.BusinessRuleError) as error:
        create_test_batch(db, master, planned_hl="0.01", batch_number="B-002")
    assert error.value.code == "FERMENTER_CAPACITY_EXCEEDED"


def test_wip_loss_reduces_fermenter_volume(db):
    master = seed_master_data(db)
    receive_stock(db, master["ingredient"].id, "100")
    batch, _ = create_test_batch(db, master)
    loss = services.create_wip_loss(
        db,
        WipLossCreate(
            batch_id=batch.id,
            fermenter_id=master["fermenter"].id,
            quantity_l=Decimal("100"),
            reason="test loss",
            reported_by="tester",
        ),
    )
    assert loss.id is not None
    assert services.fermenter_volume(db, master["fermenter"].id) == Decimal("2000")


def test_settings_api(client):
    response = client.put("/api/v1/settings/fermenter-overfill", json={"value": "25", "updated_by": "test"})
    assert response.status_code == 200
    assert response.json()["value"] == "25.0" or response.json()["value"] == "25"
    response = client.get("/api/v1/settings/fermenter-overfill")
    assert response.status_code == 200
    assert response.json()["value"] in {"25", "25.0"}


def test_api_operational_flow(client, db):
    master = seed_master_data(db)
    response = client.post(
        "/api/v1/ingredient-lots",
        json={
            "ingredient_id": master["ingredient"].id,
            "lot_code": "API-LOT",
            "quantity": "100",
            "unit": "kg",
        },
    )
    assert response.status_code == 201
    response = client.post(
        "/api/v1/batches",
        json={
            "batch_number": "API-BATCH",
            "beer_type_id": master["beer_type"].id,
            "basislijst_version_id": master["version"].id,
            "fermenter_id": master["fermenter"].id,
            "planned_volume_hl": "21",
            "production_date": "2024-01-01",
        },
    )
    assert response.status_code == 201
    batch_id = response.json()["batch"]["id"]
    response = client.post(
        "/api/v1/finished-good-lots",
        json={
            "batch_id": batch_id,
            "packaging_type_id": master["packaging"].id,
            "lot_code": "API-FINISHED",
            "quantity": 8394,
        },
    )
    assert response.status_code == 201
    finished_id = response.json()["id"]
    response = client.post(
        "/api/v1/releases",
        json={
            "finished_good_lot_id": finished_id,
            "release_date": "2024-01-01",
            "quantity": 8394,
            "plato": "9.4",
        },
    )
    assert response.status_code == 201
    line = response.json()["excise_declaration"]["lines"][0]
    assert line["taxable_liters"] == 2098
    assert line["hl_plato"] == 209
    assert line["total_amount"] == "625.76"
