import hmac
import json
import re
import secrets
import time
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote, urlencode
from xml.sax.saxutils import escape as xml_escape

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app import services
from app.database import get_db
from app.models import (
    Beer,
    BasislijstVersion,
    Batch,
    BrewDeclaration,
    Brewery,
    Customer,
    ExciseDeclaration,
    ExciseRateVersion,
    Fermenter,
    FermenterTransfer,
    FinishedGoodLot,
    IncomingDocument,
    Invoice,
    InvoiceLine,
    Ingredient,
    IngredientAlias,
    IngredientLot,
    LossEvent,
    PackagingRule,
    PackagingType,
    PlatoCategory,
    Receipt,
    ReleaseForConsumption,
    Shipment,
    ShipmentLine,
    StockMovement,
    StorageLocation,
    Supplier,
    TaxWarehouse,
)
from app.schemas import (
    BeerCreate,
    BottlingAromaCreate,
    BasislijstLineCreate,
    BasislijstVersionCreate,
    BreweryCreate,
    BrewfatherRecipe,
    CustomsOfficeCreate,
    CustomerCreate,
    FermenterCreate,
    FermenterTransferCreate,
    FinishedGoodLotCreate,
    IngredientCreate,
    IngredientLotCreate,
    PackagingRuleCreate,
    PackagingTypeCreate,
    PlatoCategoryCreate,
    ReleaseCreate,
    ShipmentCreate,
    ShipmentLineCreate,
    TaxWarehouseCreate,
    WipLossCreate,
    ExciseRateVersionCreate,
)
from app.seed import seed_demo
from app.services import BusinessRuleError
from app.pdf import render_brew_declaration_pdf, render_basislijst_pdf

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
BULK_BASISLIJST_ROWS = 6
INGREDIENT_PAGE_SIZE = 20
INCOMING_REVIEW_FIELDS = (
    "ingredient",
    "category",
    "unit",
    "lot_code",
    "quantity",
    "expiry_date",
    "supplier",
    "delivery_note",
    "received_at",
)


def create_record(db: Session, model, payload):
    obj = model(**payload.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


def form_boolean(value) -> bool:
    return str(value).strip().lower() in {"1", "true", "on", "yes", "ja"}


def parse_optional_int_form(value) -> int | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail="Ongeldige integerwaarde",
        ) from exc


def parse_batch_tank_form(value: str) -> tuple[int, int | None]:
    parts = str(value).split(":")
    try:
        if len(parts) == 1:
            return int(parts[0]), None
        if len(parts) == 2:
            return int(parts[0]), int(parts[1])
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Ongeldige batch/tankcombinatie") from exc
    raise HTTPException(status_code=422, detail="Ongeldige batch/tankcombinatie")


def parse_optional_decimal_form(value) -> Decimal | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Ongeldige decimale waarde") from exc


_CSRF_COOKIE = "brewfather_csrf"
_BREWFATHER_RECIPES_CACHE = {"expires_at": 0.0, "recipes": [], "folder": None}


def require_loopback(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in {"127.0.0.1", "::1"}:
        raise HTTPException(status_code=403, detail="Alleen lokale toegang is toegestaan")


def ensure_csrf_token(request: Request) -> str:
    token = request.cookies.get(_CSRF_COOKIE)
    if not token:
        token = secrets.token_urlsafe(32)
        request.state.new_csrf_token = token
    request.state.csrf_token = token
    return token


def with_csrf_cookie(request: Request, response: Response):
    token = getattr(request.state, "new_csrf_token", None)
    if token:
        response.set_cookie(
            _CSRF_COOKIE,
            token,
            max_age=3600,
            httponly=True,
            secure=request.url.scheme == "https",
            samesite="strict",
            path="/",
        )
    return response


def validate_csrf(request: Request, supplied) -> None:
    expected = request.cookies.get(_CSRF_COOKIE)
    if (
        not expected
        or not isinstance(supplied, str)
        or not supplied
        or not hmac.compare_digest(expected, supplied)
    ):
        raise HTTPException(status_code=403, detail="Ongeldige CSRF-token")


def _cached_brewfather_recipes(db: Session, folder: str) -> list[dict]:
    now = time.monotonic()
    if (
        now < _BREWFATHER_RECIPES_CACHE["expires_at"]
        and _BREWFATHER_RECIPES_CACHE.get("folder") == folder
    ):
        return _BREWFATHER_RECIPES_CACHE["recipes"]
    recipes = services.list_brewfather_recipes(db, folder=folder)
    _BREWFATHER_RECIPES_CACHE["recipes"] = recipes
    _BREWFATHER_RECIPES_CACHE["folder"] = folder
    _BREWFATHER_RECIPES_CACHE["expires_at"] = now + 30
    return recipes


def inventory_ingredients_url(query: str = "", page: int = 1) -> str:
    params = {"section": "ingredients"}
    if query:
        params["q"] = query
    if page > 1:
        params["page"] = str(page)
    return f"/inventory?{urlencode(params)}"


def inventory_context(db: Session, query: str = "", page: int = 1):
    query = (query or "").strip()
    ingredient_query = db.query(Ingredient)
    if query:
        pattern = f"%{query}%"
        ingredient_query = ingredient_query.filter(
            or_(
                Ingredient.name.ilike(pattern),
                Ingredient.category.ilike(pattern),
                Ingredient.unit.ilike(pattern),
            )
        )
    total = ingredient_query.count()
    pages = max(1, (total + INGREDIENT_PAGE_SIZE - 1) // INGREDIENT_PAGE_SIZE)
    current_page = min(max(page or 1, 1), pages)
    ingredient_rows = (
        ingredient_query.order_by(Ingredient.name, Ingredient.id)
        .offset((current_page - 1) * INGREDIENT_PAGE_SIZE)
        .limit(INGREDIENT_PAGE_SIZE)
        .all()
    )
    return {
        "ingredients": db.query(Ingredient).order_by(Ingredient.name, Ingredient.id).all(),
        "ingredient_rows": ingredient_rows,
        "query": query,
        "pagination": {
            "page": current_page,
            "pages": pages,
            "total": total,
            "previous_url": (
                inventory_ingredients_url(query, current_page - 1) if current_page > 1 else None
            ),
            "next_url": (
                inventory_ingredients_url(query, current_page + 1)
                if current_page < pages
                else None
            ),
            "clear_url": inventory_ingredients_url(),
        },
        "suppliers": db.query(Supplier).order_by(Supplier.name).all(),
        "alias_rows": [
            {
                "alias": alias,
                "ingredient": db.get(Ingredient, alias.ingredient_id),
                "supplier": db.get(Supplier, alias.supplier_id) if alias.supplier_id else None,
            }
            for alias in db.query(IngredientAlias).order_by(IngredientAlias.id.desc()).all()
        ],
        "ai_configured": services.mistral_connection_info(db)["mistral_configured"],
        "lot_rows": [
            {
                "lot": lot,
                "ingredient": db.get(Ingredient, lot.ingredient_id),
                "unit": db.get(Ingredient, lot.ingredient_id).unit,
                "balance": services.lot_balance(db, lot.id),
            }
            for lot in db.query(IngredientLot).order_by(IngredientLot.id.desc()).all()
        ],
    }


def _current_batch_for_fermenter(db: Session, fermenter_id: int) -> Batch | None:
    return services.current_batch_for_fermenter(db, fermenter_id)


def fermenter_row(db: Session, fermenter: Fermenter) -> dict:
    volume = services.fermenter_volume(db, fermenter.id)
    capacity = services.dec(fermenter.capacity_l)
    return {
        "fermenter": fermenter,
        "volume": volume,
        "volume_percent": float(volume / capacity * 100) if capacity else 0,
        "current_batch": _current_batch_for_fermenter(db, fermenter.id),
        "loss": services.fermenter_loss_statistics(db, fermenter.id),
    }


def fermenter_context(db: Session):
    rows = [
        fermenter_row(db, fermenter)
        for fermenter in db.query(Fermenter).order_by(Fermenter.name).all()
    ]
    operational = services.operational_batches(db)
    return {
        "fermenter_rows": rows,
        "fermenters": services.active_fermenters(db),
        "warehouses": db.query(TaxWarehouse).filter_by(status="ACTIVE").order_by(TaxWarehouse.permit_number).all(),
        "batches": list({item["batch"].id: item["batch"] for item in operational}.values()),
        "operational_batches": operational,
        "transfers": db.query(FermenterTransfer).order_by(FermenterTransfer.id.desc()).all(),
        "storage_locations": db.query(StorageLocation).order_by(StorageLocation.name).all(),
    }


def finished_context(
    db: Session,
    selected_batch_id: int | None = None,
    selected_fermenter_id: int | None = None,
    selected_packaging_code: str | None = None,
):
    all_finished_lots = db.query(FinishedGoodLot).order_by(FinishedGoodLot.lot_code).all()
    finished_rows = []
    packaged_release_lots = []
    bulk_release_lots = []
    for lot in all_finished_lots:
        balance = services.finished_lot_balance(db, lot.id)
        location = db.get(StorageLocation, lot.storage_location_id) if lot.storage_location_id else None
        finished_rows.append(
            {
                "lot": lot,
                "batch": db.get(Batch, lot.batch_id),
                "packaging": db.get(PackagingType, lot.packaging_type_id),
                "location": location,
                "balance": balance,
            }
        )
        if balance <= 0 or (location is not None and location.type != "ENTREPOT"):
            continue
        if lot.bulk:
            bulk_release_lots.append(lot)
        else:
            packaged_release_lots.append(lot)
    release_rows = []
    for release in db.query(ReleaseForConsumption).order_by(ReleaseForConsumption.id.desc()).all():
        release_rows.append(
            {
                "release": release,
                "lot": db.get(FinishedGoodLot, release.finished_good_lot_id),
                "location": db.get(StorageLocation, release.storage_location_id) if release.storage_location_id else None,
                "declaration": db.query(ExciseDeclaration)
                .filter_by(release_for_consumption_id=release.id)
                .first(),
            }
        )
    operational = services.operational_batches(db)
    selected_item = next(
        (
            item
            for item in operational
            if item["batch"].id == selected_batch_id
            and (selected_fermenter_id is None or item["fermenter"].id == selected_fermenter_id)
        ),
        None,
    )
    if selected_item is None and operational:
        selected_item = operational[0]
    if selected_item is not None:
        selected_batch_id = selected_item["batch"].id
        selected_fermenter_id = selected_item["fermenter"].id
    location_query = db.query(StorageLocation)
    ingredient_lots = []
    for lot in db.query(IngredientLot).filter_by(status="ACTIVE").order_by(IngredientLot.id).all():
        balance = services.lot_balance(db, lot.id)
        if balance > 0:
            ingredient_lots.append(
                {
                    "lot": lot,
                    "ingredient": db.get(Ingredient, lot.ingredient_id),
                    "balance": balance,
                }
            )
    return {
        "batches": list({item["batch"].id: item["batch"] for item in operational}.values()),
        "operational_batches": operational,
        "packaging_types": db.query(PackagingType).order_by(PackagingType.name).all(),
        "packaging_options": services.bottling_packaging_options(db),
        "storage_locations": location_query.order_by(StorageLocation.name).all(),
        "ingredient_lots": ingredient_lots,
        "bottling_lot_options": {
            component: services.bottling_lot_options(db, component)
            for component in ("bottle", "cap", "sugar", "yeast", "aroma")
        },
        "finished_rows": finished_rows,
        "finished_lots": all_finished_lots,
        "packaged_release_lots": packaged_release_lots,
        "bulk_release_lots": bulk_release_lots,
        "release_rows": release_rows,
        "selected_batch_id": selected_batch_id,
        "selected_fermenter_id": selected_fermenter_id,
        "selected_packaging_code": selected_packaging_code,
    }


def _is_pdf_document(document: IncomingDocument) -> bool:
    return document.content_type in {"application/pdf", "application/x-pdf"} or (
        document.content_type == "application/octet-stream"
        and document.file_name.lower().endswith(".pdf")
    )


def _ingredient_lot_details(db: Session, lot: IngredientLot) -> dict:
    ingredient = db.get(Ingredient, lot.ingredient_id)
    document = (
        db.get(IncomingDocument, lot.incoming_document_id)
        if lot.incoming_document_id
        else None
    )
    delivery_note_number = document.delivery_note_number if document else None
    invoice_number = None
    receipts = (
        db.query(Receipt)
        .filter_by(ingredient_lot_id=lot.id)
        .order_by(Receipt.id.desc())
        .all()
    )
    for receipt in receipts:
        if receipt.invoice_line_id and not invoice_number:
            invoice_line = db.get(InvoiceLine, receipt.invoice_line_id)
            invoice = db.get(Invoice, invoice_line.invoice_id) if invoice_line else None
            if invoice:
                invoice_number = invoice.invoice_number
        if receipt.incoming_document_id:
            receipt_document = db.get(IncomingDocument, receipt.incoming_document_id)
            if receipt_document:
                document = document or receipt_document
                delivery_note_number = delivery_note_number or receipt_document.delivery_note_number
    source_reference = None
    if not delivery_note_number and not invoice_number:
        receipt_movements = (
            db.query(StockMovement)
            .filter_by(ingredient_lot_id=lot.id, type="RECEIPT")
            .order_by(StockMovement.id)
            .all()
        )
        for movement in receipt_movements:
            if movement.reference and not movement.reference.startswith("LOT:"):
                source_reference = movement.reference
                break
    return {
        "lot": lot,
        "ingredient": ingredient,
        "supplier": db.get(Supplier, lot.supplier_id) if lot.supplier_id else None,
        "document": document,
        "delivery_note_number": delivery_note_number,
        "invoice_number": invoice_number,
        "source_reference": source_reference,
        "pdf_available": bool(document and _is_pdf_document(document)),
        "balance": services.lot_balance(db, lot.id),
        "unit": ingredient.unit if ingredient else "",
    }


def _finished_lot_details(db: Session, lot: FinishedGoodLot) -> dict:
    batch = db.get(Batch, lot.batch_id)
    return {
        "lot": lot,
        "batch": batch,
        "beer": batch.beer if batch else None,
        "packaging": db.get(PackagingType, lot.packaging_type_id),
        "location": db.get(StorageLocation, lot.storage_location_id) if lot.storage_location_id else None,
    }


def _release_details(db: Session, release: ReleaseForConsumption) -> dict:
    lot = db.get(FinishedGoodLot, release.finished_good_lot_id)
    batch = db.get(Batch, lot.batch_id) if lot else None
    return {
        "release": release,
        "lot": lot,
        "batch": batch,
        "beer": batch.beer if batch else None,
        "location": db.get(StorageLocation, release.storage_location_id) if release.storage_location_id else None,
    }


def _movement_details(db: Session, movement: StockMovement) -> dict:
    ingredient_lot = (
        db.get(IngredientLot, movement.ingredient_lot_id)
        if movement.ingredient_lot_id
        else None
    )
    finished_lot = (
        db.get(FinishedGoodLot, movement.finished_good_lot_id)
        if movement.finished_good_lot_id
        else None
    )
    batch = db.get(Batch, movement.batch_id) if movement.batch_id else None
    if batch is None and finished_lot is not None:
        batch = db.get(Batch, finished_lot.batch_id)
    ingredient = (
        db.get(Ingredient, ingredient_lot.ingredient_id) if ingredient_lot else None
    )
    beer = batch.beer if batch else None
    return {
        "movement": movement,
        "ingredient_lot": ingredient_lot,
        "ingredient": ingredient,
        "finished_lot": finished_lot,
        "batch": batch,
        "item_name": (
            "WIP-verlies"
            if movement.type == "WIP_LOSS"
            else (ingredient.name if ingredient else (beer.name if beer else ""))
        ),
    }


def reports_context(db: Session):
    movements = db.query(StockMovement).order_by(StockMovement.id.desc()).all()
    movement_rows = [_movement_details(db, movement) for movement in movements]
    movement_rows = [
        row
        for row in movement_rows
        if row["finished_lot"] is not None
        or row["movement"].type == "WIP_LOSS"
        or (row["ingredient"] is not None and row["ingredient"].fermentable)
    ]
    return {
        "movements": [row["movement"] for row in movement_rows],
        "movement_rows": movement_rows,
        "versions": db.query(BasislijstVersion).order_by(BasislijstVersion.id).all(),
        "declarations": db.query(ExciseDeclaration).order_by(ExciseDeclaration.id.desc()).all(),
    }


def basislijst_manage_context(db: Session):
    versions = db.query(BasislijstVersion).order_by(BasislijstVersion.id.desc()).all()
    version_rows = []
    for version in versions:
        lines = [
            {"line": line, "ingredient": db.get(Ingredient, line.ingredient_id)}
            for line in version.lines
        ]
        version_rows.append(
            {
                "version": version,
                "beer": db.get(Beer, version.beer_id),
                "lines": lines,
                "excise_lines": [
                    row for row in lines if row["ingredient"] and row["ingredient"].fermentable
                ],
            }
        )
    conflict_groups = services.active_basislijst_conflicts(db)
    return {
        "beers": db.query(Beer).order_by(Beer.name).all(),
        "versions": versions,
        "basislijst_conflicts": [
            {
                "beer_id": group[0].beer_id,
                "beer": db.get(Beer, group[0].beer_id),
                "versions": group,
            }
            for group in conflict_groups
        ],
        "ingredients": db.query(Ingredient).order_by(Ingredient.name).all(),
        "bulk_rows": range(BULK_BASISLIJST_ROWS),
        "ai_configured": services.mistral_connection_info(db)["mistral_configured"],
        "version_rows": version_rows,
        **services.brewfather_connection_info(db),
        "brewfather_warning_count": sum(
            len(version.brewfather_warning or []) for version in versions
        ),
    }


def incoming_context(db: Session):
    return {
        "documents": db.query(IncomingDocument)
        .filter(IncomingDocument.document_type.not_in(["BREWFATHER_PDF", "BREWFATHER_API"]))
        .order_by(IncomingDocument.id.desc())
        .all(),
        "suppliers": db.query(Supplier).order_by(Supplier.name).all(),
        "ai_configured": services.mistral_connection_info(db)["mistral_configured"],
    }


def all_reports_context(db: Session):
    basislijst = basislijst_manage_context(db)
    lots = db.query(IngredientLot).order_by(IngredientLot.id.desc()).all()
    lot_rows = [_ingredient_lot_details(db, lot) for lot in lots]
    lot_rows = [
        row
        for row in lot_rows
        if row["ingredient"] is not None and row["ingredient"].fermentable
    ]
    finished_lots = db.query(FinishedGoodLot).order_by(FinishedGoodLot.id.desc()).all()
    releases = db.query(ReleaseForConsumption).order_by(ReleaseForConsumption.id.desc()).all()
    return {
        **reports_context(db),
        "version_rows": basislijst["version_rows"],
        "brew_declarations": db.query(BrewDeclaration).order_by(BrewDeclaration.id.desc()).all(),
        "losses": db.query(LossEvent).order_by(LossEvent.id.desc()).all(),
        "releases": releases,
        "release_rows": [_release_details(db, release) for release in releases],
        "finished_lots": finished_lots,
        "finished_lot_rows": [_finished_lot_details(db, lot) for lot in finished_lots],
        "lots": [row["lot"] for row in lot_rows],
        "lot_rows": lot_rows,
        "ingredients": basislijst["ingredients"],
        "batches": db.query(Batch).order_by(Batch.id.desc()).all(),
        "beers": basislijst["beers"],
        "breweries": db.query(Brewery).order_by(Brewery.id).all(),
    }


def basislijst_context(db: Session, version_id: int | None):
    versions = db.query(BasislijstVersion).order_by(BasislijstVersion.id).all()
    selected = db.get(BasislijstVersion, version_id) if version_id else (versions[0] if versions else None)
    selected_lines = [
        {"line": line, "ingredient": db.get(Ingredient, line.ingredient_id)}
        for line in selected.lines
    ] if selected else []
    return {
        "version_rows": [
            {"version": version, "beer": db.get(Beer, version.beer_id)}
            for version in versions
        ],
        "selected": selected,
        "beer": db.get(Beer, selected.beer_id) if selected else None,
        "selected_lines": selected_lines,
        "excise_lines": [
            row for row in selected_lines if row["ingredient"] and row["ingredient"].fermentable
        ],
    }


def ac4_context(db: Session, declaration_id: int | None):
    declarations = db.query(ExciseDeclaration).order_by(ExciseDeclaration.id.desc()).all()
    selected = db.get(ExciseDeclaration, declaration_id) if declaration_id else (declarations[0] if declarations else None)
    return {"declarations": declarations, "selected": selected}


def traceability_context(db: Session, ingredient_lot_id: int | None, finished_good_lot_id: int | None):
    result = None
    if ingredient_lot_id:
        result = services.trace_ingredient_lot(db, ingredient_lot_id)
    elif finished_good_lot_id:
        result = services.trace_finished_good_lot(db, finished_good_lot_id)
    return {
        "ingredient_lots": db.query(IngredientLot).order_by(IngredientLot.lot_code).all(),
        "finished_lots": db.query(FinishedGoodLot).order_by(FinishedGoodLot.lot_code).all(),
        "result": result,
    }


def shipments_context(db: Session):
    rows = []
    for shipment in db.query(Shipment).order_by(Shipment.id.desc()).all():
        rows.append(
            {
                "shipment": shipment,
                "customer": db.get(Customer, shipment.customer_id),
                "lines": db.query(ShipmentLine).filter_by(shipment_id=shipment.id).all(),
            }
        )
    finished_lot_rows = []
    for lot in db.query(FinishedGoodLot).filter_by(bulk=False).order_by(FinishedGoodLot.lot_code).all():
        balance = services.finished_lot_balance(db, lot.id)
        unit_volume = services.dec(lot.unit_volume_l)
        if unit_volume > 0 and balance >= unit_volume:
            finished_lot_rows.append({"lot": lot, "available": services.floor_int(balance / unit_volume)})
    return {
        "customers": db.query(Customer).order_by(Customer.name).all(),
        "finished_lots": [row["lot"] for row in finished_lot_rows],
        "finished_lot_rows": finished_lot_rows,
        "shipment_rows": rows,
    }


def configuration_context(db: Session):
    warehouse_rows = [
        {
            "warehouse": warehouse,
            "brewery": db.get(Brewery, warehouse.brewery_id),
            "customs_office": warehouse.customs_office,
        }
        for warehouse in db.query(TaxWarehouse).order_by(TaxWarehouse.id).all()
    ]
    return {
        "breweries": db.query(Brewery).order_by(Brewery.name).all(),
        "warehouse_rows": warehouse_rows,
        "packaging_types": db.query(PackagingType).order_by(PackagingType.name).all(),
        "packaging_rules": db.query(PackagingRule).order_by(PackagingRule.id.desc()).all(),
        "rates": db.query(ExciseRateVersion).order_by(ExciseRateVersion.id.desc()).all(),
        "categories": db.query(PlatoCategory).order_by(PlatoCategory.min_plato).all(),
        **services.brewfather_connection_info(db),
        **services.mistral_connection_info(db),
    }


def brew_declaration_context(db: Session, beer_id: int | None = None, batch_id: int | None = None):
    if beer_id is None and batch_id is not None:
        batch = db.get(Batch, batch_id)
        beer_id = batch.beer_id if batch else None
    beers = db.query(Beer).order_by(Beer.name).all()
    selected_beer = db.get(Beer, beer_id) if beer_id is not None else None
    data = None
    error = None
    if beer_id is not None and selected_beer is None:
        error = "BEER_NOT_FOUND: Bier bestaat niet"
    elif selected_beer is not None:
        try:
            data = services.brew_declaration_data(db, selected_beer.id, batch_id)
        except BusinessRuleError as exc:
            error = f"{exc.code}: {exc.message}"
    planned_rows = [
        {
            "batch": batch,
            "beer": db.get(Beer, batch.beer_id),
            "fermenter": db.get(Fermenter, batch.fermenter_id) if batch.fermenter_id else None,
        }
        for batch in db.query(Batch)
        .filter(Batch.status == "PLANNED", Batch.production_date >= date.today())
        .order_by(Batch.production_date, Batch.id)
        .all()
    ]
    declaration_rows = [
        {
            "declaration": declaration,
            "batch": db.get(Batch, declaration.batch_id),
        }
        for declaration in db.query(BrewDeclaration).order_by(BrewDeclaration.id.desc()).all()
    ]
    return {
        "beers": beers,
        "selected_beer": selected_beer,
        "declaration": data,
        "planned_rows": planned_rows,
        "declaration_rows": declaration_rows,
        "error": error,
    }


def losses_context(db: Session):
    rows = [
        {
            "loss": loss,
            "batch": db.get(Batch, loss.batch_id) if loss.batch_id else None,
            "fermenter": db.get(Fermenter, loss.fermenter_id) if loss.fermenter_id else None,
        }
        for loss in db.query(LossEvent).order_by(LossEvent.reported_at.desc(), LossEvent.id.desc()).all()
    ]
    fermenter_stats = [
        {
            "fermenter": fermenter,
            **services.fermenter_loss_statistics(db, fermenter.id),
        }
        for fermenter in db.query(Fermenter).order_by(Fermenter.name).all()
    ]
    return {"loss_rows": rows, "fermenter_stats": fermenter_stats}


def error_page(template: str, request: Request, db: Session, exc: BusinessRuleError, context_func, **kwargs):
    token = ensure_csrf_token(request)
    response = templates.TemplateResponse(
        template,
        {
            "request": request,
            **context_func(db, **kwargs),
            "error": f"{exc.code}: {exc.message}",
            "csrf_token": token,
        },
        status_code=409,
    )
    return with_csrf_cookie(request, response)


@router.get("/inventory", include_in_schema=False)
def inventory_page(
    request: Request,
    db: Session = Depends(get_db),
    q: str = "",
    page: int = 1,
    error: str | None = None,
):
    token = ensure_csrf_token(request)
    response = templates.TemplateResponse(
        "inventory.html",
        {
            "request": request,
            **inventory_context(db, query=q, page=page),
            "error": error,
            "csrf_token": token,
        },
    )
    return with_csrf_cookie(request, response)


@router.post("/ui/ingredients", include_in_schema=False)
def create_ingredient_ui(
    request: Request,
    name: str = Form(...),
    category: str = Form(...),
    unit: str = Form(...),
    min_stock: Decimal = Form(0),
    fermentable: bool = Form(False),
    db: Session = Depends(get_db),
):
    try:
        create_record(
            db,
            Ingredient,
            IngredientCreate(
                name=name,
                category=category,
                unit=unit,
                min_stock=min_stock,
                fermentable=fermentable,
            ),
        )
        return RedirectResponse(url="/inventory?section=ingredients", status_code=303)
    except BusinessRuleError as exc:
        return error_page("inventory.html", request, db, exc, inventory_context)


@router.post("/ui/ingredients/{ingredient_id}/fermentable", include_in_schema=False)
def update_ingredient_fermentable_ui(
    ingredient_id: int,
    fermentable: bool = Form(False),
    db: Session = Depends(get_db),
):
    ingredient = db.get(Ingredient, ingredient_id)
    if ingredient is None:
        return Response("Ingredient not found", status_code=404)
    ingredient.fermentable = fermentable
    db.commit()
    return RedirectResponse(url="/inventory?section=ingredients", status_code=303)


@router.post(
    "/ui/ingredients/{ingredient_id}/details",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
def update_ingredient_details_ui(
    request: Request,
    ingredient_id: int,
    name: str = Form(...),
    category: str = Form(...),
    unit: str = Form(...),
    min_stock: Decimal = Form(0),
    fermentable: bool = Form(False),
    q: str = Form(""),
    page: int = Form(1),
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    try:
        services.update_ingredient(
            db,
            ingredient_id,
            IngredientCreate(
                name=name,
                category=category,
                unit=unit,
                min_stock=min_stock,
                fermentable=fermentable,
            ),
        )
    except BusinessRuleError as exc:
        return error_page(
            "inventory.html",
            request,
            db,
            exc,
            inventory_context,
            query=q,
            page=page,
        )
    return RedirectResponse(url=inventory_ingredients_url(q, page), status_code=303)


@router.post("/ui/ingredients/alias", include_in_schema=False)
def create_ingredient_alias_ui(
    request: Request,
    ingredient_id: int = Form(...),
    alias_name: str = Form(...),
    supplier_id: str | None = Form(None),
    source: str = Form("MANUAL"),
    db: Session = Depends(get_db),
):
    supplier_id = parse_optional_int_form(supplier_id)
    try:
        services.add_ingredient_alias(
            db,
            ingredient_id=ingredient_id,
            alias_name=alias_name,
            supplier_id=supplier_id,
            source=source,
        )
    except BusinessRuleError as exc:
        return error_page("inventory.html", request, db, exc, inventory_context)
    return RedirectResponse(url="/inventory?section=aliases", status_code=303)


@router.post("/ui/ingredients/map-suggest", include_in_schema=False)
def suggest_ingredient_alias_ui(
    request: Request,
    alias_name: str = Form(...),
    supplier_id: str | None = Form(None),
    db: Session = Depends(get_db),
):
    supplier_id = parse_optional_int_form(supplier_id)
    try:
        candidates = services.suggest_canonical_ingredients(db, alias_name, supplier_id)
    except BusinessRuleError as exc:
        return error_page("inventory.html", request, db, exc, inventory_context)
    return templates.TemplateResponse(
        "alias_suggestions.html",
        {
            "request": request,
            "alias_name": alias_name,
            "supplier": db.get(Supplier, supplier_id) if supplier_id else None,
            "supplier_id": supplier_id,
            "candidates": candidates,
        },
    )


@router.post("/ui/ingredient-lots", include_in_schema=False)
def receive_ingredient_lot_ui(
    request: Request,
    ingredient_id: int = Form(...),
    lot_code: str = Form(...),
    quantity: Decimal = Form(...),
    unit: str = Form(...),
    expiry_date: date | None = Form(None),
    db: Session = Depends(get_db),
):
    try:
        services.receive_ingredient_lot(
            db,
            IngredientLotCreate(
                ingredient_id=ingredient_id,
                lot_code=lot_code,
                quantity=quantity,
                unit=unit,
                expiry_date=expiry_date,
            ),
        )
        return RedirectResponse(url="/inventory?section=lots", status_code=303)
    except BusinessRuleError as exc:
        return error_page("inventory.html", request, db, exc, inventory_context)


def _svg_number(value) -> str:
    text = format(services.dec(value), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def _svg_short(value, length: int = 30) -> str:
    text = str(value or "")
    return text if len(text) <= length else f"{text[: length - 1]}…"


def fermenter_svg(db: Session, fermenter: Fermenter) -> str:
    row = fermenter_row(db, fermenter)
    tank = row["fermenter"]
    batch = row["current_batch"]
    volume_percent = max(0, min(100, row["volume_percent"]))
    fill_height = 255 * volume_percent / 100
    fill_y = 310 - fill_height
    cip = (
        "vereist"
        if tank.cip_required
        else (f"uitgevoerd {tank.cip_completed_at:%d-%m-%Y}" if tank.cip_completed_at else "niet vereist")
    )
    disinfection = (
        f"gedesinfecteerd {tank.disinfected_at:%d-%m-%Y}"
        if tank.disinfected_at
        else "niet geregistreerd"
    )
    title = xml_escape(_svg_short(tank.name, 24))
    beer_name = batch.beer.name if batch and batch.beer else "geen bier"
    beer_text = xml_escape(_svg_short(beer_name, 22))
    batch_text = xml_escape(_svg_short(batch.batch_number if batch else "geen batch", 22))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="420" height="440" viewBox="0 0 420 440" role="img" aria-labelledby="tank-title tank-desc" data-fermenter-id="{tank.id}">
  <title id="tank-title">CCT-tank {title}</title>
  <desc id="tank-desc">Alleen de CCT-tank met biernaam, batchnummer, volume, CIP, desinfectie en verliesinformatie binnenin de tank.</desc>
  <rect width="420" height="440" rx="16" fill="#f6f3ed"/>
  <g stroke="#573c2b" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">
    <path d="M210 5 V45 M175 45 H245 M210 5 V-5" fill="none"/>
    <rect x="60" y="55" width="300" height="255" rx="45" fill="#dbe7ef"/>
    <path d="M60 310 H360 L210 400 Z" fill="#dbe7ef"/>
    <rect x="72" y="{fill_y:.2f}" width="276" height="{fill_height:.2f}" rx="30" fill="#b7791f" stroke="none" opacity="0.25"/>
    <path d="M95 390 L75 430 M325 390 L345 430 M70 430 H350" fill="none"/>
    <path d="M360 105 H390 V285 H360" fill="none" stroke="#166534"/>
  </g>
  <g text-anchor="middle" fill="#292524" font-family="sans-serif">
    <text x="210" y="90" font-size="20" font-weight="700">CCT {title}</text>
    <text x="210" y="120" font-size="16">Volume: {_svg_number(row['volume'])} / {_svg_number(tank.capacity_l)} l</text>
    <text x="210" y="150" font-size="16">Bier: {beer_text}</text>
    <text x="210" y="180" font-size="16">Batch: {batch_text}</text>
    <text x="210" y="210" font-size="16">CIP: {xml_escape(cip)}</text>
    <text x="210" y="240" font-size="15">Desinfectie: {xml_escape(disinfection)}</text>
    <text x="210" y="270" font-size="16">Verlies: {_svg_number(row['loss']['total_l'])} l</text>
    <text x="210" y="300" font-size="15">Gem.: {_svg_number(row['loss']['average_per_batch_l'])} l/batch</text>
    <text x="210" y="335" font-size="13" fill="#6b625a">{_svg_number(volume_percent)}% gevuld</text>
  </g>
</svg>"""


@router.get(
    "/fermenters/{fermenter_id}/image.svg",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
def fermenter_image_svg(fermenter_id: int, db: Session = Depends(get_db)):
    fermenter = db.get(Fermenter, fermenter_id)
    if fermenter is None:
        return Response("Fermenter not found", status_code=404)
    return Response(
        content=fermenter_svg(db, fermenter),
        media_type="image/svg+xml",
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/fermenters", include_in_schema=False)
def fermenters_page(request: Request, db: Session = Depends(get_db), error: str | None = None):
    token = ensure_csrf_token(request)
    response = templates.TemplateResponse(
        "fermenters.html",
        {"request": request, **fermenter_context(db), "error": error, "csrf_token": token},
    )
    return with_csrf_cookie(request, response)


@router.post("/ui/fermenters", include_in_schema=False)
def create_fermenter_ui(
    request: Request,
    tax_warehouse_id: int = Form(...),
    name: str = Form(...),
    capacity_l: Decimal = Form(...),
    headspace_percent: Decimal = Form(30),
    serial_number: str | None = Form(None),
    db: Session = Depends(get_db),
):
    try:
        services.create_fermenter(
            db,
            FermenterCreate(
                tax_warehouse_id=tax_warehouse_id,
                name=name,
                capacity_l=capacity_l,
                headspace_percent=headspace_percent,
                serial_number=serial_number,
            ),
        )
        return RedirectResponse(url="/fermenters?section=fermenters", status_code=303)
    except BusinessRuleError as exc:
        return error_page("fermenters.html", request, db, exc, fermenter_context)


@router.post("/ui/transfers", include_in_schema=False, dependencies=[Depends(require_loopback)])
def create_transfer_ui(
    request: Request,
    batch_id: str = Form(...),
    type: str = Form(...),
    from_fermenter_id: str | None = Form(None),
    to_fermenter_id: str | None = Form(None),
    volume_l: Decimal = Form(...),
    tank_outcome: str = Form("REMAIN"),
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    batch_id, paired_fermenter_id = parse_batch_tank_form(batch_id)
    if paired_fermenter_id is not None and type in {"transfer", "drain"}:
        from_id = paired_fermenter_id
    else:
        from_id = parse_optional_int_form(from_fermenter_id)
    to_id = parse_optional_int_form(to_fermenter_id)
    try:
        services.create_transfer(
            db,
            FermenterTransferCreate(
                batch_id=batch_id,
                type=type,
                from_fermenter_id=from_id,
                to_fermenter_id=to_id,
                volume_l=volume_l,
                tank_outcome=tank_outcome,
            ),
        )
        return RedirectResponse(url="/fermenters?section=wip", status_code=303)
    except BusinessRuleError as exc:
        return error_page("fermenters.html", request, db, exc, fermenter_context)


@router.post("/ui/wip-loss", include_in_schema=False, dependencies=[Depends(require_loopback)])
def create_wip_loss_ui(
    request: Request,
    batch_id: str = Form(...),
    fermenter_id: str | None = Form(None),
    quantity_l: str | None = Form(None),
    measured_volume_l: str | None = Form(None),
    reason: str = Form(...),
    reported_by: str = Form(...),
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    batch_id, paired_fermenter_id = parse_batch_tank_form(batch_id)
    selected_fermenter_id = paired_fermenter_id or parse_optional_int_form(fermenter_id)
    if selected_fermenter_id is None:
        raise HTTPException(status_code=422, detail="Kies een gistvat")
    try:
        services.create_wip_loss(
            db,
            WipLossCreate(
                batch_id=batch_id,
                fermenter_id=selected_fermenter_id,
                quantity_l=parse_optional_decimal_form(quantity_l),
                measured_volume_l=parse_optional_decimal_form(measured_volume_l),
                reason=reason,
                reported_by=reported_by,
            ),
        )
        return RedirectResponse(url="/fermenters?section=wip", status_code=303)
    except BusinessRuleError as exc:
        return error_page("fermenters.html", request, db, exc, fermenter_context)


@router.post(
    "/ui/fermenters/{fermenter_id}/maintenance",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
def update_fermenter_maintenance_ui(
    request: Request,
    fermenter_id: int,
    cip_status: str = Form("NO_CHANGE"),
    disinfection_status: str = Form("NO_CHANGE"),
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    try:
        services.update_fermenter_maintenance(db, fermenter_id, cip_status, disinfection_status)
    except BusinessRuleError as exc:
        return error_page("fermenters.html", request, db, exc, fermenter_context)
    return RedirectResponse(url="/fermenters?section=overview", status_code=303)


@router.get("/finished-goods", include_in_schema=False)
def finished_goods_page(
    request: Request,
    db: Session = Depends(get_db),
    error: str | None = None,
    batch_id: int | None = None,
    fermenter_id: int | None = None,
    packaging_code: str | None = None,
):
    token = ensure_csrf_token(request)
    response = templates.TemplateResponse(
        "finished_good.html",
        {
            "request": request,
            **finished_context(db, batch_id, fermenter_id, packaging_code),
            "error": error,
            "csrf_token": token,
        },
    )
    return with_csrf_cookie(request, response)


@router.post("/ui/finished-goods", include_in_schema=False, dependencies=[Depends(require_loopback)])
def create_finished_good_ui(
    request: Request,
    batch_id: str = Form(...),
    fermenter_id: str | None = Form(None),
    packaging_type_id: str | None = Form(None),
    packaging_code: str | None = Form(None),
    lot_code: str | None = Form(None),
    quantity: str | None = Form(None),
    volume_l: str | None = Form(None),
    recognition_reference: str | None = Form(None),
    hergisting: bool = Form(False),
    sugar_quantity_g: str | None = Form(None),
    yeast_quantity_g: str | None = Form(None),
    bottle_lot_id: str | None = Form(None),
    cap_lot_id: str | None = Form(None),
    sugar_lot_id: str | None = Form(None),
    yeast_lot_id: str | None = Form(None),
    aroma_lot_id: str | None = Form(None),
    aroma_quantity_g: str | None = Form(None),
    tank_outcome: str = Form("REMAIN"),
    storage_location_id: str | None = Form(None),
    bulk: bool = Form(False),
    manage_stock: bool = Form(True),
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    batch_id, paired_fermenter_id = parse_batch_tank_form(batch_id)
    selected_fermenter_id = paired_fermenter_id or parse_optional_int_form(fermenter_id)
    try:
        aroma_lot = parse_optional_int_form(aroma_lot_id)
        aroma_quantity = parse_optional_decimal_form(aroma_quantity_g)
        aromas = []
        if aroma_lot is not None or aroma_quantity is not None:
            if aroma_quantity is None:
                raise BusinessRuleError("AROMA_QUANTITY_REQUIRED", "Geef de hoeveelheid aroma in grammen op")
            aromas.append(BottlingAromaCreate(ingredient_lot_id=aroma_lot, quantity_g=aroma_quantity))
        services.create_finished_good_lot(
            db,
            FinishedGoodLotCreate(
                batch_id=batch_id,
                fermenter_id=selected_fermenter_id,
                packaging_type_id=parse_optional_int_form(packaging_type_id),
                packaging_code=packaging_code or None,
                lot_code=lot_code or None,
                quantity=parse_optional_int_form(quantity),
                volume_l=parse_optional_decimal_form(volume_l),
                recognition_reference=recognition_reference,
                hergisting=hergisting,
                sugar_quantity_g=parse_optional_decimal_form(sugar_quantity_g),
                yeast_quantity_g=parse_optional_decimal_form(yeast_quantity_g),
                aromas=aromas,
                bottle_lot_id=parse_optional_int_form(bottle_lot_id),
                cap_lot_id=parse_optional_int_form(cap_lot_id),
                sugar_lot_id=parse_optional_int_form(sugar_lot_id),
                yeast_lot_id=parse_optional_int_form(yeast_lot_id),
                tank_outcome=tank_outcome,
                storage_location_id=parse_optional_int_form(storage_location_id),
                bulk=bulk,
                manage_stock=manage_stock,
            ),
        )
        return RedirectResponse(url="/finished-goods?section=lots", status_code=303)
    except BusinessRuleError as exc:
        return error_page("finished_good.html", request, db, exc, finished_context)


@router.post("/ui/releases", include_in_schema=False, dependencies=[Depends(require_loopback)])
def create_release_ui(
    request: Request,
    finished_good_lot_id: int = Form(...),
    release_date: date = Form(...),
    quantity: str | None = Form(None),
    quantity_l: str | None = Form(None),
    bulk: bool = Form(False),
    plato: str | None = Form(None),
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    try:
        services.create_release(
            db,
            ReleaseCreate(
                finished_good_lot_id=finished_good_lot_id,
                release_date=release_date,
                quantity=parse_optional_int_form(quantity),
                quantity_l=parse_optional_decimal_form(quantity_l),
                bulk=bulk,
                plato=parse_optional_decimal_form(plato),
            ),
        )
        return RedirectResponse(url="/finished-goods?section=releases", status_code=303)
    except BusinessRuleError as exc:
        return error_page("finished_good.html", request, db, exc, finished_context)


@router.get("/reports", include_in_schema=False)
def reports_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse("reports.html", {"request": request, **reports_context(db)})


@router.get("/reports/brouwaangifte", include_in_schema=False)
def brew_declaration_page(
    request: Request,
    beer_id: int | None = None,
    batch_id: int | None = None,
    db: Session = Depends(get_db),
):
    return templates.TemplateResponse(
        "brouwaangifte.html",
        {"request": request, **brew_declaration_context(db, beer_id, batch_id)},
    )


@router.get("/reports/brouwaangifte/pdf", include_in_schema=False)
def brew_declaration_pdf(
    beer_id: int | None = None,
    batch_id: int | None = None,
    db: Session = Depends(get_db),
):
    selected_batch = db.get(Batch, batch_id) if batch_id is not None else None
    if beer_id is None and selected_batch is not None:
        beer_id = selected_batch.beer_id
    if beer_id is None:
        first_planned = (
            db.query(Batch)
            .filter(Batch.status == "PLANNED")
            .order_by(Batch.production_date, Batch.id)
            .first()
        )
        if first_planned is not None:
            beer_id = first_planned.beer_id
        else:
            first_beer = db.query(Beer).order_by(Beer.id).first()
            beer_id = first_beer.id if first_beer else None
    if beer_id is None:
        return Response("Geen bier beschikbaar", status_code=404, media_type="text/plain")
    try:
        data = services.brew_declaration_data(db, beer_id, batch_id)
        content = render_brew_declaration_pdf(data)
    except BusinessRuleError as exc:
        return Response(f"{exc.code}: {exc.message}", status_code=409, media_type="text/plain")
    slug = re.sub(r"[^a-z0-9]+", "-", data["beer"].name.lower()).strip("-") or f"beer-{beer_id}"
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="brouwaangifte-{slug}.pdf"'},
    )


@router.get("/reports/verliezen", include_in_schema=False)
def losses_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        "verliezen.html", {"request": request, **losses_context(db)}
    )


@router.get("/reports/basis-lijsten/pdf", include_in_schema=False)
def basislijsten_pdf(db: Session = Depends(get_db)):
    content = render_basislijst_pdf(services.basislijst_report_rows(db))
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="accijnsbasislijsten.pdf"'},
    )


@router.get("/reports/basislijst", include_in_schema=False)
def basislijst_page(request: Request, version_id: int | None = None, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        "basislijst.html", {"request": request, **basislijst_context(db, version_id)}
    )


@router.get("/reports/ac4", include_in_schema=False)
def ac4_page(request: Request, declaration_id: int | None = None, db: Session = Depends(get_db)):
    return templates.TemplateResponse("ac4.html", {"request": request, **ac4_context(db, declaration_id)})


@router.post("/ui/ac4/{declaration_id}/payment", include_in_schema=False)
def pay_ac4_ui(declaration_id: int, db: Session = Depends(get_db)):
    declaration = db.get(ExciseDeclaration, declaration_id)
    if declaration is None:
        return RedirectResponse(url="/reports/ac4", status_code=303)
    declaration.status = "PAID"
    declaration.paid_at = services.utc_now()
    db.commit()
    return RedirectResponse(url=f"/reports/ac4?declaration_id={declaration.id}", status_code=303)


@router.get("/traceability", include_in_schema=False)
def traceability_page(
    request: Request,
    ingredient_lot_id: int | None = None,
    finished_good_lot_id: int | None = None,
    db: Session = Depends(get_db),
):
    try:
        context = traceability_context(db, ingredient_lot_id, finished_good_lot_id)
    except BusinessRuleError as exc:
        context = traceability_context(db, None, None)
        context["error"] = f"{exc.code}: {exc.message}"
    else:
        context["error"] = None
    return templates.TemplateResponse("traceability.html", {"request": request, **context})


@router.get("/shipments", include_in_schema=False)
def shipments_page(request: Request, db: Session = Depends(get_db), error: str | None = None):
    return templates.TemplateResponse(
        "shipments.html", {"request": request, **shipments_context(db), "error": error}
    )


@router.post("/ui/customers", include_in_schema=False)
def create_customer_ui(request: Request, name: str = Form(...), address: str | None = Form(None), db: Session = Depends(get_db)):
    create_record(db, Customer, CustomerCreate(name=name, address=address))
    return RedirectResponse(url="/shipments?section=customers", status_code=303)


@router.post("/ui/shipments", include_in_schema=False)
def create_shipment_ui(
    request: Request,
    customer_id: int = Form(...),
    shipment_date: date = Form(...),
    reference: str | None = Form(None),
    finished_good_lot_id: int = Form(...),
    quantity: int = Form(...),
    db: Session = Depends(get_db),
):
    try:
        services.create_shipment(
            db,
            ShipmentCreate(
                customer_id=customer_id,
                shipment_date=shipment_date,
                reference=reference,
                lines=[
                    ShipmentLineCreate(
                        finished_good_lot_id=finished_good_lot_id,
                        quantity=quantity,
                    )
                ],
            ),
        )
        return RedirectResponse(url="/shipments?section=shipments", status_code=303)
    except BusinessRuleError as exc:
        return error_page("shipments.html", request, db, exc, shipments_context)


@router.get("/configuration", include_in_schema=False, dependencies=[Depends(require_loopback)])
def configuration_page(
    request: Request,
    db: Session = Depends(get_db),
    error: str | None = None,
    message: str | None = None,
):
    token = ensure_csrf_token(request)
    response = templates.TemplateResponse(
        "configuration.html",
        {
            "request": request,
            **configuration_context(db),
            "error": error,
            "message": message,
            "csrf_token": token,
        },
    )
    return with_csrf_cookie(request, response)


@router.post(
    "/ui/brewfather-api/credentials",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
def save_brewfather_credentials_ui(
    request: Request,
    user_id: str = Form(...),
    api_key: str | None = Form(None),
    folder: str = Form("Masters"),
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    try:
        services.save_brewfather_credentials(db, user_id, api_key, folder=folder)
    except BusinessRuleError as exc:
        return error_page("configuration.html", request, db, exc, configuration_context)
    return RedirectResponse(
        url="/configuration?section=integrations&message=Brewfather%20API%20is%20opgeslagen",
        status_code=303,
    )


@router.post(
    "/ui/mistral-api/credentials",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
def save_mistral_credentials_ui(
    request: Request,
    api_key: str | None = Form(None),
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    try:
        services.save_mistral_api_key(db, api_key)
    except BusinessRuleError as exc:
        return error_page("configuration.html", request, db, exc, configuration_context)
    return RedirectResponse(
        url="/configuration?section=integrations&message=Mistral%20AI-configuratie%20is%20bijgewerkt",
        status_code=303,
    )


@router.post("/ui/breweries", include_in_schema=False)
def create_brewery_ui(
    request: Request,
    name: str = Form(...),
    enterprise_number: str | None = Form(None),
    address: str | None = Form(None),
    contact_person: str | None = Form(None),
    production_location: str | None = Form(None),
    annual_production_hl: Decimal = Form(0),
    independent_small_brewery: str = Form("false"),
    db: Session = Depends(get_db),
):
    try:
        create_record(
            db,
            Brewery,
            BreweryCreate(
                name=name,
                enterprise_number=enterprise_number,
                address=address,
                contact_person=contact_person,
                production_location=production_location,
                annual_production_hl=annual_production_hl,
                independent_small_brewery=form_boolean(independent_small_brewery),
            ),
        )
    except Exception:
        db.rollback()
        return error_page(
            "configuration.html",
            request,
            db,
            BusinessRuleError("BREWERY_SAVE_FAILED", "Brouwerij kon niet worden opgeslagen"),
            configuration_context,
        )
    return RedirectResponse(url="/configuration?section=brewery", status_code=303)


@router.post("/ui/breweries/{brewery_id}", include_in_schema=False)
def update_brewery_ui(
    brewery_id: int,
    name: str = Form(...),
    enterprise_number: str | None = Form(None),
    address: str | None = Form(None),
    contact_person: str | None = Form(None),
    production_location: str | None = Form(None),
    annual_production_hl: Decimal = Form(0),
    independent_small_brewery: str = Form("false"),
    db: Session = Depends(get_db),
):
    brewery = db.get(Brewery, brewery_id)
    if brewery is None:
        return Response("Brouwerij not found", status_code=404)
    brewery.name = name
    brewery.enterprise_number = enterprise_number
    brewery.address = address
    brewery.contact_person = contact_person
    brewery.production_location = production_location
    brewery.annual_production_hl = annual_production_hl
    brewery.independent_small_brewery = form_boolean(independent_small_brewery)
    db.commit()
    return RedirectResponse(url="/configuration?section=brewery", status_code=303)


@router.post("/ui/tax-warehouses", include_in_schema=False)
def create_tax_warehouse_ui(
    request: Request,
    brewery_id: int = Form(...),
    permit_number: str = Form(...),
    status: str = Form("ACTIVE"),
    valid_from: date = Form(...),
    valid_to: date | None = Form(None),
    customs_office_name: str | None = Form(None),
    customs_office_address: str | None = Form(None),
    customs_office_phone: str | None = Form(None),
    customs_office_email: str | None = Form(None),
    customs_office_reference: str | None = Form(None),
    db: Session = Depends(get_db),
):
    office_payload = None
    if customs_office_name or customs_office_address:
        if not customs_office_name or not customs_office_address:
            return error_page(
                "configuration.html",
                request,
                db,
                BusinessRuleError("CUSTOMS_OFFICE_INCOMPLETE", "Naam en adres van het douanekantoor zijn verplicht"),
                configuration_context,
            )
        office_payload = CustomsOfficeCreate(
            tax_warehouse_id=0,
            name=customs_office_name,
            address=customs_office_address,
            phone=customs_office_phone,
            email=customs_office_email,
            reference=customs_office_reference,
        )
    try:
        services.create_tax_warehouse_with_customs_office(
            db,
            TaxWarehouseCreate(
                brewery_id=brewery_id,
                permit_number=permit_number,
                status=status,
                valid_from=valid_from,
                valid_to=valid_to,
            ),
            office_payload,
        )
    except BusinessRuleError as exc:
        return error_page("configuration.html", request, db, exc, configuration_context)
    return RedirectResponse(url="/configuration?section=entrepot", status_code=303)


@router.post("/ui/customs-offices", include_in_schema=False)
def save_customs_office_ui(
    request: Request,
    tax_warehouse_id: int = Form(...),
    name: str = Form(...),
    address: str = Form(...),
    phone: str | None = Form(None),
    email: str | None = Form(None),
    reference: str | None = Form(None),
    db: Session = Depends(get_db),
):
    try:
        services.save_customs_office(
            db,
            CustomsOfficeCreate(
                tax_warehouse_id=tax_warehouse_id,
                name=name,
                address=address,
                phone=phone,
                email=email,
                reference=reference,
            ),
        )
    except BusinessRuleError as exc:
        return error_page("configuration.html", request, db, exc, configuration_context)
    return RedirectResponse(url="/configuration?section=entrepot", status_code=303)


@router.post("/ui/packaging-types", include_in_schema=False)
def create_packaging_type_ui(
    request: Request,
    name: str = Form(...),
    unit_volume_l: Decimal = Form(...),
    individual_packaging: bool = Form(True),
    reusable: bool = Form(False),
    db: Session = Depends(get_db),
):
    create_record(
        db,
        PackagingType,
        PackagingTypeCreate(
            name=name,
            unit_volume_l=unit_volume_l,
            individual_packaging=individual_packaging,
            reusable=reusable,
        ),
    )
    return RedirectResponse(url="/configuration?section=excise", status_code=303)


@router.post("/ui/packaging-rules", include_in_schema=False)
def create_packaging_rule_ui(
    request: Request,
    packaging_type_id: int = Form(...),
    rule_type: str = Form("STANDARD"),
    rate_eur_per_hl: Decimal = Form(...),
    recognition_required: bool = Form(False),
    effective_from: date = Form(...),
    effective_to: date | None = Form(None),
    db: Session = Depends(get_db),
):
    create_record(
        db,
        PackagingRule,
        PackagingRuleCreate(
            packaging_type_id=packaging_type_id,
            rule_type=rule_type,
            rate_eur_per_hl=rate_eur_per_hl,
            recognition_required=recognition_required,
            effective_from=effective_from,
            effective_to=effective_to,
        ),
    )
    return RedirectResponse(url="/configuration?section=excise", status_code=303)


@router.post("/ui/excise-rates", include_in_schema=False)
def create_excise_rate_ui(
    request: Request,
    effective_from: date = Form(...),
    effective_to: date | None = Form(None),
    rate_type: str = Form("STANDARD"),
    production_max_hl: Decimal | None = Form(None),
    ordinary_rate: Decimal | None = Form(None),
    special_rate: Decimal | None = Form(None),
    total_rate: Decimal | None = Form(None),
    source_reference: str | None = Form(None),
    db: Session = Depends(get_db),
):
    create_record(
        db,
        ExciseRateVersion,
        ExciseRateVersionCreate(
            effective_from=effective_from,
            effective_to=effective_to,
            rate_type=rate_type,
            production_max_hl=production_max_hl,
            ordinary_rate=ordinary_rate,
            special_rate=special_rate,
            total_rate=total_rate,
            source_reference=source_reference,
        ),
    )
    return RedirectResponse(url="/configuration?section=excise", status_code=303)


@router.post("/ui/plato-categories", include_in_schema=False)
def create_plato_category_ui(
    request: Request,
    min_plato: Decimal = Form(...),
    max_plato: Decimal = Form(...),
    category_plato: Decimal = Form(...),
    effective_from: date = Form(...),
    effective_to: date | None = Form(None),
    db: Session = Depends(get_db),
):
    create_record(
        db,
        PlatoCategory,
        PlatoCategoryCreate(
            min_plato=min_plato,
            max_plato=max_plato,
            category_plato=category_plato,
            effective_from=effective_from,
            effective_to=effective_to,
        ),
    )
    return RedirectResponse(url="/configuration?section=excise", status_code=303)


@router.post("/ui/seed", include_in_schema=False)
def seed_ui(db: Session = Depends(get_db)):
    seed_demo(db)
    return RedirectResponse(url="/", status_code=303)


@router.get("/basislijsten", include_in_schema=False)
def basislijsten_page(
    request: Request,
    db: Session = Depends(get_db),
    message: str | None = None,
    error: str | None = None,
):
    token = ensure_csrf_token(request)
    response = templates.TemplateResponse(
        "basislijsten.html",
        {
            "request": request,
            **basislijst_manage_context(db),
            "message": message,
            "error": error,
            "csrf_token": token,
        },
    )
    return with_csrf_cookie(request, response)


@router.post("/ui/beers", include_in_schema=False)
@router.post("/ui/beer-types", include_in_schema=False)
def create_beer_ui(
    name: str = Form(...),
    description: str | None = Form(None),
    plato: Decimal | None = Form(None),
    brewing_yield: Decimal | None = Form(None),
    db: Session = Depends(get_db),
):
    create_record(
        db,
        Beer,
        BeerCreate(name=name, description=description, plato=plato, brewing_yield=brewing_yield),
    )
    return RedirectResponse(url="/basislijsten?section=bieren", status_code=303)


@router.post("/ui/beers/{beer_id}", include_in_schema=False)
def update_beer_ui(
    beer_id: int,
    plato: Decimal = Form(...),
    brewing_yield: Decimal | None = Form(None),
    db: Session = Depends(get_db),
):
    beer = db.get(Beer, beer_id)
    if beer is None:
        return Response("Bier not found", status_code=404)
    beer.plato = plato
    beer.brewing_yield = brewing_yield
    db.commit()
    return RedirectResponse(url="/basislijsten?section=bieren", status_code=303)


@router.post("/ui/basislijst-versions", include_in_schema=False)
def create_basislijst_version_ui(
    beer_id: int | None = Form(None),
    beer_type_id: int | None = Form(None),
    version_number: str = Form(...),
    status: str = Form("DRAFT"),
    effective_from: date = Form(...),
    effective_to: date | None = Form(None),
    document_reference: str | None = Form(None),
    db: Session = Depends(get_db),
):
    selected_beer_id = beer_id or beer_type_id
    if selected_beer_id is None:
        raise BusinessRuleError("BEER_REQUIRED", "Naam bier is verplicht")
    services.create_basislijst_version(
        db,
        BasislijstVersionCreate(
            beer_id=selected_beer_id,
            version_number=version_number,
            status=status,
            effective_from=effective_from,
            effective_to=effective_to,
            document_reference=document_reference,
        ),
    )
    return RedirectResponse(url="/basislijsten?section=overview", status_code=303)


@router.post(
    "/ui/basislijst-versions/{version_id}/status",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
def update_basislijst_status_ui(
    request: Request,
    version_id: int,
    status: str = Form(...),
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    try:
        services.update_basislijst_status(db, version_id, status)
    except BusinessRuleError as exc:
        return error_page("basislijsten.html", request, db, exc, basislijst_manage_context)
    return RedirectResponse(url="/basislijsten?section=overview&message=Basislijststatus%20opgeslagen", status_code=303)


@router.post(
    "/ui/basislijsten/{beer_id}/resolve-active",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
def resolve_basislijst_conflict_ui(
    request: Request,
    beer_id: int,
    version_id: int = Form(...),
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    try:
        services.resolve_basislijst_conflict(db, beer_id, version_id)
    except BusinessRuleError as exc:
        return error_page("basislijsten.html", request, db, exc, basislijst_manage_context)
    return RedirectResponse(
        url="/basislijsten?section=overview&message=Actieve%20basislijst%20hersteld",
        status_code=303,
    )


@router.post("/ui/basislijst-lines", include_in_schema=False)
def create_basislijst_line_ui(
    basislijst_version_id: int = Form(...),
    ingredient_id: int = Form(...),
    quantity_per_hl: Decimal = Form(...),
    unit: str = Form(...),
    post_fermentation: bool = Form(False),
    db: Session = Depends(get_db),
):
    services.create_basislijst_lines(
        db,
        [
            BasislijstLineCreate(
                basislijst_version_id=basislijst_version_id,
                ingredient_id=ingredient_id,
                quantity_per_hl=quantity_per_hl,
                unit=unit,
                post_fermentation=post_fermentation,
            )
        ],
    )
    return RedirectResponse(url="/basislijsten?section=receptuur", status_code=303)


def bulk_basislijst_payloads(form, basislijst_version_id: int) -> list[BasislijstLineCreate]:
    payloads = []
    indices = set()
    for key in form.keys():
        match = re.fullmatch(r"(?:ingredient_id|quantity_per_hl)_(\d+)", key)
        if match:
            indices.add(int(match.group(1)))
    for index in sorted(indices):
        ingredient_id = form.get(f"ingredient_id_{index}")
        quantity = form.get(f"quantity_per_hl_{index}")
        if not ingredient_id and not quantity:
            continue
        if not ingredient_id or not quantity:
            raise BusinessRuleError(
                "INVALID_BASISLIJST_LINE",
                f"Vul grondstof en hoeveelheid voor rij {index + 1} in",
            )
        try:
            payloads.append(
                BasislijstLineCreate(
                    basislijst_version_id=basislijst_version_id,
                    ingredient_id=int(ingredient_id),
                    quantity_per_hl=quantity,
                    unit=str(form.get(f"unit_{index}") or "kg"),
                    post_fermentation=form.get(f"post_fermentation_{index}") in {"true", "on", "1"},
                )
            )
        except ValueError as exc:
            raise BusinessRuleError(
                "INVALID_BASISLIJST_LINE",
                f"Controleer de gegevens in rij {index + 1}",
            ) from exc
    return payloads


@router.post("/ui/basislijst-lines/bulk", include_in_schema=False)
async def create_basislijst_lines_bulk_ui(
    request: Request,
    basislijst_version_id: int = Form(...),
    db: Session = Depends(get_db),
):
    try:
        payloads = bulk_basislijst_payloads(await request.form(), basislijst_version_id)
        services.create_basislijst_lines(db, payloads)
    except BusinessRuleError as exc:
        return error_page("basislijsten.html", request, db, exc, basislijst_manage_context)
    return RedirectResponse(url="/basislijsten?section=receptuur", status_code=303)


def _brewfather_api_summary(raw_recipe: dict) -> dict:
    style = raw_recipe.get("style") or {}
    if not isinstance(style, dict):
        style = {}
    try:
        recipe = services.brewfather_recipe_from_api(raw_recipe)
    except BusinessRuleError as exc:
        items = []
        warnings = []
        error = f"{exc.code}: {exc.message}"
    else:
        items = [
            {
                "ingredient": item.ingredient,
                "quantity_per_hl": item.quantity_per_hl,
                "unit": item.unit,
                "post_fermentation": item.post_fermentation,
                "fermentable": item.fermentable,
            }
            for item in recipe.items
        ]
        warnings = recipe.warnings
        error = None
    return {
        "id": raw_recipe.get("_id"),
        "name": raw_recipe.get("name") or "Naamloos recept",
        "style": style.get("name") or "—",
        "version": (
            raw_recipe.get("_versionNumber")
            or raw_recipe.get("_versionId")
            or raw_recipe.get("_rev")
            or "—"
        ),
        "og": raw_recipe.get("og"),
        "recipe_items": items,
        "warnings": warnings,
        "error": error,
    }


def _brewfather_api_response(
    request: Request,
    db: Session,
    recipes: list[dict],
    message: str | None = None,
    error: str | None = None,
    status_code: int = 200,
    brewfather_warnings: list[dict] | None = None,
):
    token = ensure_csrf_token(request)
    response = templates.TemplateResponse(
        "brewfather_api.html",
        {
            "request": request,
            **services.brewfather_connection_info(db),
            "recipes": recipes,
            "message": message,
            "error": error,
            "csrf_token": token,
            "brewfather_warnings": brewfather_warnings or [],
        },
        status_code=status_code,
    )
    return with_csrf_cookie(request, response)


@router.get(
    "/basislijsten/brewfather-api",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
def brewfather_api_page(
    request: Request,
    db: Session = Depends(get_db),
    message: str | None = None,
    error: str | None = None,
):
    connection = services.brewfather_connection_info(db)
    recipes = []
    brewfather_warnings = []
    if connection["brewfather_configured"]:
        try:
            raw_recipes = _cached_brewfather_recipes(db, connection["brewfather_folder"])
            recipes = [
                _brewfather_api_summary(raw_recipe)
                for raw_recipe in raw_recipes
                if raw_recipe.get("_id")
            ]
            brewfather_warnings = services.check_brewfather_recipes(
                db,
                current_recipes=raw_recipes,
                persist=False,
            )
        except BusinessRuleError as exc:
            error = f"{exc.code}: {exc.message}"
    return _brewfather_api_response(
        request,
        db,
        recipes,
        message=message,
        error=error,
        brewfather_warnings=brewfather_warnings,
    )


@router.post(
    "/ui/brewfather-api/import",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
async def import_brewfather_api_recipes(
    request: Request,
    status: str = Form("DRAFT"),
    db: Session = Depends(get_db),
):
    form = await request.form()
    validate_csrf(request, form.get("_csrf"))
    recipe_ids = list(
        dict.fromkeys(
            str(value).strip()
            for value in form.getlist("recipe_ids")
            if str(value).strip()
        )
    )
    if not recipe_ids:
        return _brewfather_api_response(
            request,
            db,
            [],
            error="Selecteer minstens één recept",
            status_code=400,
        )
    if len(recipe_ids) > 50:
        return _brewfather_api_response(
            request,
            db,
            [],
            error="Selecteer maximaal 50 recepten per import",
            status_code=400,
        )
    prepared = []
    errors = []
    folder = services.brewfather_connection_info(db)["brewfather_folder"]
    for recipe_id in recipe_ids:
        try:
            raw_recipe = services.get_brewfather_recipe(db, recipe_id, folder=folder)
            recipe = services.brewfather_recipe_from_api(raw_recipe)
        except BusinessRuleError as exc:
            errors.append(f"{recipe_id}: {exc.message}")
        else:
            prepared.append((raw_recipe, recipe))
    if errors:
        return _brewfather_api_response(
            request,
            db,
            [_brewfather_api_summary(raw_recipe) for raw_recipe, _ in prepared],
            error="; ".join(errors),
            status_code=409,
        )
    try:
        documents = []
        for raw_recipe, recipe in prepared:
            document = IncomingDocument(
                document_type="BREWFATHER_API",
                file_name=f"{recipe.beer_name}.json",
                content_type="application/json",
                file_data=json.dumps(raw_recipe, ensure_ascii=False, default=str).encode("utf-8"),
                status="REVIEW",
                extracted_data={"recipe": recipe.model_dump(mode="json")},
            )
            db.add(document)
            db.flush()
            documents.append((document, recipe))
        for document, recipe in documents:
            services.import_brewfather_recipe(
                db,
                document,
                recipe,
                status=status,
                commit=False,
            )
        db.commit()
    except BusinessRuleError as exc:
        db.rollback()
        return _brewfather_api_response(
            request,
            db,
            [_brewfather_api_summary(raw_recipe) for raw_recipe, _ in prepared],
            error=f"Import mislukt; er is niets gewijzigd. {exc.message}",
            status_code=409,
        )
    except Exception:
        db.rollback()
        return _brewfather_api_response(
            request,
            db,
            [_brewfather_api_summary(raw_recipe) for raw_recipe, _ in prepared],
            error="Import mislukt; er is niets gewijzigd.",
            status_code=409,
        )
    message = f"{len(prepared)} Brewfather-recept(en) geïmporteerd"
    return RedirectResponse(url=f"/basislijsten?section=overview&message={quote(message)}", status_code=303)


@router.post(
    "/ui/brewfather-api/check",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
def check_brewfather_api_recipes(
    request: Request,
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    validate_csrf(request, csrf_token)
    try:
        warnings = services.check_brewfather_recipes(db)
    except BusinessRuleError as exc:
        return _brewfather_api_response(
            request,
            db,
            [],
            error=f"{exc.code}: {exc.message}",
            status_code=409,
        )
    if warnings:
        message = f"{len(warnings)} Brewfather-waarschuwing(en) gevonden"
    else:
        message = "Geen nieuwe versies of afwijkingen gevonden"
    return RedirectResponse(url=f"/basislijsten?section=overview&message={quote(message)}", status_code=303)


def brewfather_recipe_from_document(document: IncomingDocument) -> BrewfatherRecipe | None:
    data = (document.extracted_data or {}).get("recipe")
    if not data:
        return None
    return BrewfatherRecipe.model_validate(data)


@router.post("/ui/brewfather/upload", include_in_schema=False)
async def upload_brewfather_pdf(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    data = await file.read()
    filename = file.filename or "brewfather.pdf"
    if not data or len(data) > 10 * 1024 * 1024:
        return error_page(
            "basislijsten.html",
            request,
            db,
            BusinessRuleError("INVALID_PDF", "Bestand is leeg of groter dan 10 MB"),
            basislijst_manage_context,
        )
    if file.content_type not in {"application/pdf", "application/x-pdf"} and not filename.lower().endswith(".pdf"):
        return error_page(
            "basislijsten.html",
            request,
            db,
            BusinessRuleError("UNSUPPORTED_DOCUMENT", "Alleen PDF-bestanden worden ondersteund"),
            basislijst_manage_context,
        )
    document = IncomingDocument(
        document_type="BREWFATHER_PDF",
        file_name=filename,
        content_type="application/pdf",
        file_data=data,
        status="UPLOADED",
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    try:
        recipe = services.extract_brewfather_recipe(document, db=db)
        document.extracted_data = {"recipe": recipe.model_dump(mode="json")}
        document.status = "REVIEW"
        document.error_message = None
    except BusinessRuleError as exc:
        document.status = "ERROR"
        document.error_message = f"{exc.code}: {exc.message}"
    db.commit()
    return RedirectResponse(url=f"/basislijsten/brewfather/{document.id}", status_code=303)


@router.get("/basislijsten/brewfather/{document_id}", include_in_schema=False)
def brewfather_import_page(
    request: Request,
    document_id: int,
    db: Session = Depends(get_db),
    message: str | None = None,
):
    document = db.get(IncomingDocument, document_id)
    if document is None:
        return Response("Document not found", status_code=404)
    try:
        recipe = brewfather_recipe_from_document(document)
    except ValueError:
        recipe = None
    return templates.TemplateResponse(
        "brewfather_import.html",
        {"request": request, "document": document, "recipe": recipe, "message": message},
    )


@router.post("/ui/brewfather/{document_id}/import", include_in_schema=False)
def import_brewfather_pdf(
    document_id: int,
    status: str = Form("DRAFT"),
    db: Session = Depends(get_db),
):
    document = db.get(IncomingDocument, document_id)
    if document is None:
        return Response("Document not found", status_code=404)
    if document.status == "IMPORTED":
        return RedirectResponse(url="/basislijsten?section=overview", status_code=303)
    try:
        recipe = brewfather_recipe_from_document(document)
        if recipe is None:
            raise BusinessRuleError("EMPTY_EXTRACTION", "Er is geen gelezen recept om te importeren")
        version = services.import_brewfather_recipe(db, document, recipe, status=status)
    except BusinessRuleError as exc:
        db.refresh(document)
        document.status = "REVIEW"
        document.error_message = f"{exc.code}: {exc.message}"
        db.commit()
        return RedirectResponse(url=f"/basislijsten/brewfather/{document.id}", status_code=303)
    message = f"Brewfather-recept {version.beer.name if version.beer else version.version_number} is geïmporteerd"
    return RedirectResponse(url=f"/basislijsten?section=overview&message={quote(message)}", status_code=303)


@router.get("/reports/all", include_in_schema=False)
def all_reports_page(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        "all_reports.html",
        {"request": request, **all_reports_context(db)},
    )


def incoming_error_page(request: Request, db: Session, message: str, status_code: int = 409):
    return templates.TemplateResponse(
        "incoming.html",
        {"request": request, **incoming_context(db), "error": message},
        status_code=status_code,
    )


@router.get("/incoming", include_in_schema=False)
def incoming_page(
    request: Request,
    db: Session = Depends(get_db),
    message: str | None = None,
    error: str | None = None,
):
    return templates.TemplateResponse(
        "incoming.html",
        {"request": request, **incoming_context(db), "message": message, "error": error},
    )


@router.get("/incoming/template.csv", include_in_schema=False)
def incoming_template():
    content = (
        "ingredient,category,unit,lot_code,quantity,expiry_date,supplier,delivery_note\n"
        "Mout,mout,kg,LOT-001,25,2027-01-01,Leverd,DL-001\n"
    )
    return Response(
        content=content,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=incoming-template.csv"},
    )


@router.post("/ui/incoming/upload", include_in_schema=False)
async def upload_incoming_document(
    request: Request,
    file: UploadFile = File(...),
    document_type: str = Form("DELIVERY_NOTE"),
    supplier_id: str | None = Form(None),
    delivery_note_number: str | None = Form(None),
    use_ai: bool = Form(False),
    db: Session = Depends(get_db),
):
    supplier_id = parse_optional_int_form(supplier_id)
    data = await file.read()
    if not data:
        return incoming_error_page(request, db, "Leeg bestand")
    if len(data) > 10 * 1024 * 1024:
        return incoming_error_page(request, db, "Bestand is groter dan 10 MB")
    content_type = file.content_type or "application/octet-stream"
    document = IncomingDocument(
        document_type=document_type,
        supplier_id=supplier_id,
        delivery_note_number=delivery_note_number or None,
        file_name=file.filename or "upload",
        content_type=content_type,
        file_data=data,
        status="UPLOADED",
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    if use_ai:
        try:
            rows = services.extract_incoming_document(document, db=db)
            document.extracted_data = {"items": [row.model_dump(mode="json") for row in rows]}
            document.status = "REVIEW"
            document.error_message = None
            db.commit()
        except services.BusinessRuleError as exc:
            document.status = "ERROR"
            document.error_message = f"{exc.code}: {exc.message}"
            db.commit()
    return RedirectResponse(url=f"/incoming/{document.id}", status_code=303)


@router.post("/ui/incoming/import-file", include_in_schema=False)
async def import_incoming_file(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    data = await file.read()
    if not data or len(data) > 10 * 1024 * 1024:
        return incoming_error_page(request, db, "Bestand is leeg of groter dan 10 MB")
    try:
        rows = services.parse_incoming_file(file.filename or "import.csv", data)
    except services.BusinessRuleError as exc:
        return incoming_error_page(request, db, f"{exc.code}: {exc.message}")
    document = IncomingDocument(
        document_type="EXCEL_CSV",
        file_name=file.filename or "import.csv",
        content_type=file.content_type or "application/octet-stream",
        file_data=data,
        status="REVIEW",
        extracted_data={"items": [row.model_dump(mode="json") for row in rows]},
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    try:
        summary = services.import_incoming_rows(db, rows, document=document)
    except services.BusinessRuleError as exc:
        document.status = "ERROR"
        document.error_message = f"{exc.code}: {exc.message}"
        db.commit()
        return RedirectResponse(url=f"/incoming/{document.id}", status_code=303)
    document.status = "IMPORTED"
    document.error_message = None
    db.commit()
    message = (
        f"Import voltooid: {summary['ingredients_created']} nieuwe grondstof(fiche(s)), "
        f"{summary['lots_created']} nieuwe lot(s), {summary['lots_supplemented']} aangevuld lot(len)."
    )
    return RedirectResponse(url=f"/incoming?section=overview&message={quote(message)}", status_code=303)


@router.get(
    "/incoming/{document_id}/pdf",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
def incoming_document_pdf(document_id: int, db: Session = Depends(get_db)):
    document = db.get(IncomingDocument, document_id)
    if document is None:
        return Response("Document not found", status_code=404)
    if not _is_pdf_document(document):
        return Response("PDF not found", status_code=404)
    filename = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(document.file_name).name) or "document.pdf"
    return Response(
        content=document.file_data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/incoming/{document_id}", include_in_schema=False)
def incoming_document_page(
    request: Request,
    document_id: int,
    db: Session = Depends(get_db),
    message: str | None = None,
):
    document = db.get(IncomingDocument, document_id)
    if document is None:
        return Response("Document not found", status_code=404)
    if document.document_type == "BREWFATHER_PDF":
        return RedirectResponse(url=f"/basislijsten/brewfather/{document.id}", status_code=303)
    if document.document_type == "BREWFATHER_API":
        return RedirectResponse(url="/basislijsten?section=overview", status_code=303)
    items = (document.extracted_data or {}).get("items", [])
    token = ensure_csrf_token(request)
    response = templates.TemplateResponse(
        "incoming_detail.html",
        {
            "request": request,
            "document": document,
            "supplier": db.get(Supplier, document.supplier_id) if document.supplier_id else None,
            "items": items,
            "receipts": db.query(Receipt).filter_by(incoming_document_id=document.id).all(),
            "message": message,
            "csrf_token": token,
        },
    )
    return with_csrf_cookie(request, response)


@router.post(
    "/ui/incoming/{document_id}/import",
    include_in_schema=False,
    dependencies=[Depends(require_loopback)],
)
async def import_extracted_document(
    request: Request,
    document_id: int,
    csrf_token: str | None = Form(None, alias="_csrf"),
    db: Session = Depends(get_db),
):
    document = db.get(IncomingDocument, document_id)
    if document is None:
        return Response("Document not found", status_code=404)
    validate_csrf(request, csrf_token)
    items = (document.extracted_data or {}).get("items", [])
    form = await request.form()
    updated_items = []
    for index, original in enumerate(items):
        row = dict(original) if isinstance(original, dict) else {}
        for field in INCOMING_REVIEW_FIELDS:
            value = form.get(f"item_{index}_{field}")
            if value is not None:
                row[field] = value.strip() if isinstance(value, str) else value
                if row[field] == "":
                    row[field] = None
        updated_items.append(row)
    extracted_data = dict(document.extracted_data or {})
    extracted_data["items"] = updated_items
    document.extracted_data = extracted_data
    db.commit()
    try:
        summary = services.import_incoming_rows(db, updated_items, document=document)
    except services.BusinessRuleError as exc:
        document.status = "REVIEW"
        document.error_message = f"{exc.code}: {exc.message}"
        db.commit()
        return RedirectResponse(url=f"/incoming/{document.id}", status_code=303)
    document.status = "IMPORTED"
    document.error_message = None
    db.commit()
    message = (
        f"Import voltooid: {summary['ingredients_created']} nieuwe grondstof(fiche(s)), "
        f"{summary['lots_created']} nieuwe lot(s), {summary['lots_supplemented']} aangevuld lot(len)."
    )
    return RedirectResponse(url=f"/incoming/{document.id}?message={quote(message)}", status_code=303)
