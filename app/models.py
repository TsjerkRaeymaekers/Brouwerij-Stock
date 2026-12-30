from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship, synonym

from app.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Brewery(Base):
    __tablename__ = "breweries"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    enterprise_number = Column(String(50))
    address = Column(String(500))
    contact_person = Column(String(200))
    production_location = Column(String(200))
    annual_production_hl = Column(Numeric(14, 2), nullable=False, default=0)
    independent_small_brewery = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    tax_warehouses = relationship("TaxWarehouse", back_populates="brewery")


class TaxWarehouse(Base):
    __tablename__ = "tax_warehouses"
    id = Column(Integer, primary_key=True)
    brewery_id = Column(ForeignKey("breweries.id"), nullable=False)
    permit_number = Column(String(100), nullable=False, unique=True)
    status = Column(String(30), nullable=False, default="ACTIVE")
    valid_from = Column(Date, nullable=False)
    valid_to = Column(Date)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    brewery = relationship("Brewery", back_populates="tax_warehouses")
    customs_office = relationship(
        "CustomsOffice",
        back_populates="tax_warehouse",
        uselist=False,
        cascade="all, delete-orphan",
    )


class CustomsOffice(Base):
    __tablename__ = "customs_offices"
    id = Column(Integer, primary_key=True)
    tax_warehouse_id = Column(ForeignKey("tax_warehouses.id"), nullable=False, unique=True)
    name = Column(String(200), nullable=False)
    address = Column(String(500), nullable=False)
    phone = Column(String(100))
    email = Column(String(200))
    reference = Column(String(100))
    tax_warehouse = relationship("TaxWarehouse", back_populates="customs_office")


class StorageLocation(Base):
    __tablename__ = "storage_locations"
    id = Column(Integer, primary_key=True)
    tax_warehouse_id = Column(ForeignKey("tax_warehouses.id"), nullable=False)
    name = Column(String(200), nullable=False)
    type = Column(String(50), nullable=False, default="STORAGE")


class Fermenter(Base):
    __tablename__ = "fermenters"
    id = Column(Integer, primary_key=True)
    tax_warehouse_id = Column(ForeignKey("tax_warehouses.id"), nullable=False)
    name = Column(String(200), nullable=False)
    capacity_l = Column(Numeric(14, 3), nullable=False)
    headspace_percent = Column(Numeric(5, 2), nullable=False, default=30)
    serial_number = Column(String(100))
    cip_required = Column(Boolean, nullable=False, default=False)
    cip_completed_at = Column(DateTime(timezone=True))
    disinfected_at = Column(DateTime(timezone=True))
    last_emptied_at = Column(DateTime(timezone=True))


class Equipment(Base):
    __tablename__ = "equipment"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    type = Column(String(50), nullable=False)
    capacity = Column(Numeric(14, 3))
    serial_number = Column(String(100))


class Ingredient(Base):
    __tablename__ = "ingredients"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    category = Column(String(100), nullable=False)
    unit = Column(String(20), nullable=False)
    min_stock = Column(Numeric(14, 6), nullable=False, default=0)
    fermentable = Column(Boolean, nullable=False, default=False)
    aliases = relationship("IngredientAlias", back_populates="ingredient", cascade="all, delete-orphan")


class Supplier(Base):
    __tablename__ = "suppliers"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    address = Column(String(500))


class IngredientAlias(Base):
    __tablename__ = "ingredient_aliases"
    id = Column(Integer, primary_key=True)
    ingredient_id = Column(ForeignKey("ingredients.id"), nullable=False)
    alias_name = Column(String(200), nullable=False)
    normalized_name = Column(String(200), nullable=False)
    supplier_id = Column(ForeignKey("suppliers.id"))
    source = Column(String(30), nullable=False, default="MANUAL")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    ingredient = relationship("Ingredient", back_populates="aliases")
    supplier = relationship("Supplier")


class IncomingDocument(Base):
    __tablename__ = "incoming_documents"
    id = Column(Integer, primary_key=True)
    document_type = Column(String(50), nullable=False, default="DELIVERY_NOTE")
    supplier_id = Column(ForeignKey("suppliers.id"))
    delivery_note_number = Column(String(100))
    file_name = Column(String(255), nullable=False)
    content_type = Column(String(100), nullable=False)
    file_data = Column(LargeBinary, nullable=False)
    status = Column(String(30), nullable=False, default="UPLOADED")
    extracted_data = Column(JSON)
    error_message = Column(Text)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    lots = relationship("IngredientLot", back_populates="incoming_document")
    receipts = relationship("Receipt", back_populates="incoming_document")


class IngredientLot(Base):
    __tablename__ = "ingredient_lots"
    __table_args__ = (UniqueConstraint("ingredient_id", "lot_code", name="uq_ingredient_lot"),)
    id = Column(Integer, primary_key=True)
    ingredient_id = Column(ForeignKey("ingredients.id"), nullable=False)
    supplier_id = Column(ForeignKey("suppliers.id"))
    incoming_document_id = Column(ForeignKey("incoming_documents.id"))
    lot_code = Column(String(100), nullable=False)
    expiry_date = Column(Date)
    received_at = Column(DateTime(timezone=True))
    status = Column(String(30), nullable=False, default="ACTIVE")
    incoming_document = relationship("IncomingDocument", back_populates="lots")


class Invoice(Base):
    __tablename__ = "invoices"
    id = Column(Integer, primary_key=True)
    supplier_id = Column(ForeignKey("suppliers.id"), nullable=False)
    invoice_number = Column(String(100), nullable=False, unique=True)
    invoice_date = Column(Date, nullable=False)
    status = Column(String(30), nullable=False, default="RECEIVED")


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    id = Column(Integer, primary_key=True)
    invoice_id = Column(ForeignKey("invoices.id"), nullable=False)
    ingredient_id = Column(ForeignKey("ingredients.id"))
    description = Column(String(500), nullable=False)
    quantity = Column(Numeric(14, 6), nullable=False)
    unit_price = Column(Numeric(14, 2), nullable=False, default=0)


class Receipt(Base):
    __tablename__ = "receipts"
    id = Column(Integer, primary_key=True)
    invoice_line_id = Column(ForeignKey("invoice_lines.id"))
    ingredient_lot_id = Column(ForeignKey("ingredient_lots.id"), nullable=False)
    incoming_document_id = Column(ForeignKey("incoming_documents.id"))
    received_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    quantity = Column(Numeric(14, 6), nullable=False)
    unit = Column(String(20), nullable=False)
    incoming_document = relationship("IncomingDocument", back_populates="receipts")


class Beer(Base):
    __tablename__ = "beer_types"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False, unique=True)
    description = Column(Text)
    plato = Column(Numeric(5, 2))
    brewing_yield = Column(Numeric(5, 2))
    basislijst_versions = relationship("BasislijstVersion", back_populates="beer")
    batches = relationship("Batch", back_populates="beer")


BeerType = Beer


class BasislijstVersion(Base):
    __tablename__ = "basislijst_versions"
    __table_args__ = (UniqueConstraint("beer_type_id", "version_number", name="uq_basislijst_version"),)
    id = Column(Integer, primary_key=True)
    beer_id = Column("beer_type_id", ForeignKey("beer_types.id"), nullable=False)
    beer_type_id = synonym("beer_id")
    version_number = Column(String(50), nullable=False)
    status = Column(String(30), nullable=False, default="DRAFT")
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date)
    submitted_at = Column(DateTime(timezone=True))
    document_reference = Column(String(200))
    brewfather_recipe_id = Column(String(100))
    brewfather_version_id = Column(String(100))
    brewfather_version_number = Column(String(100))
    brewfather_revision = Column(String(100))
    brewfather_content_hash = Column(String(64))
    brewfather_warning = Column(JSON)
    brewfather_checked_at = Column(DateTime(timezone=True))
    beer = relationship("Beer", back_populates="basislijst_versions")
    lines = relationship("BasislijstLine", back_populates="version", cascade="all, delete-orphan")


class BasislijstLine(Base):
    __tablename__ = "basislijst_lines"
    id = Column(Integer, primary_key=True)
    basislijst_version_id = Column(ForeignKey("basislijst_versions.id"), nullable=False)
    ingredient_id = Column(ForeignKey("ingredients.id"), nullable=False)
    quantity_per_hl = Column(Numeric(14, 6), nullable=False)
    unit = Column(String(20), nullable=False)
    post_fermentation = Column(Boolean, nullable=False, default=False)
    version = relationship("BasislijstVersion", back_populates="lines")


class Batch(Base):
    __tablename__ = "batches"
    id = Column(Integer, primary_key=True)
    batch_number = Column(String(100), nullable=False, unique=True)
    beer_id = Column("beer_type_id", ForeignKey("beer_types.id"), nullable=False)
    beer_type_id = synonym("beer_id")
    basislijst_version_id = Column(ForeignKey("basislijst_versions.id"), nullable=False)
    fermenter_id = Column(ForeignKey("fermenters.id"), nullable=True)
    planned_volume_hl = Column(Numeric(14, 3), nullable=False)
    actual_volume_l = Column(Numeric(14, 3))
    production_date = Column(Date, nullable=False)
    mash_start_at = Column(DateTime(timezone=True))
    wort_at = Column(DateTime(timezone=True))
    production_end_at = Column(DateTime(timezone=True))
    production_started_at = Column(DateTime(timezone=True))
    remarks = Column(Text)
    status = Column(String(30), nullable=False, default="DRAFT")
    final_plato = Column(Numeric(5, 2))
    abv = Column(Numeric(5, 2))
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    beer = relationship("Beer", back_populates="batches")
    ingredient_allocations = relationship("BatchIngredientAllocation", back_populates="batch")
    transfers = relationship("FermenterTransfer", back_populates="batch")


class BrewDeclaration(Base):
    __tablename__ = "brew_declarations"
    id = Column(Integer, primary_key=True)
    batch_id = Column(ForeignKey("batches.id"), nullable=False, unique=True)
    declaration_number = Column(String(100), nullable=False, unique=True)
    status = Column(String(30), nullable=False, default="READY")
    submitted_at = Column(DateTime(timezone=True))
    document_reference = Column(String(200))


class BatchIngredientAllocation(Base):
    __tablename__ = "batch_ingredient_allocations"
    id = Column(Integer, primary_key=True)
    batch_id = Column(ForeignKey("batches.id"), nullable=False)
    ingredient_lot_id = Column(ForeignKey("ingredient_lots.id"), nullable=False)
    quantity = Column(Numeric(14, 6), nullable=False)
    unit = Column(String(20), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    addition_type = Column(String(30), nullable=False, default="MASH")
    batch = relationship("Batch", back_populates="ingredient_allocations")


class FermenterTransfer(Base):
    __tablename__ = "fermenter_transfers"
    id = Column(Integer, primary_key=True)
    batch_id = Column(ForeignKey("batches.id"), nullable=False)
    from_fermenter_id = Column(ForeignKey("fermenters.id"))
    to_fermenter_id = Column(ForeignKey("fermenters.id"))
    type = Column(String(30), nullable=False)
    volume_l = Column(Numeric(14, 3), nullable=False)
    occurred_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    finished_good_lot_id = Column(ForeignKey("finished_good_lots.id"))
    tank_outcome = Column(String(20), nullable=False, default="REMAIN")
    reference = Column(String(200))
    batch = relationship("Batch", back_populates="transfers")


class BatchEquipment(Base):
    __tablename__ = "batch_equipment"
    id = Column(Integer, primary_key=True)
    batch_id = Column(ForeignKey("batches.id"), nullable=False)
    equipment_id = Column(ForeignKey("equipment.id"), nullable=False)
    start_date = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    end_date = Column(DateTime(timezone=True))


class PackagingType(Base):
    __tablename__ = "packaging_types"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False, unique=True)
    unit_volume_l = Column(Numeric(14, 3), nullable=False)
    individual_packaging = Column(Boolean, nullable=False, default=True)
    reusable = Column(Boolean, nullable=False, default=False)


class FinishedGoodLot(Base):
    __tablename__ = "finished_good_lots"
    id = Column(Integer, primary_key=True)
    batch_id = Column(ForeignKey("batches.id"), nullable=False)
    packaging_type_id = Column(ForeignKey("packaging_types.id"), nullable=False)
    storage_location_id = Column(ForeignKey("storage_locations.id"))
    lot_code = Column(String(100), nullable=False, unique=True)
    quantity = Column(Integer, nullable=False)
    unit_volume_l = Column(Numeric(14, 3), nullable=False)
    recognition_reference = Column(String(200))
    status = Column(String(30), nullable=False, default="AVAILABLE")
    tank_outcome = Column(String(20), nullable=False, default="REMAIN")
    hergisting = Column(Boolean, nullable=False, default=False)
    bulk = Column(Boolean, nullable=False, default=False)
    produced_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)


class ReleaseForConsumption(Base):
    __tablename__ = "release_for_consumptions"
    id = Column(Integer, primary_key=True)
    finished_good_lot_id = Column(ForeignKey("finished_good_lots.id"), nullable=False)
    storage_location_id = Column(ForeignKey("storage_locations.id"))
    release_date = Column(Date, nullable=False)
    quantity = Column(Integer, nullable=False)
    quantity_l = Column(Numeric(14, 3))
    bulk = Column(Boolean, nullable=False, default=False)
    destination_country = Column(String(2), nullable=False, default="BE")
    plato_measured = Column(Numeric(5, 2), nullable=False)
    status = Column(String(30), nullable=False, default="READY")
    created_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)


class ExciseRateVersion(Base):
    __tablename__ = "excise_rate_versions"
    id = Column(Integer, primary_key=True)
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date)
    rate_type = Column(String(30), nullable=False, default="STANDARD")
    production_max_hl = Column(Numeric(14, 2))
    ordinary_rate = Column(Numeric(14, 6))
    special_rate = Column(Numeric(14, 6))
    total_rate = Column(Numeric(14, 6))
    source_reference = Column(String(500))


class PlatoCategory(Base):
    __tablename__ = "plato_categories"
    id = Column(Integer, primary_key=True)
    min_plato = Column(Numeric(5, 2), nullable=False)
    max_plato = Column(Numeric(5, 2), nullable=False)
    category_plato = Column(Numeric(5, 2), nullable=False)
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date)


class PackagingRule(Base):
    __tablename__ = "packaging_rules"
    id = Column(Integer, primary_key=True)
    packaging_type_id = Column(ForeignKey("packaging_types.id"), nullable=False)
    rule_type = Column(String(30), nullable=False, default="STANDARD")
    rate_eur_per_hl = Column(Numeric(14, 6), nullable=False)
    recognition_required = Column(Boolean, nullable=False, default=False)
    effective_from = Column(Date, nullable=False)
    effective_to = Column(Date)


class ExciseDeclaration(Base):
    __tablename__ = "excise_declarations"
    id = Column(Integer, primary_key=True)
    release_for_consumption_id = Column(ForeignKey("release_for_consumptions.id"), nullable=False, unique=True)
    ac4_number = Column(String(100), unique=True)
    status = Column(String(30), nullable=False, default="DRAFT")
    declared_at = Column(DateTime(timezone=True))
    payment_due_date = Column(Date, nullable=False)
    paid_at = Column(DateTime(timezone=True))
    total_amount = Column(Numeric(14, 2), nullable=False, default=0)
    document_reference = Column(String(200))
    lines = relationship("ExciseDeclarationLine", back_populates="declaration", cascade="all, delete-orphan")


class ExciseDeclarationLine(Base):
    __tablename__ = "excise_declaration_lines"
    id = Column(Integer, primary_key=True)
    excise_declaration_id = Column(ForeignKey("excise_declarations.id"), nullable=False)
    taxable_liters = Column(Integer, nullable=False)
    taxable_hl = Column(Numeric(14, 2), nullable=False)
    plato_category = Column(Numeric(5, 2), nullable=False)
    hl_plato = Column(Integer, nullable=False)
    rate_version_id = Column(ForeignKey("excise_rate_versions.id"), nullable=False)
    ordinary_rate = Column(Numeric(14, 6))
    special_rate = Column(Numeric(14, 6))
    total_rate = Column(Numeric(14, 6))
    ordinary_amount = Column(Numeric(14, 2))
    special_amount = Column(Numeric(14, 2))
    packaging_amount = Column(Numeric(14, 2), nullable=False, default=0)
    total_amount = Column(Numeric(14, 2), nullable=False)
    warning_code = Column(String(100))
    declaration = relationship("ExciseDeclaration", back_populates="lines")


class StockMovement(Base):
    __tablename__ = "stock_movements"
    __table_args__ = (
        CheckConstraint(
            "(ingredient_lot_id IS NOT NULL AND finished_good_lot_id IS NULL) OR "
            "(ingredient_lot_id IS NULL AND finished_good_lot_id IS NOT NULL) OR "
            "(type = 'WIP_LOSS' AND batch_id IS NOT NULL AND ingredient_lot_id IS NULL "
            "AND finished_good_lot_id IS NULL)",
            name="ck_stock_movement_subject",
        ),
    )
    id = Column(Integer, primary_key=True)
    type = Column(String(30), nullable=False)
    occurred_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    quantity = Column(Numeric(14, 6), nullable=False)
    unit = Column(String(20), nullable=False)
    ingredient_lot_id = Column(ForeignKey("ingredient_lots.id"))
    finished_good_lot_id = Column(ForeignKey("finished_good_lots.id"))
    batch_id = Column(ForeignKey("batches.id"))
    reference = Column(String(200))
    created_by = Column(String(100))


class LossEvent(Base):
    __tablename__ = "loss_events"
    id = Column(Integer, primary_key=True)
    stock_movement_id = Column(ForeignKey("stock_movements.id"), unique=True)
    batch_id = Column(ForeignKey("batches.id"))
    fermenter_id = Column(ForeignKey("fermenters.id"))
    quantity = Column(Numeric(14, 6), nullable=False)
    unit = Column(String(20), nullable=False)
    reason = Column(String(500), nullable=False)
    reported_by = Column(String(100), nullable=False)
    reported_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    authority_notified_at = Column(DateTime(timezone=True))
    authority_reference = Column(String(200))


class Customer(Base):
    __tablename__ = "customers"
    id = Column(Integer, primary_key=True)
    name = Column(String(200), nullable=False)
    address = Column(String(500))


class Shipment(Base):
    __tablename__ = "shipments"
    id = Column(Integer, primary_key=True)
    customer_id = Column(ForeignKey("customers.id"), nullable=False)
    shipment_date = Column(Date, nullable=False)
    reference = Column(String(200))


class ShipmentLine(Base):
    __tablename__ = "shipment_lines"
    id = Column(Integer, primary_key=True)
    shipment_id = Column(ForeignKey("shipments.id"), nullable=False)
    finished_good_lot_id = Column(ForeignKey("finished_good_lots.id"), nullable=False)
    quantity = Column(Integer, nullable=False)
    unit = Column(String(20), nullable=False, default="pcs")


class AppSetting(Base):
    __tablename__ = "app_settings"
    id = Column(Integer, primary_key=True)
    key = Column(String(100), nullable=False, unique=True)
    value = Column(Text, nullable=False)
    data_type = Column(String(30), nullable=False, default="string")
    updated_by = Column(String(100))
    updated_at = Column(DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id = Column(Integer, primary_key=True)
    entity_type = Column(String(100), nullable=False)
    entity_id = Column(String(100), nullable=False)
    action = Column(String(50), nullable=False)
    actor_id = Column(String(100))
    occurred_at = Column(DateTime(timezone=True), nullable=False, default=utc_now)
    old_values = Column(JSON)
    new_values = Column(JSON)
