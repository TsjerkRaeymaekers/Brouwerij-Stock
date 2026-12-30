from datetime import date, datetime, timedelta
from decimal import Decimal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator


class BaseSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    @field_validator("*", mode="before")
    @classmethod
    def empty_strings_to_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value


class BreweryCreate(BaseSchema):
    name: str
    enterprise_number: str | None = None
    address: str | None = None
    contact_person: str | None = None
    production_location: str | None = None
    annual_production_hl: Decimal = Decimal("0")
    independent_small_brewery: bool = False


class TaxWarehouseCreate(BaseSchema):
    brewery_id: int
    permit_number: str
    status: str = "ACTIVE"
    valid_from: date
    valid_to: date | None = None


class CustomsOfficeCreate(BaseSchema):
    tax_warehouse_id: int
    name: str
    address: str
    phone: str | None = None
    email: str | None = None
    reference: str | None = None


class FermenterCreate(BaseSchema):
    tax_warehouse_id: int
    name: str
    capacity_l: Decimal
    headspace_percent: Decimal = Decimal("30")
    serial_number: str | None = None


class IngredientCreate(BaseSchema):
    name: str
    category: str
    unit: str
    min_stock: Decimal = Decimal("0")
    fermentable: bool = False


class IncomingRow(BaseSchema):
    ingredient: str
    category: str = "RAW_MATERIAL"
    unit: str
    lot_code: str
    quantity: Decimal
    expiry_date: date | None = None
    supplier: str | None = None
    delivery_note: str | None = None
    received_at: datetime | None = None


class IncomingReviewRow(BaseSchema):
    ingredient: str | None = None
    category: str | None = "RAW_MATERIAL"
    unit: str | None = None
    lot_code: str | None = None
    quantity: Decimal | str | None = None
    expiry_date: date | str | None = None
    supplier: str | None = None
    delivery_note: str | None = None
    received_at: datetime | str | None = None
    warnings: list[str] = Field(default_factory=list)


class BrewfatherRecipeItem(BaseSchema):
    ingredient: str
    quantity_per_hl: Decimal
    unit: str
    post_fermentation: bool = False
    category: str = "RAW_MATERIAL"
    fermentable: bool | None = None


class BrewfatherRecipe(BaseSchema):
    beer_name: str
    plato: Decimal | None = None
    brewing_yield: Decimal | None = None
    source_volume_l: Decimal | None = None
    version_number: str | None = None
    items: list[BrewfatherRecipeItem]
    source_recipe_id: str | None = None
    source_version_id: str | None = None
    source_version_number: str | None = None
    source_revision: str | None = None
    source_hash: str | None = None
    warnings: list[str] = Field(default_factory=list)


class BeerCreate(BaseSchema):
    name: str
    description: str | None = None
    plato: Decimal | None = None
    brewing_yield: Decimal | None = None


BeerTypeCreate = BeerCreate


class BasislijstVersionCreate(BaseSchema):
    beer_id: int = Field(validation_alias=AliasChoices("beer_id", "beer_type_id"))
    version_number: str
    status: str = "DRAFT"
    effective_from: date
    effective_to: date | None = None
    submitted_at: datetime | None = None
    document_reference: str | None = None


class BasislijstLineCreate(BaseSchema):
    basislijst_version_id: int
    ingredient_id: int
    quantity_per_hl: Decimal
    unit: str
    post_fermentation: bool = False


class PackagingTypeCreate(BaseSchema):
    name: str
    unit_volume_l: Decimal
    individual_packaging: bool = True
    reusable: bool = False


class ExciseRateVersionCreate(BaseSchema):
    effective_from: date
    effective_to: date | None = None
    rate_type: str = "STANDARD"
    production_max_hl: Decimal | None = None
    ordinary_rate: Decimal | None = None
    special_rate: Decimal | None = None
    total_rate: Decimal | None = None
    source_reference: str | None = None


class PlatoCategoryCreate(BaseSchema):
    min_plato: Decimal
    max_plato: Decimal
    category_plato: Decimal
    effective_from: date
    effective_to: date | None = None


class PackagingRuleCreate(BaseSchema):
    packaging_type_id: int
    rule_type: str = "STANDARD"
    rate_eur_per_hl: Decimal
    recognition_required: bool = False
    effective_from: date
    effective_to: date | None = None


class IngredientLotCreate(BaseSchema):
    ingredient_id: int
    supplier_id: int | None = None
    lot_code: str
    expiry_date: date | None = None
    quantity: Decimal
    unit: str
    received_at: datetime | None = None
    invoice_line_id: int | None = None


class BatchAllocationCreate(BaseSchema):
    ingredient_lot_id: int
    quantity: Decimal
    unit: str | None = None
    addition_type: str = "MASH"
    ingredient_id: int | None = None
    basislijst_line_id: int | None = None


class BatchCreate(BaseSchema):
    batch_number: str
    beer_id: int = Field(validation_alias=AliasChoices("beer_id", "beer_type_id"))
    basislijst_version_id: int | None = None
    fermenter_id: int | None = None
    planned_volume_hl: Decimal
    actual_volume_l: Decimal | None = None
    allocations: list[BatchAllocationCreate] | None = None
    production_date: date
    mash_start_at: datetime | None = None
    wort_at: datetime | None = None
    production_end_at: datetime | None = None
    remarks: str | None = None

    @model_validator(mode="after")
    def set_default_times(self):
        if self.mash_start_at is not None:
            if self.wort_at is None:
                self.wort_at = self.mash_start_at + timedelta(hours=1)
            if self.production_end_at is None:
                self.production_end_at = self.mash_start_at + timedelta(hours=8)
        return self


class BatchStartCreate(BaseSchema):
    actual_volume_l: Decimal | None = None
    fermenter_id: int | None = None
    allocations: list[BatchAllocationCreate] | None = None


class FermenterTransferCreate(BaseSchema):
    batch_id: int | None = None
    type: str
    from_fermenter_id: int | None = None
    to_fermenter_id: int | None = None
    volume_l: Decimal
    occurred_at: datetime | None = None
    finished_good_lot_id: int | None = None
    tank_outcome: str = "REMAIN"
    reference: str | None = None


class BottlingAromaCreate(BaseSchema):
    ingredient_lot_id: int | None = None
    quantity_g: Decimal


class FinishedGoodLotCreate(BaseSchema):
    batch_id: int
    fermenter_id: int | None = None
    packaging_type_id: int | None = None
    packaging_code: str | None = None
    lot_code: str | None = None
    quantity: int | None = None
    volume_l: Decimal | None = None
    recognition_reference: str | None = None
    hergisting: bool = False
    sugar_quantity_g: Decimal | None = None
    yeast_quantity_g: Decimal | None = None
    aromas: list[BottlingAromaCreate] = Field(default_factory=list)
    bottle_lot_id: int | None = None
    cap_lot_id: int | None = None
    sugar_lot_id: int | None = None
    yeast_lot_id: int | None = None
    tank_outcome: str = "REMAIN"
    storage_location_id: int | None = None
    bulk: bool = False
    manage_stock: bool = False


class ReleaseCreate(BaseSchema):
    finished_good_lot_id: int
    release_date: date
    quantity: int | None = None
    quantity_l: Decimal | None = None
    bulk: bool = False
    destination_country: str = "BE"
    plato: Decimal | None = None


class WipLossCreate(BaseSchema):
    batch_id: int | None = None
    fermenter_id: int
    quantity_l: Decimal | None = None
    measured_volume_l: Decimal | None = None
    reason: str
    reported_by: str
    occurred_at: datetime | None = None
    authority_notified_at: datetime | None = None
    authority_reference: str | None = None


class SettingUpdate(BaseSchema):
    value: Decimal
    updated_by: str | None = None


class CustomerCreate(BaseSchema):
    name: str
    address: str | None = None


class ShipmentLineCreate(BaseSchema):
    finished_good_lot_id: int
    quantity: int
    unit: str = "pcs"


class ShipmentCreate(BaseSchema):
    customer_id: int
    shipment_date: date
    reference: str | None = None
    lines: list[ShipmentLineCreate]
