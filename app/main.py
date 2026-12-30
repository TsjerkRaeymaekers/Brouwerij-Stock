from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from fastapi import Depends, FastAPI, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import (
    BasislijstVersion,
    Batch,
    BatchIngredientAllocation,
    Beer,
    Brewery,
    Customer,
    ExciseDeclaration,
    ExciseRateVersion,
    Fermenter,
    FermenterTransfer,
    FinishedGoodLot,
    Ingredient,
    IngredientLot,
    PackagingRule,
    PackagingType,
    PlatoCategory,
    ReleaseForConsumption,
    StockMovement,
    TaxWarehouse,
)
from app.schemas import (
    BasislijstLineCreate,
    BasislijstVersionCreate,
    BatchAllocationCreate,
    BatchCreate,
    BatchStartCreate,
    BeerCreate,
    BreweryCreate,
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
    SettingUpdate,
    ShipmentCreate,
    TaxWarehouseCreate,
    WipLossCreate,
    ExciseRateVersionCreate,
)
from app import services
from app.services import BusinessRuleError
from app.ui import (
    ensure_csrf_token,
    parse_optional_decimal_form,
    parse_optional_int_form,
    require_loopback,
    validate_csrf,
    with_csrf_cookie,
    router as ui_router,
)

app = FastAPI(title=settings.app_name)
app.mount(
    "/static",
    StaticFiles(directory=str(Path(__file__).parent / "static")),
    name="static",
)
app.include_router(ui_router)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


@app.exception_handler(BusinessRuleError)
def business_rule_error_handler(request: Request, exc: BusinessRuleError):
    return JSONResponse(
        status_code=409,
        content={"detail": {"code": exc.code, "message": exc.message, **exc.details}},
    )


def model_dict(obj):
    if obj is None:
        return None
    result = {}
    for column in obj.__table__.columns:
        value = getattr(obj, column.name)
        if isinstance(value, Decimal):
            value = str(value)
        elif isinstance(value, (date, datetime)):
            value = value.isoformat()
        result[column.name] = value
    return result


def persist(db: Session, model, payload: BaseModel):
    obj = model(**payload.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return model_dict(obj)


def declaration_dict(declaration: ExciseDeclaration):
    result = model_dict(declaration)
    result["lines"] = [model_dict(line) for line in declaration.lines]
    return result


def register_create_route(path: str, model, schema):
    def create(payload: schema, db: Session = Depends(get_db)):
        return persist(db, model, payload)

    create.__name__ = f"create_{model.__name__}"
    app.post(path, status_code=201)(create)


register_create_route("/api/v1/breweries", Brewery, BreweryCreate)
register_create_route("/api/v1/tax-warehouses", TaxWarehouse, TaxWarehouseCreate)


@app.post("/api/v1/customs-offices", status_code=201)
def create_customs_office_api(payload: CustomsOfficeCreate, db: Session = Depends(get_db)):
    return model_dict(services.save_customs_office(db, payload))


@app.post("/api/v1/fermenters", status_code=201)
def create_fermenter_api(payload: FermenterCreate, db: Session = Depends(get_db)):
    return model_dict(services.create_fermenter(db, payload))


register_create_route("/api/v1/ingredients", Ingredient, IngredientCreate)
register_create_route("/api/v1/beer-types", Beer, BeerCreate)


@app.post("/api/v1/beers", status_code=201)
def create_beer(payload: BeerCreate, db: Session = Depends(get_db)):
    return persist(db, Beer, payload)


@app.post("/api/v1/basislijst-versions", status_code=201)
def create_basislijst_version_api(payload: BasislijstVersionCreate, db: Session = Depends(get_db)):
    return model_dict(services.create_basislijst_version(db, payload))


@app.post("/api/v1/basislijst-lines", status_code=201)
def create_basislijst_line_api(payload: BasislijstLineCreate, db: Session = Depends(get_db)):
    lines = services.create_basislijst_lines(db, [payload])
    return model_dict(lines[0])


register_create_route("/api/v1/packaging-types", PackagingType, PackagingTypeCreate)
register_create_route("/api/v1/excise-rate-versions", ExciseRateVersion, ExciseRateVersionCreate)
register_create_route("/api/v1/plato-categories", PlatoCategory, PlatoCategoryCreate)
register_create_route("/api/v1/packaging-rules", PackagingRule, PackagingRuleCreate)
register_create_route("/api/v1/customers", Customer, CustomerCreate)


@app.post("/api/v1/ingredient-lots", status_code=201)
def create_ingredient_lot(payload: IngredientLotCreate, db: Session = Depends(get_db)):
    lot = services.receive_ingredient_lot(db, payload)
    return {**model_dict(lot), "balance": str(services.lot_balance(db, lot.id))}


@app.get("/api/v1/ingredient-lots/{lot_id}/trace")
def trace_ingredient_lot(lot_id: int, db: Session = Depends(get_db)):
    return services.trace_ingredient_lot(db, lot_id)


@app.get("/api/v1/finished-good-lots/{lot_id}/trace")
def trace_finished_good_lot(lot_id: int, db: Session = Depends(get_db)):
    return services.trace_finished_good_lot(db, lot_id)


@app.get("/api/v1/batches")
def list_batches(db: Session = Depends(get_db)):
    return [model_dict(batch) for batch in db.query(Batch).order_by(Batch.id).all()]


@app.post("/api/v1/batches", status_code=201)
def create_batch(payload: BatchCreate, db: Session = Depends(get_db)):
    batch, warnings = services.create_batch(db, payload)
    return {"batch": model_dict(batch), "warnings": warnings}


@app.post("/api/v1/batches/plan", status_code=201)
def plan_batch(payload: BatchCreate, db: Session = Depends(get_db)):
    batch, warnings = services.plan_batch(db, payload)
    return {"batch": model_dict(batch), "warnings": warnings}


@app.post("/api/v1/batches/{batch_id}/start", status_code=200)
def start_batch(batch_id: int, payload: BatchStartCreate | None = None, db: Session = Depends(get_db)):
    batch, warnings = services.start_batch(db, batch_id, payload)
    return {"batch": model_dict(batch), "warnings": warnings}


@app.get("/api/v1/reports/brouwaangifte/{beer_id}/pdf")
def brew_declaration_pdf_api(beer_id: int, batch_id: int | None = None, db: Session = Depends(get_db)):
    from app.pdf import render_brew_declaration_pdf

    try:
        data = services.brew_declaration_data(db, beer_id, batch_id)
        content = render_brew_declaration_pdf(data)
    except BusinessRuleError as exc:
        return JSONResponse(status_code=409, content={"detail": {"code": exc.code, "message": exc.message}})
    return Response(content=content, media_type="application/pdf")


@app.get("/api/v1/batches/{batch_id}")
def get_batch(batch_id: int, db: Session = Depends(get_db)):
    batch = db.get(Batch, batch_id)
    if batch is None:
        return JSONResponse(status_code=404, content={"detail": "Batch not found"})
    return {
        **model_dict(batch),
        "ingredient_allocations": [
            model_dict(allocation) for allocation in db.query(BatchIngredientAllocation).filter_by(batch_id=batch.id).all()
        ],
        "transfers": [model_dict(transfer) for transfer in db.query(FermenterTransfer).filter_by(batch_id=batch.id).all()],
    }


@app.post("/api/v1/batches/{batch_id}/transfers", status_code=201)
def create_transfer(batch_id: int, payload: FermenterTransferCreate, db: Session = Depends(get_db)):
    payload.batch_id = batch_id
    transfer, warning = services.create_transfer(db, payload)
    return {"transfer": model_dict(transfer), "warning": warning}


@app.post("/api/v1/batches/{batch_id}/losses", status_code=201)
def create_wip_loss(batch_id: int, payload: WipLossCreate, db: Session = Depends(get_db)):
    payload.batch_id = batch_id
    loss = services.create_wip_loss(db, payload)
    return model_dict(loss)


@app.post("/api/v1/finished-good-lots", status_code=201)
def create_finished_good_lot(payload: FinishedGoodLotCreate, db: Session = Depends(get_db)):
    return model_dict(services.create_finished_good_lot(db, payload))


@app.post("/api/v1/releases", status_code=201)
def create_release(payload: ReleaseCreate, db: Session = Depends(get_db)):
    release, declaration = services.create_release(db, payload)
    return {"release": model_dict(release), "excise_declaration": declaration_dict(declaration)}


class CalculateRequest(BaseModel):
    release_for_consumption_id: int


@app.post("/api/v1/excise-declarations:calculate")
def calculate_excise(payload: CalculateRequest, db: Session = Depends(get_db)):
    release = db.get(ReleaseForConsumption, payload.release_for_consumption_id)
    if release is None:
        return JSONResponse(status_code=404, content={"detail": "Release not found"})
    declaration = services.create_excise_declaration(db, release)
    db.commit()
    return declaration_dict(declaration)


@app.get("/api/v1/excise-declarations/{declaration_id}")
def get_excise_declaration(declaration_id: int, db: Session = Depends(get_db)):
    declaration = db.get(ExciseDeclaration, declaration_id)
    if declaration is None:
        return JSONResponse(status_code=404, content={"detail": "Declaration not found"})
    return declaration_dict(declaration)


class PaymentRequest(BaseModel):
    paid_at: datetime | None = None


@app.post("/api/v1/excise-declarations/{declaration_id}/payment")
def pay_excise_declaration(declaration_id: int, payload: PaymentRequest, db: Session = Depends(get_db)):
    declaration = db.get(ExciseDeclaration, declaration_id)
    if declaration is None:
        return JSONResponse(status_code=404, content={"detail": "Declaration not found"})
    declaration.status = "PAID"
    declaration.paid_at = payload.paid_at or services.utc_now()
    db.commit()
    return declaration_dict(declaration)


@app.post("/api/v1/shipments", status_code=201)
def create_shipment(payload: ShipmentCreate, db: Session = Depends(get_db)):
    return model_dict(services.create_shipment(db, payload))


@app.get("/api/v1/stock-movements")
def stock_movements(
    type: str | None = None,
    ingredient_lot_id: int | None = None,
    finished_good_lot_id: int | None = None,
    batch_id: int | None = None,
    db: Session = Depends(get_db),
):
    query = db.query(StockMovement)
    if type:
        query = query.filter(StockMovement.type == type)
    if ingredient_lot_id is not None:
        query = query.filter(StockMovement.ingredient_lot_id == ingredient_lot_id)
    if finished_good_lot_id is not None:
        query = query.filter(StockMovement.finished_good_lot_id == finished_good_lot_id)
    if batch_id is not None:
        query = query.filter(StockMovement.batch_id == batch_id)
    return [model_dict(movement) for movement in query.order_by(StockMovement.id).all()]


@app.get("/api/v1/reports/werkregister")
def werkregister(db: Session = Depends(get_db)):
    return [model_dict(movement) for movement in db.query(StockMovement).order_by(StockMovement.id).all()]


@app.get("/api/v1/reports/basislijst/{version_id}")
def basislijst_report(version_id: int, db: Session = Depends(get_db)):
    version = db.get(BasislijstVersion, version_id)
    if version is None:
        return JSONResponse(status_code=404, content={"detail": "Basislijst not found"})
    return {
        **model_dict(version),
        "lines": [model_dict(line) for line in version.lines],
    }


@app.get("/api/v1/reports/ac4/{declaration_id}")
def ac4_report(declaration_id: int, db: Session = Depends(get_db)):
    declaration = db.get(ExciseDeclaration, declaration_id)
    if declaration is None:
        return JSONResponse(status_code=404, content={"detail": "Declaration not found"})
    return declaration_dict(declaration)


@app.get("/api/v1/settings/fermenter-overfill")
def get_overfill_setting(db: Session = Depends(get_db)):
    return {"key": "fermenter.overfill_percent", "value": str(services.get_overfill_percent(db))}


@app.put("/api/v1/settings/fermenter-overfill")
def update_overfill_setting(payload: SettingUpdate, db: Session = Depends(get_db)):
    value = services.set_overfill_percent(db, payload.value, payload.updated_by)
    return {"key": "fermenter.overfill_percent", "value": str(value)}


@app.get("/", include_in_schema=False)
def dashboard(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "batch_count": db.query(Batch).count(),
            "ingredient_lot_count": db.query(IngredientLot).count(),
            "finished_lot_count": db.query(FinishedGoodLot).count(),
        },
    )


def batch_ui_context(db: Session):
    return {
        "batches": db.query(Batch).order_by(Batch.id.desc()).all(),
        "beers": db.query(Beer).order_by(Beer.name).all(),
        "fermenters": services.active_fermenters(db),
        "fermenter_names": {
            fermenter.id: fermenter.name for fermenter in db.query(Fermenter).all()
        },
    }


@app.get("/batches", include_in_schema=False)
def batches_page(request: Request, db: Session = Depends(get_db), error: str | None = None):
    return templates.TemplateResponse(
        "batches.html",
        {"request": request, **batch_ui_context(db), "error": error},
    )


@app.post("/ui/batches/plan", include_in_schema=False)
def plan_batch_ui(
    request: Request,
    batch_number: str = Form(...),
    beer_id: int | None = Form(None),
    beer_type_id: int | None = Form(None),
    fermenter_id: str | None = Form(None),
    planned_volume_hl: Decimal = Form(...),
    production_date: date = Form(...),
    mash_start_at: datetime | None = Form(None),
    wort_at: datetime | None = Form(None),
    production_end_at: datetime | None = Form(None),
    remarks: str | None = Form(None),
    db: Session = Depends(get_db),
):
    try:
        selected_beer_id = beer_id or beer_type_id
        if selected_beer_id is None:
            raise BusinessRuleError("BEER_REQUIRED", "Naam bier is verplicht")
        services.plan_batch(
            db,
            BatchCreate(
                batch_number=batch_number,
                beer_id=selected_beer_id,
                fermenter_id=parse_optional_int_form(fermenter_id),
                planned_volume_hl=planned_volume_hl,
                production_date=production_date,
                mash_start_at=mash_start_at,
                wort_at=wort_at,
                production_end_at=production_end_at,
                remarks=remarks,
            ),
        )
        return RedirectResponse(url=f"/reports/brouwaangifte?beer_id={selected_beer_id}", status_code=303)
    except BusinessRuleError as exc:
        return templates.TemplateResponse(
            "batches.html",
            {"request": request, **batch_ui_context(db), "error": f"{exc.code}: {exc.message}"},
            status_code=409,
        )


def batch_start_context(db: Session, batch_id: int):
    batch = db.get(Batch, batch_id)
    if batch is None:
        raise BusinessRuleError("BATCH_NOT_FOUND", "Batch does not exist")
    if batch.status != "PLANNED":
        raise BusinessRuleError("BATCH_NOT_PLANNED", "Only a planned batch can be started")
    preview = services.preview_batch_production(db, batch)
    lot_options = []
    for lot in db.query(IngredientLot).filter_by(status="ACTIVE").order_by(IngredientLot.id).all():
        balance = services.lot_balance(db, lot.id)
        if balance > 0:
            lot_options.append(
                {
                    "lot": lot,
                    "ingredient": db.get(Ingredient, lot.ingredient_id),
                    "balance": balance,
                }
            )
    edit_rows = []
    for row in preview["rows"]:
        base = {
            "line": row["line"],
            "ingredient": row["ingredient"],
            "required": row["required"],
            "unit": row["unit"],
            "deferred": row["deferred"],
            "lot_options": [
                option
                for option in lot_options
                if option["ingredient"] and option["ingredient"].id == row["line"].ingredient_id
            ],
        }
        if row["deferred"]:
            edit_rows.append({**base, "lot": None, "quantity": None})
        elif row["allocations"]:
            for entry in row["allocations"]:
                edit_rows.append(
                    {
                        **base,
                        "lot": entry["lot"],
                        "quantity": entry["quantity"],
                        "allocation_unit": entry["unit"],
                    }
                )
        else:
            edit_rows.append(
                {
                    **base,
                    "lot": None,
                    "quantity": row["missing"] or row["required"],
                    "allocation_unit": row["ingredient"].unit if row["ingredient"] else row["unit"],
                }
            )
    for index, row in enumerate(edit_rows):
        row["index"] = index
    return {
        "batch": batch,
        "beer": batch.beer,
        "preview": preview,
        "edit_rows": edit_rows,
        "lot_options": lot_options,
        "fermenters": [
            fermenter
            for fermenter in services.active_fermenters(db)
            if services.fermenter_batch_conflict(db, fermenter.id, exclude_batch_id=batch.id) is None
        ],
        "selected_fermenter_id": batch.fermenter_id,
    }


@app.get("/batches/{batch_id}/start", include_in_schema=False)
def batch_start_page(request: Request, batch_id: int, db: Session = Depends(get_db)):
    token = ensure_csrf_token(request)
    response = templates.TemplateResponse(
        "batch_start.html",
        {"request": request, **batch_start_context(db, batch_id), "csrf_token": token},
    )
    return with_csrf_cookie(request, response)


@app.post("/ui/batches/{batch_id}/start", include_in_schema=False, dependencies=[Depends(require_loopback)])
async def start_batch_ui(request: Request, batch_id: int, db: Session = Depends(get_db)):
    form = await request.form()
    allocation_keys = sorted(
        (key for key in form.keys() if key.startswith("allocation_lot_")),
        key=lambda key: int(key.rsplit("_", 1)[1]),
    )
    review_submitted = bool(form.get("actual_volume_l") or form.get("fermenter_id") or allocation_keys)
    try:
        payload = None
        if review_submitted:
            validate_csrf(request, form.get("_csrf"))
            allocations = []
            for key in allocation_keys:
                index = key.rsplit("_", 1)[1]
                lot_id = parse_optional_int_form(form.get(key))
                quantity = parse_optional_decimal_form(form.get(f"allocation_quantity_{index}"))
                ingredient_id = parse_optional_int_form(form.get(f"allocation_ingredient_id_{index}"))
                line_id = parse_optional_int_form(form.get(f"allocation_line_id_{index}"))
                if lot_id is None or quantity is None:
                    raise BusinessRuleError("INCOMPLETE_ALLOCATION", "Selecteer een lot en geef een hoeveelheid op")
                allocations.append(
                    BatchAllocationCreate(
                        ingredient_lot_id=lot_id,
                        quantity=quantity,
                        addition_type=form.get(f"allocation_type_{index}", "MASH"),
                        ingredient_id=ingredient_id,
                        basislijst_line_id=line_id,
                    )
                )
            payload = BatchStartCreate(
                actual_volume_l=parse_optional_decimal_form(form.get("actual_volume_l")),
                fermenter_id=parse_optional_int_form(form.get("fermenter_id")),
                allocations=allocations if allocation_keys else None,
            )
        batch, _ = services.start_batch(db, batch_id, payload)
    except BusinessRuleError as exc:
        if review_submitted:
            return templates.TemplateResponse(
                "batch_start.html",
                {
                    "request": request,
                    **batch_start_context(db, batch_id),
                    "error": f"{exc.code}: {exc.message}",
                    "csrf_token": ensure_csrf_token(request),
                },
                status_code=409,
            )
        return templates.TemplateResponse(
            "batches.html",
            {"request": request, **batch_ui_context(db), "error": f"{exc.code}: {exc.message}"},
            status_code=409,
        )
    if review_submitted:
        return RedirectResponse(url=f"/reports/brouwaangifte?beer_id={batch.beer_id}", status_code=303)
    return RedirectResponse(url="/batches", status_code=303)


@app.post("/ui/batches", include_in_schema=False)
def create_batch_ui(
    request: Request,
    batch_number: str = Form(...),
    beer_id: int | None = Form(None),
    beer_type_id: int | None = Form(None),
    fermenter_id: str | None = Form(None),
    planned_volume_hl: Decimal = Form(...),
    production_date: date = Form(...),
    mash_start_at: datetime | None = Form(None),
    wort_at: datetime | None = Form(None),
    production_end_at: datetime | None = Form(None),
    remarks: str | None = Form(None),
    db: Session = Depends(get_db),
):
    try:
        selected_beer_id = beer_id or beer_type_id
        if selected_beer_id is None:
            raise BusinessRuleError("BEER_REQUIRED", "Naam bier is verplicht")
        services.create_batch(
            db,
            BatchCreate(
                batch_number=batch_number,
                beer_id=selected_beer_id,
                fermenter_id=parse_optional_int_form(fermenter_id),
                planned_volume_hl=planned_volume_hl,
                production_date=production_date,
                mash_start_at=mash_start_at,
                wort_at=wort_at,
                production_end_at=production_end_at,
                remarks=remarks,
            ),
        )
        return RedirectResponse(url="/batches", status_code=303)
    except BusinessRuleError as exc:
        return templates.TemplateResponse(
            "batches.html",
            {"request": request, **batch_ui_context(db), "error": f"{exc.code}: {exc.message}"},
            status_code=409,
        )


@app.get("/settings", include_in_schema=False)
def settings_page(request: Request, db: Session = Depends(get_db), message: str | None = None):
    return templates.TemplateResponse(
        "settings.html",
        {"request": request, "overfill_percent": services.get_overfill_percent(db), "message": message},
    )


@app.post("/ui/settings", include_in_schema=False)
def update_settings_ui(request: Request, overfill_percent: Decimal = Form(...), db: Session = Depends(get_db)):
    try:
        value = services.set_overfill_percent(db, overfill_percent, updated_by="ui")
        return RedirectResponse(url=f"/settings?message=Overfill factor is {value}%", status_code=303)
    except BusinessRuleError as exc:
        return templates.TemplateResponse(
            "settings.html",
            {"request": request, "overfill_percent": services.get_overfill_percent(db), "message": exc.message},
            status_code=409,
        )
