from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from app.models import (
    BasislijstLine,
    BasislijstVersion,
    BeerType,
    BrewDeclaration,
    Brewery,
    CustomsOffice,
    ExciseRateVersion,
    Fermenter,
    FermenterTransfer,
    Ingredient,
    PackagingRule,
    PackagingType,
    PlatoCategory,
    StockMovement,
    TaxWarehouse,
)
from app.schemas import (
    BatchCreate,
    CustomsOfficeCreate,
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


def test_planned_batch_does_not_consume_stock_until_started(db):
    master = seed_master_data(db)
    receive_stock(db, master["ingredient"].id, "100")
    planned, _ = services.plan_batch(
        db,
        BatchCreate(
            batch_number="PLAN-001",
            beer_id=master["beer_type"].id,
            fermenter_id=master["fermenter"].id,
            planned_volume_hl=Decimal("1"),
            production_date=date.today() + timedelta(days=7),
        ),
    )
    assert planned.status == "PLANNED"
    assert planned.basislijst_version_id == master["version"].id
    assert db.query(BrewDeclaration).filter_by(batch_id=planned.id).one().status == "PLANNED"
    assert db.query(FermenterTransfer).count() == 0
    assert db.query(StockMovement).count() == 1
    started, _ = services.start_batch(db, planned.id)
    assert started.status == "IN_PRODUCTION"
    assert db.query(BrewDeclaration).filter_by(batch_id=planned.id).one().status == "READY"
    assert db.query(FermenterTransfer).count() == 1
    assert db.query(StockMovement).count() == 2


def test_brew_declaration_pdf_contains_planned_batch_and_customs_data(db, client):
    master = seed_master_data(db)
    master["brewery"].contact_person = "Test Brouwmeester"
    master["brewery"].production_location = "Test"
    db.commit()
    services.save_customs_office(
        db,
        CustomsOfficeCreate(
            tax_warehouse_id=master["warehouse"].id,
            name="Douane Testkantoor",
            address="Kantoorstraat 1, 9000 Gent",
            phone="09 123 45 67",
        ),
    )
    production_date = date.today() + timedelta(days=10)
    services.plan_batch(
        db,
        BatchCreate(
            batch_number="PLAN-PDF",
            beer_id=master["beer_type"].id,
            basislijst_version_id=master["version"].id,
            fermenter_id=master["fermenter"].id,
            planned_volume_hl=Decimal("2"),
            production_date=production_date,
            mash_start_at=datetime.combine(production_date, datetime.min.time()).replace(hour=8, minute=30),
            wort_at=datetime.combine(production_date, datetime.min.time()).replace(hour=11),
            production_end_at=datetime.combine(production_date, datetime.min.time()).replace(hour=16, minute=45),
            remarks="Officiële testopmerking",
        ),
    )
    page = client.get("/reports/brouwaangifte", params={"beer_id": master["beer_type"].id})
    assert page.status_code == 200
    assert "PLAN-PDF" in page.text
    assert "Douane Testkantoor" in page.text
    response = client.get("/reports/brouwaangifte/pdf", params={"beer_id": master["beer_type"].id})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.content.startswith(b"%PDF")
    assert "brouwaangifte" in response.headers["content-disposition"]
    data = services.brew_declaration_data(db, master["beer_type"].id)
    assert data["brewery"].contact_person == "Test Brouwmeester"
    assert data["batches"][0].mash_start_at.hour == 8
    assert data["batches"][0].remarks == "Officiële testopmerking"
    assert client.get("/reports/verliezen").status_code == 200


def test_configuration_ui_stores_brewery_warehouse_and_customs_office(db, client):
    response = client.post(
        "/ui/breweries",
        data={
            "name": "UI Brouwerij",
            "enterprise_number": "BE0123456789",
            "address": "Brouwstraat 1, België",
            "annual_production_hl": "100",
            "independent_small_brewery": "true",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    brewery = db.query(Brewery).filter_by(name="UI Brouwerij").one()
    assert brewery.independent_small_brewery is True
    response = client.post(
        f"/ui/breweries/{brewery.id}",
        data={
            "name": "UI Brouwerij",
            "enterprise_number": "BE0123456789",
            "address": "Brouwstraat 1, België",
            "contact_person": "UI Brouwmeester",
            "production_location": "Gent",
            "annual_production_hl": "100",
            "independent_small_brewery": "true",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.refresh(brewery)
    assert brewery.contact_person == "UI Brouwmeester"
    assert brewery.production_location == "Gent"
    response = client.post(
        "/ui/tax-warehouses",
        data={
            "brewery_id": str(brewery.id),
            "permit_number": "BE-TW-UI",
            "status": "ACTIVE",
            "valid_from": "2026-01-01",
            "customs_office_name": "UI Douane",
            "customs_office_address": "Douanestraat 2, Brussel",
            "customs_office_phone": "02 123 45 67",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    warehouse = db.query(TaxWarehouse).filter_by(permit_number="BE-TW-UI").one()
    assert warehouse.customs_office.name == "UI Douane"
    response = client.post(
        "/ui/customs-offices",
        data={
            "tax_warehouse_id": str(warehouse.id),
            "name": "UI Douane",
            "address": "Douanestraat 2, Brussel",
            "phone": "02 987 65 43",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.expire_all()
    assert db.query(CustomsOffice).filter_by(tax_warehouse_id=warehouse.id).one().phone == "02 987 65 43"
    assert client.get("/configuration").status_code == 200


def test_beer_plato_can_be_updated_and_used_in_declaration(db, client):
    master = seed_master_data(db)
    master["beer_type"].plato = None
    db.commit()
    response = client.post(
        f"/ui/beers/{master['beer_type'].id}",
        data={"plato": "12.5", "brewing_yield": "80"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.refresh(master["beer_type"])
    assert master["beer_type"].plato == Decimal("12.5")
    data = services.brew_declaration_data(db, master["beer_type"].id)
    assert data["plato"] == Decimal("12.5")
    assert data["plato_missing"] is False
    page = client.get("/reports/brouwaangifte", params={"beer_id": master["beer_type"].id})
    assert page.status_code == 200
    assert "12.5" in page.text


def test_batch_times_default_and_keep_manual_values(db):
    master = seed_master_data(db)
    start = datetime(2026, 2, 1, 8, 0)
    planned, _ = services.plan_batch(
        db,
        BatchCreate(
            batch_number="TIME-AUTO",
            beer_id=master["beer_type"].id,
            fermenter_id=master["fermenter"].id,
            planned_volume_hl=Decimal("0.1"),
            production_date=start.date(),
            mash_start_at=start,
        ),
    )
    assert planned.wort_at == start + timedelta(hours=1)
    assert planned.production_end_at == start + timedelta(hours=8)
    manual_wort = start + timedelta(hours=2)
    manual_end = start + timedelta(hours=10)
    manual, _ = services.plan_batch(
        db,
        BatchCreate(
            batch_number="TIME-MANUAL",
            beer_id=master["beer_type"].id,
            fermenter_id=master["fermenter"].id,
            planned_volume_hl=Decimal("0.1"),
            production_date=start.date(),
            mash_start_at=start,
            wort_at=manual_wort,
            production_end_at=manual_end,
        ),
    )
    assert manual.wort_at == manual_wort
    assert manual.production_end_at == manual_end
