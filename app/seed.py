from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import (
    BasislijstLine,
    BasislijstVersion,
    Batch,
    Beer,
    Brewery,
    Customer,
    ExciseRateVersion,
    Fermenter,
    Ingredient,
    IngredientLot,
    PackagingRule,
    PackagingType,
    PlatoCategory,
    StorageLocation,
    TaxWarehouse,
)
from app.schemas import (
    BatchCreate,
    FinishedGoodLotCreate,
    IngredientLotCreate,
    ReleaseCreate,
)
from app import services


def seed_demo(db: Session) -> None:
    if db.query(Batch).filter_by(batch_number="DEMO-001").first():
        return

    brewery = db.query(Brewery).filter_by(name="Demo Brouwerij").first()
    if brewery is None:
        brewery = Brewery(
            name="Demo Brouwerij",
            enterprise_number="DEMO-001",
            address="Demo straat 1, België",
            annual_production_hl=1000,
            independent_small_brewery=False,
        )
        db.add(brewery)
        db.flush()

    warehouse = db.query(TaxWarehouse).filter_by(permit_number="DEMO-TW-001").first()
    if warehouse is None:
        warehouse = TaxWarehouse(
            brewery_id=brewery.id,
            permit_number="DEMO-TW-001",
            status="ACTIVE",
            valid_from=date(2020, 1, 1),
        )
        db.add(warehouse)
        db.flush()

    if db.query(StorageLocation).filter_by(tax_warehouse_id=warehouse.id, name="Productieruimte").first() is None:
        db.add(StorageLocation(tax_warehouse_id=warehouse.id, name="Productieruimte", type="PRODUCTION"))

    fermenter = db.query(Fermenter).filter_by(tax_warehouse_id=warehouse.id, name="DEMO-FV-1").first()
    if fermenter is None:
        fermenter = Fermenter(
            tax_warehouse_id=warehouse.id,
            name="DEMO-FV-1",
            capacity_l=Decimal("10000"),
            headspace_percent=Decimal("30"),
            serial_number="DEMO-FV-1",
        )
        db.add(fermenter)
        db.flush()

    ingredients = {}
    for name, category, unit in [
        ("Demo Mout", "mout", "kg"),
        ("Demo Hop", "hop", "kg"),
        ("Demo Gist", "gist", "kg"),
    ]:
        ingredient = db.query(Ingredient).filter_by(name=name).first()
        if ingredient is None:
            ingredient = Ingredient(
                name=name,
                category=category,
                unit=unit,
                min_stock=0,
                fermentable=services.fermentable_for_category(category, name),
            )
            db.add(ingredient)
            db.flush()
        ingredients[name] = ingredient

    beer = db.query(Beer).filter_by(name="Demo Blond").first()
    if beer is None:
        beer = Beer(name="Demo Blond", description="Demobier voor traceerbaarheid", plato=Decimal("9.4"))
        db.add(beer)
        db.flush()

    version = db.query(BasislijstVersion).filter_by(beer_id=beer.id, version_number="1.0").first()
    if version is None:
        version = BasislijstVersion(
            beer_id=beer.id,
            version_number="1.0",
            status="ACTIVE",
            effective_from=date(2020, 1, 1),
            document_reference="DEMO-BASISLIJST",
        )
        db.add(version)
        db.flush()
        for ingredient, quantity, unit in [
            (ingredients["Demo Mout"], Decimal("20"), "kg"),
            (ingredients["Demo Hop"], Decimal("0.1"), "kg"),
            (ingredients["Demo Gist"], Decimal("0.5"), "kg"),
        ]:
            db.add(
                BasislijstLine(
                    basislijst_version_id=version.id,
                    ingredient_id=ingredient.id,
                    quantity_per_hl=quantity,
                    unit=unit,
                )
            )

    packaging = db.query(PackagingType).filter_by(name="Demo Fles 25cl").first()
    if packaging is None:
        packaging = PackagingType(
            name="Demo Fles 25cl",
            unit_volume_l=Decimal("0.25"),
            individual_packaging=True,
            reusable=False,
        )
        db.add(packaging)
        db.flush()

    if db.query(ExciseRateVersion).filter_by(rate_type="STANDARD", effective_from=date(2020, 1, 1)).first() is None:
        db.add(
            ExciseRateVersion(
                effective_from=date(2020, 1, 1),
                rate_type="STANDARD",
                ordinary_rate=Decimal("0.7933"),
                special_rate=Decimal("1.2110"),
                source_reference="DEMO - verifieer actuele wettelijke tarieven",
            )
        )

    if db.query(PlatoCategory).filter_by(min_plato=9, max_plato=10, effective_from=date(2020, 1, 1)).first() is None:
        db.add(
            PlatoCategory(
                min_plato=Decimal("9"),
                max_plato=Decimal("10"),
                category_plato=Decimal("10"),
                effective_from=date(2020, 1, 1),
            )
        )

    if db.query(PackagingRule).filter_by(packaging_type_id=packaging.id, rule_type="STANDARD").first() is None:
        db.add(
            PackagingRule(
                packaging_type_id=packaging.id,
                rule_type="STANDARD",
                rate_eur_per_hl=Decimal("9.86"),
                effective_from=date(2020, 1, 1),
            )
        )

    if db.query(Customer).filter_by(name="Demo Klant").first() is None:
        db.add(Customer(name="Demo Klant", address="Demo klantstraat 1, België"))

    db.commit()

    for name, lot_code, quantity in [
        ("Demo Mout", "DEMO-MOUT-001", Decimal("1000")),
        ("Demo Hop", "DEMO-HOP-001", Decimal("100")),
        ("Demo Gist", "DEMO-GIST-001", Decimal("100")),
    ]:
        ingredient = ingredients[name]
        if db.query(IngredientLot).filter_by(ingredient_id=ingredient.id, lot_code=lot_code).first() is None:
            services.receive_ingredient_lot(
                db,
                IngredientLotCreate(
                    ingredient_id=ingredient.id,
                    lot_code=lot_code,
                    quantity=quantity,
                    unit=ingredient.unit,
                ),
            )

    batch = services.create_batch(
        db,
        BatchCreate(
            batch_number="DEMO-001",
            beer_id=beer.id,
            basislijst_version_id=version.id,
            fermenter_id=fermenter.id,
            planned_volume_hl=Decimal("1"),
            production_date=date(2024, 1, 1),
        ),
    )[0]
    finished = services.create_finished_good_lot(
        db,
        FinishedGoodLotCreate(
            batch_id=batch.id,
            packaging_type_id=packaging.id,
            lot_code="DEMO-FG-001",
            quantity=400,
            tank_outcome="EMPTY",
        ),
    )
    services.create_release(
        db,
        ReleaseCreate(
            finished_good_lot_id=finished.id,
            release_date=date(2024, 1, 1),
            quantity=400,
            plato=Decimal("9.4"),
        ),
    )


def main() -> None:
    db = SessionLocal()
    try:
        seed_demo(db)
        print("Demo data is geladen.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
