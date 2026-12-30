import base64
import csv
import hashlib
import io
import json
import os
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP
from urllib.parse import quote

import httpx
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app import brewfather_security, mistral_security
from app.config import settings
from app.errors import BusinessRuleError
from app.models import (
    AppSetting,
    AuditEvent,
    BasislijstLine,
    BasislijstVersion,
    Batch,
    Beer,
    Brewery,
    BatchIngredientAllocation,
    BrewDeclaration,
    Customer,
    CustomsOffice,
    ExciseDeclaration,
    ExciseDeclarationLine,
    ExciseRateVersion,
    FinishedGoodLot,
    Fermenter,
    FermenterTransfer,
    IncomingDocument,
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
    BasislijstLineCreate,
    BasislijstVersionCreate,
    BatchCreate,
    BatchStartCreate,
    BrewfatherRecipe,
    CustomsOfficeCreate,
    FermenterCreate,
    FermenterTransferCreate,
    FinishedGoodLotCreate,
    IncomingRow,
    IncomingReviewRow,
    IngredientCreate,
    IngredientLotCreate,
    ReleaseCreate,
    ShipmentCreate,
    TaxWarehouseCreate,
    WipLossCreate,
)


brewfather_connection_info = brewfather_security.connection_info
get_brewfather_credentials = brewfather_security.get_credentials
save_brewfather_credentials = brewfather_security.save_credentials
mistral_connection_info = mistral_security.connection_info
get_mistral_api_key = mistral_security.get_api_key
save_mistral_api_key = mistral_security.save_api_key


def _mistral_api_key(db: Session | None = None) -> str | None:
    if db is not None:
        return get_mistral_api_key(db)
    return (os.getenv("MISTRAL_API_KEY") or "").strip() or None


def dec(value) -> Decimal:
    return Decimal(str(value or 0))


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def money(value: Decimal) -> Decimal:
    return dec(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def floor_int(value: Decimal) -> int:
    return int(dec(value).to_integral_value(rounding=ROUND_FLOOR))


def audit(db: Session, entity_type: str, entity_id, action: str, actor: str | None = None, new_values=None):
    db.add(
        AuditEvent(
            entity_type=entity_type,
            entity_id=str(entity_id),
            action=action,
            actor_id=actor,
            new_values=new_values,
        )
    )


def get_overfill_percent(db: Session) -> Decimal:
    setting = db.query(AppSetting).filter_by(key="fermenter.overfill_percent").first()
    if setting is None:
        return dec(settings.default_overfill_percent)
    return dec(setting.value)


def set_overfill_percent(db: Session, value: Decimal, updated_by: str | None = None) -> Decimal:
    value = dec(value)
    if value < 0 or value > 100:
        raise BusinessRuleError("INVALID_OVERFILL_PERCENT", "Overfill percent must be between 0 and 100")
    setting = db.query(AppSetting).filter_by(key="fermenter.overfill_percent").first()
    old_value = setting.value if setting else None
    if setting is None:
        setting = AppSetting(key="fermenter.overfill_percent", value=str(value), data_type="decimal")
        db.add(setting)
    else:
        setting.value = str(value)
        setting.data_type = "decimal"
    setting.updated_by = updated_by
    setting.updated_at = utc_now()
    audit(
        db,
        "app_settings",
        setting.key,
        "UPDATE",
        updated_by,
        {"old": old_value, "new": str(value)},
    )
    db.commit()
    return value


def lot_balance(db: Session, lot_id: int) -> Decimal:
    movements = db.query(StockMovement).filter_by(ingredient_lot_id=lot_id).all()
    return sum((dec(movement.quantity) for movement in movements), Decimal("0"))


def finished_lot_balance(db: Session, lot_id: int) -> Decimal:
    movements = db.query(StockMovement).filter_by(finished_good_lot_id=lot_id).all()
    return sum((dec(movement.quantity) for movement in movements), Decimal("0"))


def fermenter_volume(db: Session, fermenter_id: int) -> Decimal:
    transfers = (
        db.query(FermenterTransfer)
        .filter(or_(FermenterTransfer.from_fermenter_id == fermenter_id, FermenterTransfer.to_fermenter_id == fermenter_id))
        .all()
    )
    volume = Decimal("0")
    for transfer in transfers:
        if transfer.to_fermenter_id == fermenter_id:
            volume += dec(transfer.volume_l)
        if transfer.from_fermenter_id == fermenter_id:
            volume -= dec(transfer.volume_l)
    return volume


def batch_tank_volume(db: Session, batch_id: int, fermenter_id: int) -> Decimal:
    transfers = db.query(FermenterTransfer).filter_by(batch_id=batch_id).all()
    volume = Decimal("0")
    for transfer in transfers:
        if transfer.to_fermenter_id == fermenter_id:
            volume += dec(transfer.volume_l)
        if transfer.from_fermenter_id == fermenter_id:
            volume -= dec(transfer.volume_l)
    return volume


def batch_tank_volumes(db: Session, batch: Batch) -> dict[int, Decimal]:
    transfers = db.query(FermenterTransfer).filter_by(batch_id=batch.id).all()
    fermenter_ids = {batch.fermenter_id} if batch.fermenter_id else set()
    for transfer in transfers:
        if transfer.from_fermenter_id:
            fermenter_ids.add(transfer.from_fermenter_id)
        if transfer.to_fermenter_id:
            fermenter_ids.add(transfer.to_fermenter_id)
    volumes = {fermenter_id: Decimal("0") for fermenter_id in fermenter_ids}
    for transfer in transfers:
        if transfer.from_fermenter_id:
            volumes[transfer.from_fermenter_id] -= dec(transfer.volume_l)
        if transfer.to_fermenter_id:
            volumes[transfer.to_fermenter_id] += dec(transfer.volume_l)
    if not transfers and batch.fermenter_id and batch.status == "IN_PRODUCTION":
        legacy_volume = dec(batch.actual_volume_l) if batch.actual_volume_l is not None else dec(batch.planned_volume_hl) * 100
        if legacy_volume > 0:
            volumes[batch.fermenter_id] = legacy_volume
    return {fermenter_id: volume for fermenter_id, volume in volumes.items() if volume > 0}


def active_fermenters(db: Session) -> list[Fermenter]:
    return (
        db.query(Fermenter)
        .join(TaxWarehouse, Fermenter.tax_warehouse_id == TaxWarehouse.id)
        .filter(TaxWarehouse.status == "ACTIVE")
        .order_by(Fermenter.name, Fermenter.id)
        .all()
    )


def capacity_warning(db: Session, fermenter: Fermenter, additional_l: Decimal) -> dict | None:
    projected = fermenter_volume(db, fermenter.id) + dec(additional_l)
    capacity = dec(fermenter.capacity_l)
    overfill_percent = get_overfill_percent(db)
    max_allowed = capacity * (Decimal("1") + overfill_percent / Decimal("100"))
    if projected > max_allowed:
        raise BusinessRuleError(
            "FERMENTER_CAPACITY_EXCEEDED",
            "Projected fermenter volume exceeds the configured maximum",
            {
                "projected_volume_l": str(projected),
                "capacity_l": str(capacity),
                "max_allowed_l": str(max_allowed),
                "overfill_percent": str(overfill_percent),
            },
        )
    if projected > capacity:
        return {
            "code": "FERMENTER_OVERFILL_WARNING",
            "message": "Projected volume exceeds nominal fermenter capacity",
            "projected_volume_l": str(projected),
            "capacity_l": str(capacity),
            "max_allowed_l": str(max_allowed),
            "overfill_percent": str(overfill_percent),
        }
    return None


def create_fermenter(db: Session, payload: FermenterCreate) -> Fermenter:
    warehouse = db.get(TaxWarehouse, payload.tax_warehouse_id)
    if warehouse is None or warehouse.status != "ACTIVE":
        raise BusinessRuleError("TAX_WAREHOUSE_INACTIVE", "Kies een actief belastingentrepot")
    if dec(payload.capacity_l) <= 0:
        raise BusinessRuleError("INVALID_CAPACITY", "Gistvatcapaciteit moet positief zijn")
    if dec(payload.headspace_percent) < 0 or dec(payload.headspace_percent) > 100:
        raise BusinessRuleError("INVALID_HEADSPACE", "Headspace moet tussen 0 en 100 procent liggen")
    fermenter = Fermenter(**payload.model_dump())
    db.add(fermenter)
    db.commit()
    db.refresh(fermenter)
    return fermenter


def receive_ingredient_lot(db: Session, payload: IngredientLotCreate) -> IngredientLot:
    ingredient = db.get(Ingredient, payload.ingredient_id)
    if ingredient is None:
        raise BusinessRuleError("INGREDIENT_NOT_FOUND", "Grondstof bestaat niet")
    if payload.supplier_id is not None and db.get(Supplier, payload.supplier_id) is None:
        raise BusinessRuleError("SUPPLIER_NOT_FOUND", "Leverancier bestaat niet")
    quantity = dec(payload.quantity)
    if quantity <= 0:
        raise BusinessRuleError("INVALID_QUANTITY", "Receipt quantity must be positive")
    quantity = _convert_quantity(quantity, payload.unit, ingredient.unit)
    received_at = payload.received_at or utc_now()
    lot = IngredientLot(
        ingredient_id=payload.ingredient_id,
        supplier_id=payload.supplier_id,
        lot_code=payload.lot_code,
        expiry_date=payload.expiry_date,
        received_at=received_at,
        status="ACTIVE",
    )
    db.add(lot)
    db.flush()
    db.add(
        Receipt(
            invoice_line_id=payload.invoice_line_id,
            ingredient_lot_id=lot.id,
            received_at=received_at,
            quantity=quantity,
            unit=ingredient.unit,
        )
    )
    db.add(
        StockMovement(
            type="RECEIPT",
            occurred_at=received_at,
            quantity=quantity,
            unit=ingredient.unit,
            ingredient_lot_id=lot.id,
            reference=f"LOT:{lot.lot_code}",
        )
    )
    audit(db, "ingredient_lots", lot.id, "RECEIPT", new_values={"lot_code": lot.lot_code})
    db.commit()
    return lot


_FERMENTABLE_CATEGORY_WORDS = (
    "mout",
    "malt",
    "suiker",
    "sugar",
    "fruit",
    "graan",
    "grain",
    "glucose",
    "honing",
    "honey",
    "candi",
    "zetmeel",
    "starch",
)
_NON_FERMENTABLE_CATEGORY_WORDS = (
    "hop",
    "gist",
    "yeast",
    "water",
    "klaring",
    "finings",
    "bentoniet",
    "gelatine",
    "vislijm",
    "zout",
    "salt",
    "mineraal",
    "mineral",
    "filter",
)


def fermentable_for_category(category: str, name: str = "") -> bool:
    text = f"{category or ''} {name or ''}".lower()
    if any(word in text for word in _NON_FERMENTABLE_CATEGORY_WORDS):
        return False
    return any(word in text for word in _FERMENTABLE_CATEGORY_WORDS)


def update_ingredient(
    db: Session,
    ingredient_id: int,
    payload: IngredientCreate,
) -> Ingredient:
    ingredient = db.get(Ingredient, ingredient_id)
    if ingredient is None:
        raise BusinessRuleError("INGREDIENT_NOT_FOUND", "Grondstof bestaat niet")
    try:
        name = (payload.name or "").strip()
        category = (payload.category or "").strip()
        unit = (payload.unit or "").strip()
        if not name or not category or not unit:
            raise BusinessRuleError(
                "INVALID_INGREDIENT",
                "Naam, categorie en eenheid zijn verplicht",
            )
        if dec(payload.min_stock) < 0:
            raise BusinessRuleError(
                "INVALID_MIN_STOCK",
                "Minimale voorraad mag niet negatief zijn",
            )
        normalized = normalize_alias(name)
        if any(
            other.id != ingredient.id and normalize_alias(other.name) == normalized
            for other in db.query(Ingredient).all()
        ):
            raise BusinessRuleError(
                "INGREDIENT_NAME_EXISTS",
                "Er bestaat al een grondstof met deze naam",
            )
        if (
            ingredient.unit.casefold() != unit.casefold()
            and db.query(IngredientLot).filter_by(ingredient_id=ingredient.id).first()
        ):
            raise BusinessRuleError(
                "INGREDIENT_UNIT_IN_USE",
                "De eenheid kan niet worden gewijzigd zolang er lots voor deze grondstof bestaan",
            )
        ingredient.name = name
        ingredient.category = category
        ingredient.unit = unit
        ingredient.min_stock = dec(payload.min_stock)
        ingredient.fermentable = payload.fermentable
        db.commit()
    except BusinessRuleError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise BusinessRuleError(
            "INGREDIENT_SAVE_FAILED",
            "De grondstoffiche kon niet worden opgeslagen",
        ) from exc
    db.refresh(ingredient)
    return ingredient


def normalize_alias(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value or "").casefold()
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", normalized).split())


def canonical_ingredient_candidates(
    db: Session,
    raw_name: str,
    supplier_id: int | None = None,
) -> list[Ingredient]:
    normalized = normalize_alias(raw_name)
    if not normalized:
        return []
    ingredients = db.query(Ingredient).all()
    canonical = [ingredient for ingredient in ingredients if normalize_alias(ingredient.name) == normalized]
    if canonical:
        return canonical
    matches = []
    aliases = db.query(IngredientAlias).filter_by(normalized_name=normalized).all()
    for alias in aliases:
        if supplier_id is None:
            if alias.supplier_id is not None:
                continue
        elif alias.supplier_id not in (None, supplier_id):
            continue
        ingredient = db.get(Ingredient, alias.ingredient_id)
        if ingredient and ingredient not in matches:
            matches.append(ingredient)
    return matches


def add_ingredient_alias(
    db: Session,
    ingredient_id: int,
    alias_name: str,
    supplier_id: int | None = None,
    source: str = "MANUAL",
) -> IngredientAlias:
    if source not in {"MANUAL", "AI"}:
        raise BusinessRuleError("INVALID_ALIAS_SOURCE", "Ongeldige aliasbron")
    ingredient = db.get(Ingredient, ingredient_id)
    if ingredient is None:
        raise BusinessRuleError("INGREDIENT_NOT_FOUND", "Canonieke grondstof bestaat niet")
    if supplier_id is not None and db.get(Supplier, supplier_id) is None:
        raise BusinessRuleError("SUPPLIER_NOT_FOUND", "Leverancier bestaat niet")
    normalized = normalize_alias(alias_name)
    if not normalized:
        raise BusinessRuleError("INVALID_ALIAS", "Aliasnaam is leeg")
    for other in db.query(Ingredient).all():
        if other.id != ingredient.id and normalize_alias(other.name) == normalized:
            raise BusinessRuleError(
                "ALIAS_CONFLICT",
                f"{alias_name} is al de canonieke naam van {other.name}",
            )
    for alias in db.query(IngredientAlias).filter_by(normalized_name=normalized).all():
        if supplier_id is None:
            applies = alias.supplier_id is None
        else:
            applies = alias.supplier_id in (None, supplier_id)
        if not applies:
            continue
        if alias.ingredient_id == ingredient.id:
            return alias
        raise BusinessRuleError(
            "ALIAS_CONFLICT",
            f"{alias_name} is al gekoppeld aan een andere canonieke grondstof",
        )
    alias = IngredientAlias(
        ingredient_id=ingredient.id,
        alias_name=alias_name.strip(),
        normalized_name=normalized,
        supplier_id=supplier_id,
        source=source,
    )
    db.add(alias)
    db.commit()
    db.refresh(alias)
    return alias


def suggest_canonical_ingredients(
    db: Session,
    raw_name: str,
    supplier_id: int | None = None,
) -> list[Ingredient]:
    exact = canonical_ingredient_candidates(db, raw_name, supplier_id)
    if exact:
        return exact[:5]
    api_key = _mistral_api_key(db)
    if not api_key:
        raise BusinessRuleError(
            "AI_NOT_CONFIGURED",
            "Voeg een Mistral API key toe via Instellingen of zet MISTRAL_API_KEY in de environment voor AI-aliasvoorstellen",
        )
    ingredients = db.query(Ingredient).all()
    if not ingredients:
        return []
    catalog = [
        {
            "id": ingredient.id,
            "name": ingredient.name,
            "aliases": [alias.alias_name for alias in ingredient.aliases],
        }
        for ingredient in ingredients
    ]
    supplier = db.get(Supplier, supplier_id) if supplier_id else None
    prompt = (
        "Map this supplier raw-material name to canonical brewery ingredients. "
        "Return only JSON with a candidates array containing at most 5 objects with "
        "ingredient_id and reason. Use only IDs from the catalog and do not invent IDs. "
        "If there is no reliable match, return an empty candidates array. "
        f"Supplier: {supplier.name if supplier else 'unknown'}. Raw material name: {raw_name}. "
        f"Canonical catalog: {json.dumps(catalog, ensure_ascii=False)}"
    )
    import httpx

    try:
        with httpx.Client(timeout=60) as client:
            response = client.post(
                "https://api.mistral.ai/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": os.getenv("MISTRAL_CHAT_MODEL", "mistral-small-latest"),
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0,
                },
            )
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPError as exc:
        raise BusinessRuleError("AI_REQUEST_FAILED", "Mistral AI kon geen aliasvoorstel maken") from exc
    try:
        content = payload["choices"][0]["message"]["content"]
        extracted = json.loads(content)
        candidates = extracted["candidates"]
        if not isinstance(candidates, list):
            raise ValueError("candidates is geen lijst")
        ids = [int(candidate["ingredient_id"]) for candidate in candidates]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise BusinessRuleError("AI_EXTRACTION_INVALID", "Ongeldig AI-aliasvoorstel") from exc
    by_id = {ingredient.id: ingredient for ingredient in ingredients}
    return [by_id[ingredient_id] for ingredient_id in ids if ingredient_id in by_id][:5]


_IMPORT_FIELD_ALIASES = {
    "ingredient": ("ingredient", "grondstof", "name", "naam", "product"),
    "category": ("category", "categorie"),
    "unit": ("unit", "eenheid"),
    "lot_code": ("lot_code", "lot", "lotnummer", "batch", "batchnummer"),
    "quantity": ("quantity", "hoeveelheid"),
    "expiry_date": ("expiry_date", "houdbaar_tot", "vervaldatum"),
    "supplier": ("supplier", "leverancier"),
    "delivery_note": ("delivery_note", "leveringsbon", "leveringsbonnummer"),
    "received_at": ("received_at", "ontvangstdatum"),
}


def _import_value(row: dict, field: str):
    for alias in _IMPORT_FIELD_ALIASES[field]:
        value = row.get(alias)
        if value is not None and str(value).strip() != "":
            return value
    return None


def _parse_import_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise BusinessRuleError("INVALID_IMPORT_DATE", f"Onbekende datum: {text}")


def _parse_import_datetime(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    try:
        return datetime.fromisoformat(str(value).strip())
    except ValueError:
        try:
            return datetime.combine(_parse_import_date(value), datetime.min.time())
        except BusinessRuleError as exc:
            raise BusinessRuleError("INVALID_IMPORT_DATE", f"Onbekende datum/tijd: {value}") from exc


def _normalize_incoming_mapping(row: dict) -> dict:
    return {
        str(key).strip().lower().replace(" ", "_").replace("-", "_"): value
        for key, value in row.items()
        if key is not None
    }


def _incoming_row_from_mapping(row: dict) -> IncomingRow:
    normalized = _normalize_incoming_mapping(row)
    ingredient = _import_value(normalized, "ingredient")
    unit = _import_value(normalized, "unit")
    lot_code = _import_value(normalized, "lot_code")
    quantity_value = _import_value(normalized, "quantity")
    if not ingredient or not unit or not lot_code or quantity_value is None:
        raise BusinessRuleError(
            "INVALID_IMPORT_ROW",
            "Elke regel vereist ingredient, unit, lot_code en quantity",
        )
    try:
        quantity = Decimal(str(quantity_value).replace(",", "."))
    except (InvalidOperation, ValueError) as exc:
        raise BusinessRuleError("INVALID_IMPORT_QUANTITY", f"Ongeldige hoeveelheid: {quantity_value}") from exc
    if quantity <= 0:
        raise BusinessRuleError("INVALID_IMPORT_QUANTITY", "Hoeveelheid moet positief zijn")
    return IncomingRow(
        ingredient=str(ingredient).strip(),
        category=str(_import_value(normalized, "category") or "RAW_MATERIAL").strip(),
        unit=str(unit).strip(),
        lot_code=str(lot_code).strip(),
        quantity=quantity,
        expiry_date=_parse_import_date(_import_value(normalized, "expiry_date")),
        supplier=str(_import_value(normalized, "supplier")).strip() if _import_value(normalized, "supplier") else None,
        delivery_note=str(_import_value(normalized, "delivery_note")).strip()
        if _import_value(normalized, "delivery_note")
        else None,
        received_at=_parse_import_datetime(_import_value(normalized, "received_at")),
    )


_REVIEW_REQUIRED_FIELDS = {
    "ingredient": "grondstof",
    "unit": "eenheid",
    "lot_code": "lotnummer",
    "quantity": "hoeveelheid",
}


def _review_text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    return str(value)


def _review_quantity(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else str(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return str(value)
        return number if number.is_finite() else str(value)
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", text):
        decimals = re.split(r"[.,]", text)[-1]
        if "," in text and len(decimals) > 2:
            return text
        try:
            return Decimal(text.replace(",", "."))
        except InvalidOperation:
            return text
    return text


def _review_date(value, with_time: bool = False):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        return _parse_import_datetime(value) if with_time else _parse_import_date(value)
    except BusinessRuleError:
        return str(value).strip()


def _incoming_review_row_from_mapping(raw) -> IncomingReviewRow:
    if isinstance(raw, IncomingReviewRow):
        return raw
    if not isinstance(raw, dict):
        return IncomingReviewRow(warnings=["Ongeldige AI-regel; vul de gegevens handmatig in"])
    normalized = _normalize_incoming_mapping(raw)
    quantity = _review_quantity(_import_value(normalized, "quantity"))
    expiry_date = _review_date(_import_value(normalized, "expiry_date"))
    received_at = _review_date(_import_value(normalized, "received_at"), with_time=True)
    warnings = []
    raw_warnings = raw.get("warnings", [])
    if isinstance(raw_warnings, list):
        warnings.extend(str(item) for item in raw_warnings)
    elif raw_warnings:
        warnings.append(str(raw_warnings))
    for field, label in _REVIEW_REQUIRED_FIELDS.items():
        value = _import_value(normalized, field)
        if value is None or not str(value).strip():
            warnings.append(f"{label} ontbreekt; vul aan")
    if isinstance(quantity, str):
        warnings.append("Controleer hoeveelheid en eenheid")
    elif isinstance(quantity, Decimal) and quantity <= 0:
        warnings.append("Hoeveelheid moet positief zijn")
    if isinstance(expiry_date, str):
        warnings.append("Controleer houdbaarheidsdatum")
    if isinstance(received_at, str):
        warnings.append("Controleer ontvangstdatum")
    return IncomingReviewRow(
        ingredient=_review_text(_import_value(normalized, "ingredient")),
        category=_review_text(_import_value(normalized, "category")) or "RAW_MATERIAL",
        unit=_review_text(_import_value(normalized, "unit")),
        lot_code=_review_text(_import_value(normalized, "lot_code")),
        quantity=quantity,
        expiry_date=expiry_date,
        supplier=_review_text(_import_value(normalized, "supplier")),
        delivery_note=_review_text(_import_value(normalized, "delivery_note")),
        received_at=received_at,
        warnings=list(dict.fromkeys(warnings)),
    )


def _incoming_review_row_to_import(row, index: int) -> IncomingRow:
    data = row.model_dump() if isinstance(row, IncomingReviewRow) else dict(row)
    normalized = _normalize_incoming_mapping(data)
    missing = []
    for field, label in _REVIEW_REQUIRED_FIELDS.items():
        value = _import_value(normalized, field)
        if value is None or not str(value).strip():
            missing.append(label)
    if missing:
        raise BusinessRuleError(
            "INCOMPLETE_REVIEW_ROW",
            f"Regel {index}: vul {', '.join(missing)} in",
        )
    try:
        return _incoming_row_from_mapping(data)
    except BusinessRuleError as exc:
        raise BusinessRuleError("INVALID_REVIEW_ROW", f"Regel {index}: {exc.message}") from exc


def _parse_ai_json_object(content) -> dict:
    if isinstance(content, dict):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text", ""), str):
                parts.append(part["text"])
        content = "".join(parts)
    if not isinstance(content, str):
        raise ValueError("AI-content is geen tekst")
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise
        payload = json.loads(text[start : end + 1])
    if not isinstance(payload, dict):
        raise ValueError("AI-response is geen JSON-object")
    return payload


def parse_incoming_file(filename: str, content: bytes) -> list[IncomingRow]:
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    mappings = []
    if suffix == "csv":
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise BusinessRuleError("INVALID_CSV", "CSV-bestand moet UTF-8 zijn") from exc
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;")
        except csv.Error:
            dialect = csv.excel
        mappings = list(csv.DictReader(io.StringIO(text), dialect=dialect))
    elif suffix in {"xlsx", "xlsm"}:
        try:
            from openpyxl import load_workbook

            workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
            sheet = workbook.active
            values = sheet.iter_rows(values_only=True)
            headers = next(values)
            mappings = [dict(zip(headers, row)) for row in values]
        except BusinessRuleError:
            raise
        except Exception as exc:
            raise BusinessRuleError("INVALID_EXCEL", "Excel-bestand heeft geen geldige koprij of structuur") from exc
    else:
        raise BusinessRuleError("UNSUPPORTED_IMPORT", "Alleen CSV- en Excel-bestanden (.csv/.xlsx) worden ondersteund")
    rows = [
        _incoming_row_from_mapping(row)
        for row in mappings
        if any(value is not None and str(value).strip() != "" for value in row.values())
    ]
    if not rows:
        raise BusinessRuleError("EMPTY_IMPORT", "Het bestand bevat geen importregels")
    return rows


def import_incoming_rows(
    db: Session,
    rows: list[IncomingRow | IncomingReviewRow | dict],
    document: IncomingDocument | None = None,
) -> dict:
    if not rows:
        raise BusinessRuleError("EMPTY_IMPORT", "Geen importregels om te verwerken")
    summary = {"ingredients_created": 0, "lots_created": 0, "lots_supplemented": 0}
    try:
        if document is not None:
            db.add(document)
            db.flush()
        for index, raw_row in enumerate(rows, start=1):
            if isinstance(raw_row, IncomingRow):
                row = raw_row
            elif isinstance(raw_row, (IncomingReviewRow, dict)):
                row = _incoming_review_row_to_import(raw_row, index)
            else:
                row = IncomingRow.model_validate(raw_row)
            supplier = None
            if document is not None and document.supplier_id:
                supplier = db.get(Supplier, document.supplier_id)
            if row.supplier:
                supplier = db.query(Supplier).filter(Supplier.name.ilike(row.supplier)).first()
                if supplier is None:
                    supplier = Supplier(name=row.supplier)
                    db.add(supplier)
                    db.flush()
            candidates = canonical_ingredient_candidates(
                db,
                row.ingredient,
                supplier.id if supplier else None,
            )
            if len(candidates) > 1:
                raise BusinessRuleError(
                    "AMBIGUOUS_INGREDIENT",
                    f"Meerdere canonieke grondstoffen passen op {row.ingredient}; kies er handmatig één",
                )
            ingredient = candidates[0] if candidates else None
            if ingredient is None:
                ingredient = Ingredient(
                    name=row.ingredient,
                    category=row.category or "RAW_MATERIAL",
                    unit=row.unit,
                    min_stock=0,
                    fermentable=fermentable_for_category(row.category, row.ingredient),
                )
                db.add(ingredient)
                db.flush()
                summary["ingredients_created"] += 1
            elif ingredient.unit.lower() != row.unit.lower():
                raise BusinessRuleError(
                    "UNIT_MISMATCH",
                    f"Eenheid voor {ingredient.name} is {ingredient.unit}, niet {row.unit}",
                )
            received_at = row.received_at or utc_now()
            lot = db.query(IngredientLot).filter_by(
                ingredient_id=ingredient.id,
                lot_code=row.lot_code,
            ).first()
            if lot is None:
                lot = IngredientLot(
                    ingredient_id=ingredient.id,
                    supplier_id=supplier.id if supplier else None,
                    incoming_document_id=document.id if document else None,
                    lot_code=row.lot_code,
                    expiry_date=row.expiry_date,
                    received_at=received_at,
                    status="ACTIVE",
                )
                db.add(lot)
                db.flush()
                summary["lots_created"] += 1
                action = "RECEIPT"
            else:
                summary["lots_supplemented"] += 1
                action = "SUPPLEMENT"
            reference = row.delivery_note or (document.delivery_note_number if document else None) or f"LOT:{lot.lot_code}"
            db.add(
                Receipt(
                    ingredient_lot_id=lot.id,
                    incoming_document_id=document.id if document else None,
                    received_at=received_at,
                    quantity=row.quantity,
                    unit=row.unit,
                )
            )
            db.add(
                StockMovement(
                    type="RECEIPT",
                    occurred_at=received_at,
                    quantity=row.quantity,
                    unit=row.unit,
                    ingredient_lot_id=lot.id,
                    reference=reference,
                    created_by="incoming_import",
                )
            )
            audit(
                db,
                "ingredient_lots",
                lot.id,
                action,
                actor="incoming_import",
                new_values={"quantity": str(row.quantity), "document_id": document.id if document else None},
            )
        db.commit()
    except BusinessRuleError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise BusinessRuleError("IMPORT_FAILED", "Import mislukt; controleer de regelgegevens") from exc
    return summary


def extract_incoming_document(
    document: IncomingDocument,
    db: Session | None = None,
) -> list[IncomingReviewRow]:
    api_key = _mistral_api_key(db)
    if not api_key:
        raise BusinessRuleError(
            "AI_NOT_CONFIGURED",
            "Voeg een Mistral API key toe via Instellingen of zet MISTRAL_API_KEY in de environment om AI-extractie te gebruiken",
        )
    if not document.file_data:
        raise BusinessRuleError("EMPTY_DOCUMENT", "Het geüploade document is leeg")
    if document.content_type == "application/pdf":
        document_payload = {
            "type": "document_url",
            "document_url": f"data:application/pdf;base64,{base64.b64encode(document.file_data).decode('ascii')}",
        }
    elif document.content_type.startswith("image/"):
        document_payload = {
            "type": "image_url",
            "image_url": f"data:{document.content_type};base64,{base64.b64encode(document.file_data).decode('ascii')}",
        }
    else:
        raise BusinessRuleError("UNSUPPORTED_DOCUMENT", "AI-extractie ondersteunt PDF- en afbeeldingsbestanden")
    import httpx

    prompt = (
        "Extract the best possible incoming brewery raw-material lines from this delivery document. "
        "Return only a JSON object with an items array and an optional warnings array. "
        "Each item may contain ingredient, category, unit, lot_code, quantity, expiry_date, "
        "supplier, delivery_note, received_at and warnings. Use null for missing or uncertain "
        "values and do not invent values. Keep rows with missing lot codes so a reviewer can "
        "complete them. Normalize unambiguous dates to ISO format and decimal-comma quantities, "
        "but preserve ambiguous text and explain it in warnings. Do not include packaging or "
        "administrative rows unless they are ingredients."
    )
    try:
        with httpx.Client(timeout=120) as client:
            headers = {"Authorization": f"Bearer {api_key}"}
            ocr_response = client.post(
                "https://api.mistral.ai/v1/ocr",
                headers=headers,
                json={
                    "model": os.getenv("MISTRAL_OCR_MODEL", "mistral-ocr-latest"),
                    "document": document_payload,
                },
            )
            ocr_response.raise_for_status()
            ocr_payload = ocr_response.json()
            pages = ocr_payload.get("pages", []) if isinstance(ocr_payload, dict) else []
            if not isinstance(pages, list):
                raise BusinessRuleError("AI_EXTRACTION_INVALID", "Mistral AI gaf een ongeldige OCR-response")
            markdown = "\n\n".join(
                page.get("markdown", "") for page in pages if isinstance(page, dict)
            )
            if not markdown.strip():
                raise BusinessRuleError("AI_EXTRACTION_EMPTY", "Mistral AI gaf geen leesbare documenttekst")
            chat_response = client.post(
                "https://api.mistral.ai/v1/chat/completions",
                headers=headers,
                json={
                    "model": os.getenv("MISTRAL_CHAT_MODEL", "mistral-small-latest"),
                    "messages": [
                        {"role": "system", "content": prompt},
                        {"role": "user", "content": markdown},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0,
                },
            )
            chat_response.raise_for_status()
            chat_payload = chat_response.json()
    except BusinessRuleError:
        raise
    except httpx.HTTPError as exc:
        raise BusinessRuleError("AI_REQUEST_FAILED", "Mistral AI kon het document niet lezen") from exc
    except (ValueError, TypeError) as exc:
        raise BusinessRuleError("AI_REQUEST_FAILED", "Mistral AI gaf een ongeldige response") from exc
    try:
        content = chat_payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise BusinessRuleError("AI_EXTRACTION_INVALID", "Mistral AI gaf geen geldige extractie") from exc
    try:
        extracted = _parse_ai_json_object(content)
        items = extracted.get("items")
        if not isinstance(items, list) or not items:
            raise ValueError("items is leeg")
        rows = []
        for item in items:
            try:
                rows.append(_incoming_review_row_from_mapping(item))
            except (BusinessRuleError, TypeError, ValueError, AttributeError, ArithmeticError):
                rows.append(
                    IncomingReviewRow(
                        warnings=["Ongeldige AI-regel; vul de gegevens handmatig in"]
                    )
                )
        return rows
    except (ValueError, KeyError, TypeError) as exc:
        raise BusinessRuleError("AI_EXTRACTION_INVALID", "Mistral AI extractie heeft een ongeldig formaat") from exc


def extract_brewfather_recipe(
    document: IncomingDocument,
    db: Session | None = None,
) -> BrewfatherRecipe:
    api_key = _mistral_api_key(db)
    if not api_key:
        raise BusinessRuleError(
            "AI_NOT_CONFIGURED",
            "Voeg een Mistral API key toe via Instellingen of zet MISTRAL_API_KEY in de environment om Brewfather PDF's te lezen",
        )
    if document.content_type != "application/pdf":
        raise BusinessRuleError("UNSUPPORTED_DOCUMENT", "Alleen PDF-bestanden worden ondersteund")
    if not document.file_data:
        raise BusinessRuleError("EMPTY_DOCUMENT", "Het geüploade PDF-bestand is leeg")
    document_payload = {
        "type": "document_url",
        "document_url": f"data:application/pdf;base64,{base64.b64encode(document.file_data).decode('ascii')}",
    }
    prompt = (
        "Extract a brewing recipe from this Brewfather PDF export. Return only a JSON object with "
        "beer_name, plato, brewing_yield, source_volume_l, version_number and items. Each item in "
        "items must contain ingredient, quantity_per_hl, unit and post_fermentation. Calculate "
        "quantity_per_hl from the stated batch volume (quantity divided by volume in hectoliters). "
        "If the PDF already states amounts per hectoliter, use those values. Use the unit shown in "
        "the PDF and null for missing optional values. Do not invent values."
    )
    import httpx

    try:
        with httpx.Client(timeout=120) as client:
            headers = {"Authorization": f"Bearer {api_key}"}
            ocr_response = client.post(
                "https://api.mistral.ai/v1/ocr",
                headers=headers,
                json={
                    "model": os.getenv("MISTRAL_OCR_MODEL", "mistral-ocr-latest"),
                    "document": document_payload,
                },
            )
            ocr_response.raise_for_status()
            ocr_payload = ocr_response.json()
            pages = ocr_payload.get("pages", []) if isinstance(ocr_payload, dict) else []
            if not isinstance(pages, list):
                raise BusinessRuleError("AI_EXTRACTION_INVALID", "Mistral AI gaf een ongeldige OCR-response")
            markdown = "\n\n".join(
                page.get("markdown", "") for page in pages if isinstance(page, dict)
            )
            if not markdown.strip():
                raise BusinessRuleError("AI_EXTRACTION_EMPTY", "Mistral AI gaf geen leesbare PDF-tekst")
            chat_response = client.post(
                "https://api.mistral.ai/v1/chat/completions",
                headers=headers,
                json={
                    "model": os.getenv("MISTRAL_CHAT_MODEL", "mistral-small-latest"),
                    "messages": [
                        {"role": "system", "content": prompt},
                        {"role": "user", "content": markdown},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0,
                },
            )
            chat_response.raise_for_status()
            chat_payload = chat_response.json()
    except BusinessRuleError:
        raise
    except httpx.HTTPError as exc:
        raise BusinessRuleError("AI_REQUEST_FAILED", "Mistral AI kon de Brewfather PDF niet lezen") from exc
    except (ValueError, TypeError) as exc:
        raise BusinessRuleError("AI_REQUEST_FAILED", "Mistral AI gaf een ongeldige response") from exc
    try:
        content = chat_payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise BusinessRuleError("AI_EXTRACTION_INVALID", "Mistral AI gaf geen geldige extractie") from exc
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if not isinstance(content, str):
        raise BusinessRuleError("AI_EXTRACTION_INVALID", "Mistral AI gaf geen geldige extractie")
    try:
        extracted = json.loads(content)
        if not isinstance(extracted.get("items"), list) or not extracted["items"]:
            raise ValueError("items is leeg")
        return BrewfatherRecipe.model_validate(extracted)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise BusinessRuleError("AI_EXTRACTION_INVALID", "Brewfather extractie heeft een ongeldig formaat") from exc


_BREWFATHER_API_ROOT = "https://api.brewfather.app/v2"
_BREWFATHER_HASH_FIELDS = (
    "name",
    "batchSize",
    "og",
    "plato",
    "efficiency",
    "mashEfficiency",
    "fermentables",
    "hops",
    "miscs",
    "yeasts",
)
_BREWFATHER_HASH_INGREDIENT_FIELDS = (
    "name",
    "amount",
    "unit",
    "use",
    "type",
    "grainCategory",
    "notFermentable",
)


def _brewfather_get(db: Session, path: str, params: dict | None = None):
    credentials = get_brewfather_credentials(db)
    if credentials is None:
        raise BusinessRuleError(
            "BREWFATHER_NOT_CONFIGURED",
            "Configureer je Brewfather UserID en API key via Configuratie",
        )
    user_id, api_key = credentials
    token = base64.b64encode(f"{user_id}:{api_key}".encode("utf-8")).decode("ascii")
    try:
        with httpx.Client(timeout=30) as client:
            response = client.get(
                f"{_BREWFATHER_API_ROOT}{path}",
                headers={"Authorization": f"Basic {token}"},
                params=params,
            )
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        if status_code in {401, 403}:
            raise BusinessRuleError(
                "BREWFATHER_AUTH_FAILED",
                "Brewfather weigert de inloggegevens of de scope recipes.read ontbreekt",
            ) from exc
        if status_code == 429:
            raise BusinessRuleError(
                "BREWFATHER_RATE_LIMIT",
                "Brewfather limiet bereikt; probeer het later opnieuw",
            ) from exc
        raise BusinessRuleError(
            "BREWFATHER_REQUEST_FAILED",
            f"Brewfather API gaf HTTP {status_code}",
        ) from exc
    except httpx.HTTPError as exc:
        raise BusinessRuleError(
            "BREWFATHER_REQUEST_FAILED",
            "Brewfather API is niet bereikbaar",
        ) from exc
    try:
        return response.json()
    except ValueError as exc:
        raise BusinessRuleError(
            "BREWFATHER_RESPONSE_INVALID",
            "Brewfather API gaf geen geldige JSON",
        ) from exc


def brewfather_recipe_matches_folder(raw_recipe: dict, folder: str) -> bool:
    if folder != brewfather_security.BREWFATHER_FOLDER_MASTERS:
        return False
    if "path" not in raw_recipe:
        return True
    path = str(raw_recipe.get("path") or "").replace("\\", "/").strip().strip("/")
    return path == brewfather_security.BREWFATHER_FOLDER_MASTERS or path.startswith(
        f"{brewfather_security.BREWFATHER_FOLDER_MASTERS}/"
    )


def list_brewfather_recipes(db: Session, folder: str | None = None) -> list[dict]:
    recipes = []
    start_after = None
    while True:
        params = {"complete": "true", "limit": 50}
        if start_after:
            params["start_after"] = start_after
        payload = _brewfather_get(db, "/recipes", params=params)
        if not isinstance(payload, list) or any(not isinstance(item, dict) for item in payload):
            raise BusinessRuleError(
                "BREWFATHER_RESPONSE_INVALID",
                "Brewfather API gaf een ongeldige receptenlijst",
            )
        recipes.extend(payload)
        if len(payload) < 50:
            break
        start_after = _api_text(payload[-1].get("_id"))
        if not start_after:
            raise BusinessRuleError(
                "BREWFATHER_RESPONSE_INVALID",
                "Brewfather API gaf geen paginering-ID",
            )
    if folder is None:
        return recipes
    return [recipe for recipe in recipes if brewfather_recipe_matches_folder(recipe, folder)]


def get_brewfather_recipe(db: Session, recipe_id: str, folder: str | None = None) -> dict:
    payload = _brewfather_get(db, f"/recipes/{quote(recipe_id, safe='')}")
    if not isinstance(payload, dict):
        raise BusinessRuleError(
            "BREWFATHER_RESPONSE_INVALID",
            "Brewfather API gaf een ongeldig recept",
        )
    if folder is not None and not brewfather_recipe_matches_folder(payload, folder):
        raise BusinessRuleError(
            "BREWFATHER_FOLDER_MISMATCH",
            "Alleen recepten uit de map Masters kunnen worden geïmporteerd",
        )
    return payload


def _api_text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _api_boolean(value) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "on", "ja"}
    return bool(value)


def _positive_decimal(value, label: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise BusinessRuleError(
            "BREWFATHER_RECIPE_INVALID",
            f"Ongeldige numerieke waarde voor {label}",
        ) from exc
    if not number.is_finite() or number <= 0:
        raise BusinessRuleError(
            "BREWFATHER_RECIPE_INVALID",
            f"{label} moet een positief getal zijn",
        )
    return number


def brewfather_content_hash(raw_recipe: dict) -> str:
    content = {}
    for field in _BREWFATHER_HASH_FIELDS:
        if field not in raw_recipe:
            continue
        value = raw_recipe[field]
        if field in {"fermentables", "hops", "miscs", "yeasts"} and isinstance(value, list):
            value = [
                {
                    key: item[key]
                    for key in _BREWFATHER_HASH_INGREDIENT_FIELDS
                    if isinstance(item, dict) and key in item
                }
                if isinstance(item, dict)
                else item
                for item in value
            ]
        content[field] = value
    serialized = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _plato_from_gravity(gravity: Decimal) -> Decimal:
    plato = (
        Decimal("-616.868")
        + Decimal("1111.14") * gravity
        - Decimal("630.272") * gravity * gravity
        + Decimal("135.997") * gravity * gravity * gravity
    )
    return plato.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def brewfather_recipe_from_api(raw_recipe: dict) -> BrewfatherRecipe:
    if not isinstance(raw_recipe, dict):
        raise BusinessRuleError("BREWFATHER_RECIPE_INVALID", "Brewfather gaf een ongeldig recept")
    recipe_id = _api_text(raw_recipe.get("_id"))
    beer_name = _api_text(raw_recipe.get("name"))
    if not recipe_id or not beer_name:
        raise BusinessRuleError(
            "BREWFATHER_RECIPE_INVALID",
            "Brewfather-recept mist een ID of naam",
        )
    batch_size = _positive_decimal(raw_recipe.get("batchSize"), "batchSize")
    items = []
    warnings = []
    collections = (
        ("fermentables", "kg", "FERMENTABLE"),
        ("hops", "g", "HOP"),
        ("miscs", None, "MISC"),
        ("yeasts", None, "YEAST"),
    )
    for collection, default_unit, default_category in collections:
        entries = raw_recipe.get(collection) or []
        if not isinstance(entries, list):
            raise BusinessRuleError(
                "BREWFATHER_RECIPE_INVALID",
                f"Brewfather-veld {collection} is geen lijst",
            )
        for entry in entries:
            if not isinstance(entry, dict):
                warnings.append(f"Ongeldig ingrediëntobject in {collection} overgeslagen")
                continue
            ingredient = _api_text(entry.get("name"))
            if not ingredient or entry.get("amount") is None:
                warnings.append(
                    f"{ingredient or f'Onbekend ingrediënt in {collection}'}: naam of hoeveelheid ontbreekt; regel overgeslagen"
                )
                continue
            try:
                amount = _positive_decimal(entry.get("amount"), ingredient)
            except BusinessRuleError:
                warnings.append(f"{ingredient}: ongeldige hoeveelheid; regel overgeslagen")
                continue
            unit = _api_text(entry.get("unit")) or default_unit
            if not unit:
                warnings.append(f"{ingredient}: eenheid ontbreekt; regel overgeslagen")
                continue
            quantity = (amount * Decimal("100") / batch_size).quantize(
                Decimal("0.000001"), rounding=ROUND_HALF_UP
            )
            if quantity <= 0:
                warnings.append(f"{ingredient}: hoeveelheid per hl is te klein; regel overgeslagen")
                continue
            category = _api_text(entry.get("grainCategory") or entry.get("type")) or default_category
            classification_category = " ".join(
                part
                for part in (
                    _api_text(entry.get("grainCategory")),
                    _api_text(entry.get("type")),
                )
                if part
            ) or category
            if collection == "fermentables":
                fermentable = not _api_boolean(entry.get("notFermentable"))
            elif collection == "miscs":
                fermentable = fermentable_for_category(classification_category, ingredient)
            else:
                fermentable = False
            use = (_api_text(entry.get("use")) or "").casefold()
            post_fermentation = use in {
                "secondary",
                "bottling",
                "package",
                "post fermentation",
                "dry hop",
                "dry-hopping",
            } or ("dry" in use and "hop" in use)
            items.append(
                {
                    "ingredient": ingredient,
                    "quantity_per_hl": quantity,
                    "unit": unit,
                    "post_fermentation": post_fermentation,
                    "category": category,
                    "fermentable": fermentable,
                }
            )
    if not items:
        raise BusinessRuleError(
            "EMPTY_BASISLIJST",
            "Het Brewfather-recept bevat geen importeerbare grondstoffen",
        )
    plato = None
    if raw_recipe.get("plato") is not None:
        plato = _positive_decimal(raw_recipe.get("plato"), "plato")
    elif raw_recipe.get("og") is not None:
        plato = _plato_from_gravity(_positive_decimal(raw_recipe.get("og"), "og"))
    brewing_yield = None
    if raw_recipe.get("efficiency") is not None:
        brewing_yield = _positive_decimal(raw_recipe.get("efficiency"), "efficiency")
    elif raw_recipe.get("mashEfficiency") is not None:
        brewing_yield = _positive_decimal(raw_recipe.get("mashEfficiency"), "mashEfficiency")
    source_version_id = _api_text(raw_recipe.get("_versionId"))
    source_version_number = _api_text(raw_recipe.get("_versionNumber"))
    source_revision = _api_text(raw_recipe.get("_rev"))
    version_number = source_version_number or source_version_id or source_revision or f"BF-{recipe_id}"
    try:
        return BrewfatherRecipe(
            beer_name=beer_name,
            plato=plato,
            brewing_yield=brewing_yield,
            source_volume_l=batch_size,
            version_number=version_number[:50],
            items=items,
            source_recipe_id=recipe_id,
            source_version_id=source_version_id,
            source_version_number=source_version_number,
            source_revision=source_revision,
            source_hash=brewfather_content_hash(raw_recipe),
            warnings=warnings,
        )
    except (ValueError, TypeError) as exc:
        raise BusinessRuleError(
            "BREWFATHER_RECIPE_INVALID",
            "Brewfather-recept bevat ongeldige gegevens",
        ) from exc


def create_tax_warehouse_with_customs_office(
    db: Session,
    warehouse_payload: TaxWarehouseCreate,
    office_payload: CustomsOfficeCreate | None = None,
) -> TaxWarehouse:
    if db.get(Brewery, warehouse_payload.brewery_id) is None:
        raise BusinessRuleError("BREWERY_NOT_FOUND", "Brouwerij bestaat niet")
    if db.query(TaxWarehouse).filter_by(permit_number=warehouse_payload.permit_number).first():
        raise BusinessRuleError("TAX_WAREHOUSE_EXISTS", "Entrepotnummer bestaat al")
    try:
        warehouse = TaxWarehouse(**warehouse_payload.model_dump())
        db.add(warehouse)
        db.flush()
        if office_payload is not None:
            office_data = office_payload.model_dump()
            office_data["tax_warehouse_id"] = warehouse.id
            db.add(CustomsOffice(**office_data))
        audit(db, "tax_warehouses", warehouse.id, "CREATE", new_values={"permit_number": warehouse.permit_number})
        db.commit()
    except BusinessRuleError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise BusinessRuleError("TAX_WAREHOUSE_SAVE_FAILED", "Belastingentrepot kon niet worden opgeslagen") from exc
    db.refresh(warehouse)
    return warehouse


def save_customs_office(db: Session, payload: CustomsOfficeCreate) -> CustomsOffice:
    warehouse = db.get(TaxWarehouse, payload.tax_warehouse_id)
    if warehouse is None:
        raise BusinessRuleError("TAX_WAREHOUSE_NOT_FOUND", "Belastingentrepot bestaat niet")
    office = db.query(CustomsOffice).filter_by(tax_warehouse_id=warehouse.id).first()
    try:
        if office is None:
            office = CustomsOffice(**payload.model_dump())
            db.add(office)
        else:
            for key, value in payload.model_dump(exclude={"tax_warehouse_id"}).items():
                setattr(office, key, value)
        db.commit()
    except Exception as exc:
        db.rollback()
        raise BusinessRuleError("CUSTOMS_OFFICE_SAVE_FAILED", "Douanekantoor kon niet worden opgeslagen") from exc
    db.refresh(office)
    return office


_BASISLIJST_STATUSES = {"DRAFT", "ACTIVE", "APPROVED", "INACTIVE"}
_ACTIVE_BASISLIJST_STATUSES = {"ACTIVE", "APPROVED"}


def _lock_basislijst_beer(db: Session, beer_id: int) -> None:
    db.query(Beer).filter(Beer.id == beer_id).with_for_update().first()


def _deactivate_previous_basislijst_versions(db: Session, version: BasislijstVersion) -> None:
    if version.status not in _ACTIVE_BASISLIJST_STATUSES:
        return
    db.query(BasislijstVersion).filter(
        BasislijstVersion.beer_id == version.beer_id,
        BasislijstVersion.id != version.id,
        BasislijstVersion.status.in_(_ACTIVE_BASISLIJST_STATUSES),
    ).update(
        {BasislijstVersion.status: "INACTIVE"},
        synchronize_session=False,
    )


def create_basislijst_version(db: Session, payload: BasislijstVersionCreate) -> BasislijstVersion:
    if db.get(Beer, payload.beer_id) is None:
        raise BusinessRuleError("BEER_NOT_FOUND", "Bier bestaat niet")
    _lock_basislijst_beer(db, payload.beer_id)
    version = BasislijstVersion(**payload.model_dump())
    try:
        db.add(version)
        db.flush()
        _deactivate_previous_basislijst_versions(db, version)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(version)
    return version


def update_basislijst_status(db: Session, version_id: int, status: str) -> BasislijstVersion:
    if status not in _BASISLIJST_STATUSES:
        raise BusinessRuleError("INVALID_BASISLIJST_STATUS", "Ongeldige basislijststatus")
    version = db.get(BasislijstVersion, version_id)
    if version is None:
        raise BusinessRuleError("BASISLIJST_NOT_FOUND", "Basislijstversie bestaat niet")
    _lock_basislijst_beer(db, version.beer_id)
    try:
        version.status = status
        db.flush()
        _deactivate_previous_basislijst_versions(db, version)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(version)
    return version


def active_basislijst_conflicts(db: Session) -> list[list[BasislijstVersion]]:
    versions = (
        db.query(BasislijstVersion)
        .filter(BasislijstVersion.status.in_(_ACTIVE_BASISLIJST_STATUSES))
        .order_by(BasislijstVersion.beer_id, BasislijstVersion.id)
        .all()
    )
    grouped: dict[int, list[BasislijstVersion]] = {}
    for version in versions:
        grouped.setdefault(version.beer_id, []).append(version)
    return [group for group in grouped.values() if len(group) > 1]


def resolve_basislijst_conflict(db: Session, beer_id: int, version_id: int) -> BasislijstVersion:
    version = db.get(BasislijstVersion, version_id)
    if version is None:
        raise BusinessRuleError("BASISLIJST_NOT_FOUND", "Basislijstversie bestaat niet")
    if version.beer_id != beer_id:
        raise BusinessRuleError(
            "BASISLIJST_MISMATCH",
            "De geselecteerde versie hoort bij een andere biernaam",
        )
    if version.status not in _ACTIVE_BASISLIJST_STATUSES:
        raise BusinessRuleError(
            "BASISLIJST_NOT_ACTIVE",
            "Kies een actieve of goedgekeurde basislijstversie",
        )
    return update_basislijst_status(db, version_id, version.status)


def basislijst_report_rows(db: Session) -> list[dict]:
    versions = (
        db.query(BasislijstVersion)
        .join(Beer, BasislijstVersion.beer_id == Beer.id)
        .order_by(Beer.name, BasislijstVersion.effective_from, BasislijstVersion.id)
        .all()
    )
    return [
        {
            "version": version,
            "beer": version.beer,
            "lines": [
                {"line": line, "ingredient": db.get(Ingredient, line.ingredient_id)}
                for line in version.lines
            ],
        }
        for version in versions
    ]


def create_basislijst_lines(db: Session, payloads: list[BasislijstLineCreate]) -> list[BasislijstLine]:
    if not payloads:
        raise BusinessRuleError("EMPTY_BASISLIJST", "Vul minstens één receptuurregel in")
    version_ids = {payload.basislijst_version_id for payload in payloads}
    if len(version_ids) != 1:
        raise BusinessRuleError("BASISLIJST_MISMATCH", "Alle regels moeten bij dezelfde basislijstversie horen")
    version_id = version_ids.pop()
    if db.get(BasislijstVersion, version_id) is None:
        raise BusinessRuleError("BASISLIJST_NOT_FOUND", "Basislijstversie bestaat niet")
    lines = []
    try:
        for payload in payloads:
            if dec(payload.quantity_per_hl) <= 0:
                raise BusinessRuleError("INVALID_QUANTITY", "Hoeveelheid per hl moet positief zijn")
            if db.get(Ingredient, payload.ingredient_id) is None:
                raise BusinessRuleError("INGREDIENT_NOT_FOUND", "Grondstof bestaat niet")
            line = BasislijstLine(**payload.model_dump())
            db.add(line)
            lines.append(line)
        db.commit()
    except BusinessRuleError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise BusinessRuleError("BASISLIJST_SAVE_FAILED", "Receptuurregels konden niet worden opgeslagen") from exc
    for line in lines:
        db.refresh(line)
    return lines


def _unique_basislijst_version_number(
    db: Session,
    beer_id: int,
    base_number: str,
    document_id: int,
) -> str:
    base_number = base_number[:50]
    candidate = base_number
    counter = 0
    while db.query(BasislijstVersion).filter_by(
        beer_id=beer_id, version_number=candidate
    ).first():
        counter += 1
        suffix = f"-{document_id}" + (f"-{counter}" if counter > 1 else "")
        candidate = f"{base_number[:50 - len(suffix)]}{suffix}"
    return candidate


def import_brewfather_recipe(
    db: Session,
    document: IncomingDocument,
    payload: BrewfatherRecipe,
    status: str = "DRAFT",
    commit: bool = True,
) -> BasislijstVersion:
    if status not in _BASISLIJST_STATUSES:
        raise BusinessRuleError("INVALID_BASISLIJST_STATUS", "Ongeldige basislijststatus")
    if not payload.items:
        raise BusinessRuleError("EMPTY_BASISLIJST", "Het geëxtraheerde recept bevat geen grondstoffen")
    try:
        beer = db.query(Beer).filter(Beer.name.ilike(payload.beer_name)).first()
        if beer is None:
            beer = Beer(
                name=payload.beer_name,
                description="Geïmporteerd uit Brewfather",
                plato=payload.plato,
                brewing_yield=payload.brewing_yield,
            )
            db.add(beer)
            db.flush()
        else:
            should_update_beer = status in {"ACTIVE", "APPROVED"}
            if should_update_beer and payload.plato is not None:
                beer.plato = payload.plato
            if should_update_beer and payload.brewing_yield is not None:
                beer.brewing_yield = payload.brewing_yield
        _lock_basislijst_beer(db, beer.id)
        version_number = _unique_basislijst_version_number(
            db,
            beer.id,
            payload.version_number or f"BREWFATHER-{document.id}",
            document.id,
        )
        source_prefix = "BREWFATHER_API" if document.document_type == "BREWFATHER_API" else "BREWFATHER"
        version = BasislijstVersion(
            beer_id=beer.id,
            version_number=version_number,
            status=status,
            effective_from=date.today(),
            document_reference=f"{source_prefix}:{document.id}",
            brewfather_recipe_id=payload.source_recipe_id,
            brewfather_version_id=payload.source_version_id,
            brewfather_version_number=payload.source_version_number,
            brewfather_revision=payload.source_revision,
            brewfather_content_hash=payload.source_hash,
            brewfather_checked_at=utc_now() if payload.source_recipe_id else None,
            brewfather_warning=[
                {"type": "IMPORT_WARNING", "message": message}
                for message in payload.warnings
            ] or None,
        )
        db.add(version)
        db.flush()
        _deactivate_previous_basislijst_versions(db, version)
        for item in payload.items:
            if dec(item.quantity_per_hl) <= 0:
                raise BusinessRuleError("INVALID_QUANTITY", "Hoeveelheid per hl moet positief zijn")
            candidates = canonical_ingredient_candidates(db, item.ingredient)
            if len(candidates) > 1:
                raise BusinessRuleError(
                    "AMBIGUOUS_INGREDIENT",
                    f"Meerdere canonieke grondstoffen passen op {item.ingredient}",
                )
            ingredient = candidates[0] if candidates else None
            if ingredient is None:
                ingredient = Ingredient(
                    name=item.ingredient,
                    category=item.category,
                    unit=item.unit,
                    min_stock=0,
                    fermentable=(
                        item.fermentable
                        if item.fermentable is not None
                        else fermentable_for_category(item.category, item.ingredient)
                    ),
                )
                db.add(ingredient)
                db.flush()
            elif ingredient.unit.lower() != item.unit.lower():
                raise BusinessRuleError(
                    "UNIT_MISMATCH",
                    f"Eenheid voor {ingredient.name} is {ingredient.unit}, niet {item.unit}",
                )
            if item.fermentable and not ingredient.fermentable:
                ingredient.fermentable = True
            db.add(
                BasislijstLine(
                    basislijst_version_id=version.id,
                    ingredient_id=ingredient.id,
                    quantity_per_hl=item.quantity_per_hl,
                    unit=item.unit,
                    post_fermentation=item.post_fermentation,
                )
            )
        document.status = "IMPORTED"
        document.error_message = None
        if commit:
            db.commit()
        else:
            db.flush()
    except BusinessRuleError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise BusinessRuleError("BREWFATHER_IMPORT_FAILED", "Het Brewfather-recept kon niet worden geïmporteerd") from exc
    if commit:
        db.refresh(version)
    return version


def _brewfather_version_identity(raw_recipe: dict) -> str | None:
    return (
        _api_text(raw_recipe.get("_versionNumber"))
        or _api_text(raw_recipe.get("_versionId"))
        or _api_text(raw_recipe.get("_rev"))
    )


def _brewfather_version_changed(version: BasislijstVersion, current: dict) -> bool:
    for attribute, key in (
        ("brewfather_version_number", "_versionNumber"),
        ("brewfather_version_id", "_versionId"),
    ):
        imported_value = getattr(version, attribute)
        current_value = _api_text(current.get(key))
        if imported_value and current_value and imported_value != current_value:
            return True
    current_has_version = any(
        _api_text(current.get(key)) for key in ("_versionNumber", "_versionId")
    )
    if not (version.brewfather_version_number or version.brewfather_version_id or current_has_version):
        imported_revision = version.brewfather_revision
        current_revision = _api_text(current.get("_rev"))
        return bool(imported_revision and current_revision and imported_revision != current_revision)
    return False


def _api_basislijst_items(db: Session, recipe: BrewfatherRecipe) -> list[tuple]:
    items = []
    for item in recipe.items:
        candidates = canonical_ingredient_candidates(db, item.ingredient)
        ingredient_key = (
            ("id", candidates[0].id)
            if len(candidates) == 1
            else ("name", normalize_alias(item.ingredient))
        )
        items.append(
            (
                ingredient_key,
                dec(item.quantity_per_hl).quantize(Decimal("0.000001")),
                item.unit.casefold(),
                item.post_fermentation,
            )
        )
    return sorted(items, key=repr)


def _local_basislijst_items(version: BasislijstVersion) -> list[tuple]:
    items = [
        (
            ("id", line.ingredient_id),
            dec(line.quantity_per_hl).quantize(Decimal("0.000001")),
            line.unit.casefold(),
            bool(line.post_fermentation),
        )
        for line in version.lines
    ]
    return sorted(items, key=repr)


def _basislijst_differs_from_api(db: Session, version: BasislijstVersion, current: dict) -> bool:
    try:
        api_recipe = brewfather_recipe_from_api(current)
    except BusinessRuleError:
        return True
    beer = db.get(Beer, version.beer_id)
    if beer is None:
        return True
    if normalize_alias(beer.name) != normalize_alias(api_recipe.beer_name):
        return True
    if api_recipe.plato is not None and dec(beer.plato) != dec(api_recipe.plato):
        return True
    if api_recipe.brewing_yield is not None and dec(beer.brewing_yield) != dec(api_recipe.brewing_yield):
        return True
    return _api_basislijst_items(db, api_recipe) != _local_basislijst_items(version)


def check_brewfather_recipes(
    db: Session,
    current_recipes: list[dict] | None = None,
    persist: bool = True,
) -> list[dict]:
    versions = db.query(BasislijstVersion).order_by(BasislijstVersion.id).all()
    if not versions:
        return []
    folder = brewfather_connection_info(db)["brewfather_folder"]
    if current_recipes is None:
        current_recipes = list_brewfather_recipes(db, folder=folder)
    else:
        current_recipes = [
            recipe
            for recipe in current_recipes
            if brewfather_recipe_matches_folder(recipe, folder)
        ]
    current_by_id = {
        _api_text(recipe.get("_id")): recipe
        for recipe in current_recipes
        if _api_text(recipe.get("_id"))
    }
    current_by_name: dict[str, list[dict]] = {}
    for recipe in current_recipes:
        name = normalize_alias(_api_text(recipe.get("name")) or "")
        if name:
            current_by_name.setdefault(name, []).append(recipe)
    checked_at = utc_now()
    warning_entries = []
    for version in versions:
        import_warnings = [
            warning
            for warning in (version.brewfather_warning or [])
            if warning.get("type") == "IMPORT_WARNING"
        ]
        beer = db.get(Beer, version.beer_id)
        beer_name = beer.name if beer else str(version.beer_id)
        current = None
        if version.brewfather_recipe_id:
            current = current_by_id.get(version.brewfather_recipe_id)
        elif beer:
            matches = current_by_name.get(normalize_alias(beer.name), [])
            if len(matches) == 1:
                current = matches[0]
            else:
                continue
        messages = []
        if current is None:
            messages.append(
                {
                    "type": "RECIPE_MISSING",
                    "message": f"Brewfather-recept {version.brewfather_recipe_id} is niet meer teruggevonden.",
                }
            )
        else:
            imported_identity = (
                version.brewfather_version_number
                or version.brewfather_version_id
                or version.brewfather_revision
            )
            current_identity = _brewfather_version_identity(current)
            if _brewfather_version_changed(version, current):
                messages.append(
                    {
                        "type": "NEW_VERSION",
                        "message": (
                            f"Nieuwe Brewfather-versie {current_identity} voor {beer_name}; "
                            f"geïmporteerd als {imported_identity}."
                        ),
                    }
                )
            current_hash = brewfather_content_hash(current)
            content_differs = bool(
                version.brewfather_content_hash
                and current_hash != version.brewfather_content_hash
            )
            if content_differs or _basislijst_differs_from_api(db, version, current):
                messages.append(
                    {
                        "type": "DIFFERS",
                        "message": (
                            f"Brewfather-recept {beer_name} wijkt af van basislijst "
                            f"{version.version_number}; controleer de receptgegevens."
                        ),
                    }
                )
        if persist:
            version.brewfather_warning = import_warnings + messages or None
            version.brewfather_checked_at = checked_at
        for message in messages:
            warning_entries.append(
                {
                    "version_id": version.id,
                    "beer_name": beer_name,
                    "basislijst_version": version.version_number,
                    **message,
                }
            )
    if persist:
        db.commit()
    return warning_entries


def _active_basislijst_for_beer(db: Session, beer_id: int) -> BasislijstVersion:
    versions = (
        db.query(BasislijstVersion)
        .filter(
            BasislijstVersion.beer_id == beer_id,
            BasislijstVersion.status.in_(_ACTIVE_BASISLIJST_STATUSES),
        )
        .order_by(BasislijstVersion.id)
        .all()
    )
    if not versions:
        raise BusinessRuleError(
            "BASISLIJST_NOT_ACTIVE",
            "Er is geen actieve of goedgekeurde basislijst voor dit bier. Activeer eerst één versie.",
        )
    if len(versions) > 1:
        raise BusinessRuleError(
            "BASISLIJST_MULTIPLE_ACTIVE",
            "Er zijn meerdere actieve of goedgekeurde basislijsten voor dit bier. Zorg dat er maar één actief is.",
        )
    return versions[0]


def _validate_batch(
    db: Session,
    payload: BatchCreate,
    check_number: bool = True,
    require_fermenter: bool = False,
):
    planned_hl = dec(payload.planned_volume_hl)
    if planned_hl <= 0:
        raise BusinessRuleError("INVALID_VOLUME", "Planned volume must be positive")
    fermenter = db.get(Fermenter, payload.fermenter_id) if payload.fermenter_id else None
    if require_fermenter and fermenter is None:
        raise BusinessRuleError("FERMENTER_NOT_FOUND", "Kies een gistvat voor de productie")
    if payload.fermenter_id and fermenter is None:
        raise BusinessRuleError("FERMENTER_NOT_FOUND", "Fermenter does not exist")
    if fermenter is not None:
        warehouse = db.get(TaxWarehouse, fermenter.tax_warehouse_id)
        if warehouse is None or warehouse.status != "ACTIVE":
            raise BusinessRuleError("TAX_WAREHOUSE_INACTIVE", "Commercial production requires an active tax warehouse")
    version = _active_basislijst_for_beer(db, payload.beer_id)
    if payload.basislijst_version_id is not None and payload.basislijst_version_id != version.id:
        raise BusinessRuleError(
            "BASISLIJST_MISMATCH",
            "Alleen de actieve basislijst van dit bier kan worden gebruikt",
        )
    payload.basislijst_version_id = version.id
    if check_number and db.query(Batch).filter_by(batch_number=payload.batch_number).first():
        raise BusinessRuleError("BATCH_NUMBER_EXISTS", "Batch number already exists")
    return fermenter, version


def _create_batch_record(db: Session, payload: BatchCreate, status: str) -> Batch:
    batch = Batch(
        batch_number=payload.batch_number,
        beer_id=payload.beer_id,
        basislijst_version_id=payload.basislijst_version_id,
        fermenter_id=payload.fermenter_id,
        planned_volume_hl=dec(payload.planned_volume_hl),
        actual_volume_l=dec(payload.actual_volume_l) if payload.actual_volume_l is not None else None,
        production_started_at=utc_now() if status == "IN_PRODUCTION" else None,
        production_date=payload.production_date,
        mash_start_at=payload.mash_start_at,
        wort_at=payload.wort_at,
        production_end_at=payload.production_end_at,
        remarks=payload.remarks,
        status=status,
    )
    db.add(batch)
    db.flush()
    db.add(
        BrewDeclaration(
            batch_id=batch.id,
            declaration_number=f"BD-{batch.batch_number}",
            status="PLANNED" if status == "PLANNED" else "READY",
        )
    )
    db.flush()
    return batch


def _convert_quantity(quantity: Decimal, source_unit: str, target_unit: str) -> Decimal:
    quantity = dec(quantity)
    source = (source_unit or "").strip().casefold()
    target = (target_unit or "").strip().casefold()
    if source == target:
        return quantity
    mass = {"mg": Decimal("0.001"), "g": Decimal("1"), "kg": Decimal("1000")}
    volume = {"ml": Decimal("0.001"), "l": Decimal("1"), "hl": Decimal("100")}
    pieces = {"pc", "pcs", "st", "stuk", "stuks", "unit", "units"}
    if source in mass and target in mass:
        return quantity * mass[source] / mass[target]
    if source in volume and target in volume:
        return quantity * volume[source] / volume[target]
    if source in pieces and target in pieces:
        return quantity
    raise BusinessRuleError(
        "UNIT_CONVERSION_UNSUPPORTED",
        f"Eenheid {source_unit} kan niet worden omgezet naar {target_unit}",
    )


def _lot_received_timestamp(db: Session, lot: IngredientLot) -> float:
    received = lot.received_at
    if received is None:
        receipt = (
            db.query(Receipt)
            .filter_by(ingredient_lot_id=lot.id)
            .order_by(Receipt.received_at, Receipt.id)
            .first()
        )
        received = receipt.received_at if receipt else None
    if received is None:
        return float("inf")
    if received.tzinfo is None:
        received = received.replace(tzinfo=timezone.utc)
    return received.timestamp()


def fifo_lots(db: Session, ingredient_id: int, lot_id: int | None = None) -> list[IngredientLot]:
    query = db.query(IngredientLot).filter_by(ingredient_id=ingredient_id, status="ACTIVE")
    if lot_id is not None:
        query = query.filter_by(id=lot_id)
    lots = query.all()
    return sorted(lots, key=lambda lot: (_lot_received_timestamp(db, lot), lot.id))


def _record_allocation(
    db: Session,
    batch: Batch,
    lot: IngredientLot,
    quantity: Decimal,
    unit: str,
    addition_type: str,
    reference: str,
) -> BatchIngredientAllocation:
    ingredient = db.get(Ingredient, lot.ingredient_id)
    if ingredient is None:
        raise BusinessRuleError("INGREDIENT_NOT_FOUND", "Grondstof voor dit lot bestaat niet")
    quantity = _convert_quantity(quantity, unit, ingredient.unit)
    if quantity <= 0:
        raise BusinessRuleError("INVALID_QUANTITY", "Toegewezen hoeveelheid moet positief zijn")
    available = lot_balance(db, lot.id)
    if quantity > available:
        raise BusinessRuleError(
            "INSUFFICIENT_INGREDIENT_STOCK",
            f"Onvoldoende voorraad voor lot {lot.lot_code}",
            {"ingredient_lot_id": lot.id, "requested": str(quantity), "available": str(available), "unit": ingredient.unit},
        )
    allocation = BatchIngredientAllocation(
        batch_id=batch.id,
        ingredient_lot_id=lot.id,
        quantity=quantity,
        unit=ingredient.unit,
        addition_type=addition_type,
    )
    db.add(allocation)
    db.add(
        StockMovement(
            type="CONSUMPTION",
            quantity=-quantity,
            unit=ingredient.unit,
            ingredient_lot_id=lot.id,
            batch_id=batch.id,
            reference=reference,
        )
    )
    return allocation


def preview_batch_production(
    db: Session,
    batch: Batch,
    actual_volume_l: Decimal | None = None,
) -> dict:
    version = db.get(BasislijstVersion, batch.basislijst_version_id)
    if version is None:
        raise BusinessRuleError("BASISLIJST_NOT_FOUND", "Basislijstversie bestaat niet")
    volume_l = dec(actual_volume_l) if actual_volume_l is not None else dec(batch.planned_volume_hl) * Decimal("100")
    if volume_l <= 0:
        raise BusinessRuleError("INVALID_VOLUME", "Werkelijk volume moet positief zijn")
    volume_hl = volume_l / Decimal("100")
    rows = []
    for line in version.lines:
        ingredient = db.get(Ingredient, line.ingredient_id)
        required = dec(line.quantity_per_hl) * volume_hl
        row = {
            "line": line,
            "ingredient": ingredient,
            "required": required,
            "unit": line.unit,
            "deferred": bool(line.post_fermentation),
            "allocations": [],
            "missing": Decimal("0"),
            "missing_stock": Decimal("0"),
        }
        if line.post_fermentation:
            rows.append(row)
            continue
        if ingredient is None:
            row["missing"] = required
            row["missing_stock"] = required
            rows.append(row)
            continue
        required_stock = _convert_quantity(required, line.unit, ingredient.unit)
        remaining = required_stock
        for lot in fifo_lots(db, ingredient.id):
            if remaining <= 0:
                break
            available = lot_balance(db, lot.id)
            if available <= 0:
                continue
            taken = min(available, remaining)
            row["allocations"].append(
                {"lot": lot, "ingredient": ingredient, "quantity": taken, "unit": ingredient.unit}
            )
            remaining -= taken
        row["missing_stock"] = remaining
        row["missing"] = _convert_quantity(remaining, ingredient.unit, line.unit)
        rows.append(row)
    return {"batch": batch, "volume_l": volume_l, "volume_hl": volume_hl, "rows": rows}


def _produce_batch(
    db: Session,
    batch: Batch,
    action: str,
    payload: BatchCreate | BatchStartCreate | None = None,
) -> tuple[Batch, list[dict]]:
    version = db.get(BasislijstVersion, batch.basislijst_version_id)
    if version is None:
        raise BusinessRuleError("BASISLIJST_NOT_FOUND", "Basislijstversie bestaat niet")
    recipe_ingredient_ids = {line.ingredient_id for line in version.lines}
    brew_ingredient_ids = {line.ingredient_id for line in version.lines if not line.post_fermentation}
    planned_hl = dec(batch.planned_volume_hl)
    actual_volume = None
    fermenter_id = batch.fermenter_id
    allocations = None
    if payload is not None:
        actual_volume = payload.actual_volume_l
        fermenter_id = payload.fermenter_id or fermenter_id
        allocations = payload.allocations
    volume_l = dec(actual_volume) if actual_volume is not None else (
        dec(batch.actual_volume_l) if batch.actual_volume_l is not None else planned_hl * Decimal("100")
    )
    if volume_l <= 0:
        raise BusinessRuleError("INVALID_VOLUME", "Werkelijk volume moet positief zijn")
    fermenter = db.get(Fermenter, fermenter_id) if fermenter_id else None
    if fermenter is None:
        raise BusinessRuleError("FERMENTER_NOT_FOUND", "Kies een gistvat voor de productie")
    warehouse = db.get(TaxWarehouse, fermenter.tax_warehouse_id)
    if warehouse is None or warehouse.status != "ACTIVE":
        raise BusinessRuleError("TAX_WAREHOUSE_INACTIVE", "Commercial production requires an active tax warehouse")
    try:
        warnings = []
        warning = capacity_warning(db, fermenter, volume_l)
        if warning:
            warnings.append(warning)
        conflict = fermenter_batch_conflict(db, fermenter.id, exclude_batch_id=batch.id)
        if conflict is not None:
            raise BusinessRuleError(
                "FERMENTER_OCCUPIED",
                f"Gistvat {fermenter.name} is al in gebruik voor batch {conflict.batch_number}",
            )
        reference = f"BATCH:{batch.batch_number}"
        if allocations is not None:
            if not allocations:
                raise BusinessRuleError("ALLOCATION_REQUIRED", "Controleer de grondstoftoewijzing")
            for item in allocations:
                if item.addition_type == "POST_FERMENTATION":
                    raise BusinessRuleError(
                        "POST_FERMENTATION_AT_BREWING",
                        "Post-fermentatie-ingrediënten worden bij het bottelen afgeschreven",
                    )
                lot = db.get(IngredientLot, item.ingredient_lot_id)
                if lot is None or lot.status != "ACTIVE":
                    raise BusinessRuleError("INGREDIENT_LOT_NOT_FOUND", "Selecteer een actief grondstofflot")
                ingredient = db.get(Ingredient, lot.ingredient_id)
                if ingredient is None:
                    raise BusinessRuleError("INGREDIENT_NOT_FOUND", "Grondstof voor dit lot bestaat niet")
                expected_ingredient_id = item.ingredient_id
                if item.basislijst_line_id is not None:
                    allocation_line = db.get(BasislijstLine, item.basislijst_line_id)
                    if allocation_line is None or allocation_line.basislijst_version_id != version.id:
                        raise BusinessRuleError("ALLOCATION_LINE_INVALID", "De receptuurregel is ongeldig")
                    if allocation_line.post_fermentation:
                        raise BusinessRuleError(
                            "POST_FERMENTATION_AT_BREWING",
                            "Post-fermentatie-ingrediënten worden bij het bottelen afgeschreven",
                        )
                    expected_ingredient_id = allocation_line.ingredient_id
                    if item.ingredient_id is not None and item.ingredient_id != expected_ingredient_id:
                        raise BusinessRuleError("ALLOCATION_LINE_INVALID", "Grondstof en receptuurregel komen niet overeen")
                elif expected_ingredient_id is None and len(version.lines) == 1:
                    expected_ingredient_id = version.lines[0].ingredient_id
                if expected_ingredient_id is None:
                    raise BusinessRuleError(
                        "INGREDIENT_REQUIRED",
                        "Geef bij een aangepaste toewijzing het grondstofitem of de receptuurregel op",
                    )
                if expected_ingredient_id not in recipe_ingredient_ids:
                    raise BusinessRuleError(
                        "INGREDIENT_NOT_IN_RECIPES",
                        "Het grondstofitem behoort niet tot deze basislijst",
                    )
                if expected_ingredient_id not in brew_ingredient_ids:
                    raise BusinessRuleError(
                        "POST_FERMENTATION_AT_BREWING",
                        "Post-fermentatie-ingrediënten worden bij het bottelen afgeschreven",
                    )
                if lot.ingredient_id != expected_ingredient_id:
                    raise BusinessRuleError(
                        "INGREDIENT_LOT_MISMATCH",
                        "Het geselecteerde lot behoort niet tot het grondstofitem van deze receptuurregel",
                        {
                            "ingredient_id": expected_ingredient_id,
                            "ingredient_lot_id": lot.id,
                            "lot_ingredient_id": lot.ingredient_id,
                        },
                    )
                _record_allocation(
                    db,
                    batch,
                    lot,
                    dec(item.quantity),
                    item.unit or ingredient.unit,
                    item.addition_type or "MASH",
                    reference,
                )
        else:
            preview = preview_batch_production(db, batch, volume_l)
            for row in preview["rows"]:
                if row["deferred"]:
                    continue
                if row["missing_stock"] > 0:
                    raise BusinessRuleError(
                        "INSUFFICIENT_INGREDIENT_STOCK",
                        f"Onvoldoende stock voor {row['ingredient'].name if row['ingredient'] else row['line'].ingredient_id}",
                        {
                            "ingredient_id": row["line"].ingredient_id,
                            "missing": str(row["missing"]),
                            "unit": row["unit"],
                        },
                    )
                for entry in row["allocations"]:
                    _record_allocation(
                        db,
                        batch,
                        entry["lot"],
                        entry["quantity"],
                        entry["unit"],
                        "MASH",
                        reference,
                    )
        db.add(
            FermenterTransfer(
                batch_id=batch.id,
                to_fermenter_id=fermenter.id,
                type="fill",
                volume_l=volume_l,
                occurred_at=utc_now(),
                tank_outcome="REMAIN",
                reference=reference,
            )
        )
        batch.fermenter_id = fermenter.id
        batch.actual_volume_l = volume_l
        batch.production_started_at = utc_now()
        batch.status = "IN_PRODUCTION"
        declaration = db.query(BrewDeclaration).filter_by(batch_id=batch.id).first()
        if declaration:
            declaration.status = "READY"
        audit(
            db,
            "batches",
            batch.id,
            action,
            new_values={
                "batch_number": batch.batch_number,
                "actual_volume_l": str(volume_l),
                "fermenter_id": fermenter.id,
            },
        )
        db.commit()
        return batch, warnings
    except Exception:
        db.rollback()
        raise


def create_batch(db: Session, payload: BatchCreate) -> tuple[Batch, list[dict]]:
    _validate_batch(db, payload, require_fermenter=True)
    try:
        batch = _create_batch_record(db, payload, "IN_PRODUCTION")
    except Exception:
        db.rollback()
        raise
    return _produce_batch(db, batch, "CREATE", payload)


def plan_batch(db: Session, payload: BatchCreate) -> tuple[Batch, list[dict]]:
    fermenter, _ = _validate_batch(db, payload)
    try:
        batch = _create_batch_record(db, payload, "PLANNED")
        warnings = []
        if fermenter is not None:
            planned_l = dec(payload.planned_volume_hl) * Decimal("100")
            other_planned = (
                db.query(Batch)
                .filter(
                    Batch.fermenter_id == batch.fermenter_id,
                    Batch.status == "PLANNED",
                    Batch.id != batch.id,
                )
                .all()
            )
            reserved_l = sum((dec(item.planned_volume_hl) * Decimal("100") for item in other_planned), Decimal("0"))
            warning = capacity_warning(db, fermenter, planned_l + reserved_l)
            warnings = [warning] if warning else []
        audit(db, "batches", batch.id, "PLAN", new_values={"batch_number": batch.batch_number})
        db.commit()
        return batch, warnings
    except Exception:
        db.rollback()
        raise


def start_batch(
    db: Session,
    batch_id: int,
    payload: BatchStartCreate | None = None,
) -> tuple[Batch, list[dict]]:
    batch = db.get(Batch, batch_id)
    if batch is None:
        raise BusinessRuleError("BATCH_NOT_FOUND", "Batch does not exist")
    if batch.status != "PLANNED":
        raise BusinessRuleError("BATCH_NOT_PLANNED", "Only a planned batch can be started")
    start = payload or BatchStartCreate()
    validation_payload = BatchCreate(
        batch_number=batch.batch_number,
        beer_id=batch.beer_id,
        basislijst_version_id=batch.basislijst_version_id,
        fermenter_id=start.fermenter_id or batch.fermenter_id,
        planned_volume_hl=batch.planned_volume_hl,
        actual_volume_l=start.actual_volume_l,
        production_date=batch.production_date,
        mash_start_at=batch.mash_start_at,
        wort_at=batch.wort_at,
        production_end_at=batch.production_end_at,
        remarks=batch.remarks,
    )
    _validate_batch(db, validation_payload, check_number=False, require_fermenter=True)
    return _produce_batch(db, batch, "START", start)


def _mark_fermenter_emptied(db: Session, fermenter: Fermenter, occurred_at: datetime) -> None:
    fermenter.last_emptied_at = occurred_at
    fermenter.cip_required = True
    fermenter.cip_completed_at = None
    fermenter.disinfected_at = None
    audit(db, "fermenters", fermenter.id, "EMPTIED", new_values={"cip_required": True})


def update_fermenter_maintenance(
    db: Session,
    fermenter_id: int,
    cip_status: str = "NO_CHANGE",
    disinfection_status: str = "NO_CHANGE",
) -> Fermenter:
    fermenter = db.get(Fermenter, fermenter_id)
    if fermenter is None:
        raise BusinessRuleError("FERMENTER_NOT_FOUND", "Gistvat bestaat niet")
    if cip_status not in {"NO_CHANGE", "REQUIRED", "DONE", "NOT_REQUIRED"}:
        raise BusinessRuleError("INVALID_CIP_STATUS", "Ongeldige CIP-status")
    if disinfection_status not in {"NO_CHANGE", "DISINFECTED", "NOT_DISINFECTED"}:
        raise BusinessRuleError("INVALID_DISINFECTION_STATUS", "Ongeldige desinfectiestatus")
    if cip_status == "REQUIRED":
        fermenter.cip_required = True
        fermenter.cip_completed_at = None
    elif cip_status == "DONE":
        fermenter.cip_required = False
        fermenter.cip_completed_at = utc_now()
    elif cip_status == "NOT_REQUIRED":
        fermenter.cip_required = False
        fermenter.cip_completed_at = None
    if disinfection_status == "DISINFECTED":
        fermenter.disinfected_at = utc_now()
    elif disinfection_status == "NOT_DISINFECTED":
        fermenter.disinfected_at = None
    db.commit()
    return fermenter


def fermenter_loss_statistics(db: Session, fermenter_id: int) -> dict:
    losses = db.query(LossEvent).filter_by(fermenter_id=fermenter_id).all()
    total = sum((dec(loss.quantity) for loss in losses), Decimal("0"))
    batch_ids = {loss.batch_id for loss in losses if loss.batch_id is not None}
    return {
        "total_l": total,
        "events": len(losses),
        "batches": len(batch_ids),
        "average_per_event_l": total / len(losses) if losses else Decimal("0"),
        "average_per_batch_l": total / len(batch_ids) if batch_ids else Decimal("0"),
    }


def _require_current_batch_fermenter(db: Session, batch: Batch, fermenter: Fermenter) -> None:
    if batch.status != "IN_PRODUCTION":
        raise BusinessRuleError("BATCH_NOT_IN_PRODUCTION", "Alleen een actieve productiebatch kan worden gebruikt")
    if batch_tank_volume(db, batch.id, fermenter.id) <= 0:
        raise BusinessRuleError(
            "BATCH_FERMENTER_MISMATCH",
            "Het geselecteerde gistvat bevat geen bier van deze batch",
        )
    conflict = fermenter_batch_conflict(db, fermenter.id, exclude_batch_id=batch.id)
    if conflict is not None:
        raise BusinessRuleError(
            "FERMENTER_OCCUPIED",
            f"Gistvat {fermenter.name} is al in gebruik voor batch {conflict.batch_number}",
        )


def create_transfer(db: Session, payload: FermenterTransferCreate) -> tuple[FermenterTransfer, dict | None]:
    batch = db.get(Batch, payload.batch_id)
    if batch is None:
        raise BusinessRuleError("BATCH_NOT_FOUND", "Batch does not exist")
    if batch.status != "IN_PRODUCTION":
        raise BusinessRuleError("BATCH_NOT_IN_PRODUCTION", "Alleen een actieve productiebatch kan worden gebruikt")
    volume = dec(payload.volume_l)
    if volume <= 0:
        raise BusinessRuleError("INVALID_VOLUME", "Transfer volume must be positive")
    if payload.type not in {"fill", "transfer", "drain"}:
        raise BusinessRuleError("INVALID_TRANSFER_TYPE", "Transfer type must be fill, transfer or drain")
    outcome = payload.tank_outcome.upper()
    if outcome not in {"REMAIN", "EMPTY"}:
        raise BusinessRuleError("INVALID_TANK_OUTCOME", "Kies of er bier achterblijft of de tank leeg wordt")
    source = db.get(Fermenter, payload.from_fermenter_id) if payload.from_fermenter_id else None
    destination = db.get(Fermenter, payload.to_fermenter_id) if payload.to_fermenter_id else None
    if payload.type == "fill" and (source is not None or destination is None):
        raise BusinessRuleError("INVALID_FILL", "Fill requires only a destination fermenter")
    if payload.type == "drain" and (destination is not None or source is None):
        raise BusinessRuleError("INVALID_DRAIN", "Drain requires only a source fermenter")
    if payload.type == "transfer" and (source is None or destination is None or source.id == destination.id):
        raise BusinessRuleError("INVALID_TRANSFER", "Transfer requires two different fermenters")
    if source:
        _require_current_batch_fermenter(db, batch, source)
    if destination:
        warehouse = db.get(TaxWarehouse, destination.tax_warehouse_id)
        if warehouse is None or warehouse.status != "ACTIVE":
            raise BusinessRuleError("TAX_WAREHOUSE_INACTIVE", "Het doelgistvat behoort niet tot een actief entrepot")
        conflict = fermenter_batch_conflict(db, destination.id, exclude_batch_id=batch.id)
        destination_batch_volume = batch_tank_volume(db, batch.id, destination.id)
        if payload.type == "transfer":
            if conflict is not None or (
                fermenter_volume(db, destination.id) > 0 and destination_batch_volume <= 0
            ):
                raise BusinessRuleError(
                    "FERMENTER_NOT_EMPTY",
                    "Het doelgistvat mag geen bier van een andere batch bevatten",
                )
        elif payload.type == "fill":
            if conflict is not None or (
                fermenter_volume(db, destination.id) > 0 and destination_batch_volume <= 0
            ):
                raise BusinessRuleError("FERMENTER_NOT_EMPTY", "Het doelgistvat bevat bier van een andere batch")
        if source and source.tax_warehouse_id != destination.tax_warehouse_id:
            raise BusinessRuleError(
                "FERMENTER_WAREHOUSE_MISMATCH",
                "Transfers mogen alleen tussen gistvaten van hetzelfde belastingentrepot",
            )
    if payload.finished_good_lot_id is not None:
        finished_lot = db.get(FinishedGoodLot, payload.finished_good_lot_id)
        if finished_lot is None or finished_lot.batch_id != batch.id:
            raise BusinessRuleError("FINISHED_LOT_MISMATCH", "Het eindproductlot hoort niet bij deze batch")
    source_volume = batch_tank_volume(db, batch.id, source.id) if source else Decimal("0")
    if source and source_volume < volume:
        raise BusinessRuleError("INSUFFICIENT_WIP", "Source fermenter has insufficient volume")
    if source:
        if outcome == "EMPTY" and volume != source_volume:
            raise BusinessRuleError(
                "TRANSFER_VOLUME_MISMATCH",
                "Bij een lege tank moet het transfervolume gelijk zijn aan de resterende inhoud",
                {"remaining_l": str(source_volume)},
            )
        if outcome == "REMAIN" and volume >= source_volume:
            raise BusinessRuleError(
                "TRANSFER_REMAINDER_REQUIRED",
                "Bij bier dat achterblijft moet het transfervolume kleiner zijn dan de tankinhoud",
            )
    warning = capacity_warning(db, destination, volume) if destination else None
    occurred_at = payload.occurred_at or utc_now()
    try:
        transfer = FermenterTransfer(
            batch_id=batch.id,
            from_fermenter_id=source.id if source else None,
            to_fermenter_id=destination.id if destination else None,
            type=payload.type,
            volume_l=volume,
            occurred_at=occurred_at,
            finished_good_lot_id=payload.finished_good_lot_id,
            tank_outcome=outcome if source else "REMAIN",
            reference=payload.reference,
        )
        db.add(transfer)
        db.flush()
        if source and outcome == "EMPTY" and fermenter_volume(db, source.id) <= 0:
            _mark_fermenter_emptied(db, source, occurred_at)
        audit(db, "fermenter_transfers", transfer.id, "CREATE")
        db.commit()
        return transfer, warning
    except Exception:
        db.rollback()
        raise


def current_batch_fermenter(db: Session, batch: Batch) -> Fermenter | None:
    if batch.status != "IN_PRODUCTION":
        return None
    volumes = batch_tank_volumes(db, batch)
    if not volumes:
        return None
    transfers = (
        db.query(FermenterTransfer)
        .filter_by(batch_id=batch.id)
        .order_by(FermenterTransfer.occurred_at, FermenterTransfer.id)
        .all()
    )
    preferred_ids = []
    for transfer in reversed(transfers):
        preferred_ids.extend([transfer.to_fermenter_id, transfer.from_fermenter_id])
    preferred_ids.append(batch.fermenter_id)
    for fermenter_id in preferred_ids:
        if fermenter_id in volumes:
            return db.get(Fermenter, fermenter_id)
    return db.get(Fermenter, next(iter(volumes)))


def current_batch_for_fermenter(db: Session, fermenter_id: int) -> Batch | None:
    batches = (
        db.query(Batch)
        .filter_by(status="IN_PRODUCTION")
        .order_by(Batch.id.desc())
        .all()
    )
    for batch in batches:
        if batch_tank_volume(db, batch.id, fermenter_id) > 0:
            return batch
    return None


def fermenter_batch_conflict(db: Session, fermenter_id: int, exclude_batch_id: int | None = None) -> Batch | None:
    batches = db.query(Batch).filter_by(status="IN_PRODUCTION").order_by(Batch.id.desc()).all()
    for batch in batches:
        if batch.id == exclude_batch_id:
            continue
        if batch_tank_volume(db, batch.id, fermenter_id) > 0:
            return batch
    return None


def operational_batches(db: Session) -> list[dict]:
    result = []
    batches = (
        db.query(Batch)
        .filter_by(status="IN_PRODUCTION")
        .order_by(Batch.batch_number, Batch.id)
        .all()
    )
    for batch in batches:
        for fermenter_id, volume in batch_tank_volumes(db, batch).items():
            fermenter = db.get(Fermenter, fermenter_id)
            if fermenter is not None:
                result.append({"batch": batch, "fermenter": fermenter, "volume": volume})
    return sorted(result, key=lambda item: (item["batch"].batch_number, item["fermenter"].name, item["fermenter"].id))


BOTTLING_PACKAGING_OPTIONS = (
    {
        "code": "FLES_33CL",
        "name": "Fles 33cl",
        "unit_volume_l": Decimal("0.33"),
        "individual_packaging": True,
    },
    {
        "code": "FLES_75CL",
        "name": "Fles 75cl",
        "unit_volume_l": Decimal("0.75"),
        "individual_packaging": True,
    },
    {
        "code": "VAT_20L",
        "name": "Vat 20l",
        "unit_volume_l": Decimal("20"),
        "individual_packaging": False,
    },
    {
        "code": "VAT_30L",
        "name": "Vat 30l",
        "unit_volume_l": Decimal("30"),
        "individual_packaging": False,
    },
)

_BOTTLING_INGREDIENT_WORDS = {
    "bottle": ("fles", "bottle"),
    "cap": ("kroonkurk", "kurk", "cap", "crown cap"),
    "sugar": ("suiker", "sugar"),
    "yeast": ("bottelgist", "bottling yeast", "bottle yeast"),
    "aroma": ("aroma", "aromas", "aroma's"),
}


def _bottling_ingredient_matches(ingredient: Ingredient, component: str) -> bool:
    text = normalize_alias(f"{ingredient.name} {ingredient.category}")
    return any(normalize_alias(word) in text for word in _BOTTLING_INGREDIENT_WORDS[component])


def bottling_lot_options(db: Session, component: str) -> list[dict]:
    options = []
    for lot in db.query(IngredientLot).filter_by(status="ACTIVE").order_by(IngredientLot.id).all():
        ingredient = db.get(Ingredient, lot.ingredient_id)
        balance = lot_balance(db, lot.id)
        if ingredient is not None and balance > 0 and _bottling_ingredient_matches(ingredient, component):
            options.append({"lot": lot, "ingredient": ingredient, "balance": balance})
    return options


def bottling_defaults(volume_l: Decimal) -> dict:
    volume_l = dec(volume_l)
    return {
        "sugar_g": volume_l * Decimal("8"),
        "yeast_g": volume_l * Decimal("25") / Decimal("500"),
    }


def bottling_packaging_options(db: Session) -> list[dict]:
    options = []
    for option in BOTTLING_PACKAGING_OPTIONS:
        packaging = db.query(PackagingType).filter_by(name=option["name"]).first()
        options.append({**option, "id": packaging.id if packaging else None})
    return options


def _resolve_bottling_packaging(db: Session, payload: FinishedGoodLotCreate) -> tuple[PackagingType, dict | None]:
    if payload.packaging_code:
        option = next((item for item in BOTTLING_PACKAGING_OPTIONS if item["code"] == payload.packaging_code), None)
        if option is None:
            raise BusinessRuleError("INVALID_PACKAGING", "Ongeldige bottelverpakking")
        packaging = db.query(PackagingType).filter_by(name=option["name"]).first()
        if packaging is None:
            packaging = PackagingType(
                name=option["name"],
                unit_volume_l=option["unit_volume_l"],
                individual_packaging=option["individual_packaging"],
                reusable=False,
            )
            db.add(packaging)
            db.flush()
        return packaging, option
    if payload.bulk:
        packaging = db.query(PackagingType).filter_by(name="Bulk").first()
        if packaging is None:
            packaging = PackagingType(
                name="Bulk",
                unit_volume_l=Decimal("1"),
                individual_packaging=False,
                reusable=False,
            )
            db.add(packaging)
            db.flush()
        return packaging, None
    packaging = db.get(PackagingType, payload.packaging_type_id) if payload.packaging_type_id else None
    if packaging is None:
        raise BusinessRuleError("INVALID_FINISHED_GOODS", "Batch or packaging type does not exist")
    return packaging, None


def _default_storage_location(
    db: Session,
    batch: Batch,
    payload: FinishedGoodLotCreate,
    fermenter: Fermenter | None = None,
) -> StorageLocation | None:
    if fermenter is None:
        fermenter = current_batch_fermenter(db, batch)
    warehouse = db.get(TaxWarehouse, fermenter.tax_warehouse_id) if fermenter else None
    if payload.storage_location_id:
        location = db.get(StorageLocation, payload.storage_location_id)
        if location is None:
            raise BusinessRuleError("STORAGE_LOCATION_NOT_FOUND", "Opslaglocatie bestaat niet")
        if warehouse is not None and location.tax_warehouse_id != warehouse.id:
            raise BusinessRuleError(
                "STORAGE_LOCATION_MISMATCH",
                "De opslaglocatie hoort bij een ander belastingentrepot",
            )
        return location
    if warehouse is None:
        return None
    location = (
        db.query(StorageLocation)
        .filter_by(tax_warehouse_id=warehouse.id, name="Entrepot", type="ENTREPOT")
        .first()
    )
    if location is None:
        location = StorageLocation(tax_warehouse_id=warehouse.id, name="Entrepot", type="ENTREPOT")
        db.add(location)
        db.flush()
    return location


def _find_bottling_ingredient(db: Session, component: str) -> Ingredient:
    matches = []
    for ingredient in db.query(Ingredient).order_by(Ingredient.id).all():
        if _bottling_ingredient_matches(ingredient, component):
            matches.append(ingredient)
    if not matches:
        raise BusinessRuleError(
            "BOTTLING_STOCK_MISSING",
            f"Geen grondstoffiche gevonden voor {component}; maak de fiche aan of selecteer een lot",
        )
    if len(matches) > 1:
        raise BusinessRuleError(
            "BOTTLING_INGREDIENT_AMBIGUOUS",
            f"Meerdere fiches passen op {component}; selecteer zelf een lot",
        )
    return matches[0]


def _consume_bottling_component(
    db: Session,
    batch: Batch,
    component: str,
    quantity: Decimal,
    unit: str,
    lot_id: int | None,
    addition_type: str,
    reference: str,
) -> None:
    quantity = dec(quantity)
    if quantity < 0:
        raise BusinessRuleError("INVALID_QUANTITY", "Hoeveelheid kan niet negatief zijn")
    if quantity == 0:
        return
    if lot_id:
        lot = db.get(IngredientLot, lot_id)
        if lot is None or lot.status != "ACTIVE":
            raise BusinessRuleError("INGREDIENT_LOT_NOT_FOUND", "Selecteer een actief bottellot")
        ingredient = db.get(Ingredient, lot.ingredient_id)
        if ingredient is None:
            raise BusinessRuleError("INGREDIENT_NOT_FOUND", "Grondstof voor dit lot bestaat niet")
        if not _bottling_ingredient_matches(ingredient, component):
            raise BusinessRuleError(
                "BOTTLING_LOT_MISMATCH",
                f"Het geselecteerde lot behoort niet tot {component}",
                {"ingredient_lot_id": lot.id, "component": component},
            )
        _record_allocation(db, batch, lot, quantity, unit, addition_type, reference)
        return
    ingredient = _find_bottling_ingredient(db, component)
    required = _convert_quantity(quantity, unit, ingredient.unit)
    remaining = required
    for lot in fifo_lots(db, ingredient.id):
        if remaining <= 0:
            break
        available = lot_balance(db, lot.id)
        if available <= 0:
            continue
        taken = min(available, remaining)
        _record_allocation(db, batch, lot, taken, ingredient.unit, addition_type, reference)
        remaining -= taken
    if remaining > 0:
        raise BusinessRuleError(
            "INSUFFICIENT_INGREDIENT_STOCK",
            f"Onvoldoende stock voor {ingredient.name}",
            {"ingredient_id": ingredient.id, "missing": str(remaining), "unit": ingredient.unit},
        )


def create_finished_good_lot(db: Session, payload: FinishedGoodLotCreate) -> FinishedGoodLot:
    batch = db.get(Batch, payload.batch_id)
    if batch is None:
        raise BusinessRuleError("INVALID_FINISHED_GOODS", "Batch does not exist")
    try:
        packaging, packaging_option = _resolve_bottling_packaging(db, payload)
        outcome = payload.tank_outcome.upper()
        if outcome not in {"REMAIN", "EMPTY"}:
            raise BusinessRuleError("INVALID_TANK_OUTCOME", "Kies of er bier achterblijft of de tank leeg wordt")
        if batch.status != "IN_PRODUCTION":
            raise BusinessRuleError("NO_ACTIVE_FERMENTER", "Batch has no active fermenter")
        if payload.fermenter_id is not None:
            fermenter = db.get(Fermenter, payload.fermenter_id)
            if fermenter is None or batch_tank_volume(db, batch.id, fermenter.id) <= 0:
                raise BusinessRuleError(
                    "BATCH_FERMENTER_MISMATCH",
                    "Het geselecteerde gistvat bevat geen bier van deze batch",
                )
        else:
            if len(batch_tank_volumes(db, batch)) > 1:
                raise BusinessRuleError(
                    "FERMENTER_REQUIRED",
                    "Kies het gistvat omdat deze batch in meerdere tanks staat",
                )
            fermenter = current_batch_fermenter(db, batch)
            if fermenter is None:
                raise BusinessRuleError("NO_ACTIVE_FERMENTER", "Batch has no active fermenter")
        storage_location = _default_storage_location(db, batch, payload, fermenter)
        current_volume = batch_tank_volume(db, batch.id, fermenter.id)
        if payload.bulk:
            if payload.volume_l is None or dec(payload.volume_l) <= 0:
                raise BusinessRuleError("INVALID_VOLUME", "Bulkvolume moet positief zijn")
            quantity = 1
            unit_volume_l = dec(payload.volume_l)
            drain_volume = unit_volume_l
            if current_volume < drain_volume:
                raise BusinessRuleError("INSUFFICIENT_WIP", "Insufficient WIP for bulk drain")
            if outcome == "EMPTY" and drain_volume != current_volume:
                raise BusinessRuleError(
                    "BOTTLING_TANK_NOT_EMPTY",
                    "Bij een lege tank moet het bulkvolume gelijk zijn aan de tankinhoud",
                    {"remaining_l": str(current_volume)},
                )
            if outcome == "REMAIN" and drain_volume >= current_volume:
                raise BusinessRuleError(
                    "BOTTLING_REMAINDER_REQUIRED",
                    "Bij bier dat achterblijft moet er na de bulkuitslag nog bier in de tank overblijven",
                )
        else:
            if payload.quantity is None:
                if payload.volume_l is None:
                    raise BusinessRuleError("INVALID_QUANTITY", "Aantal of volume is verplicht")
                quantity = int((dec(payload.volume_l) / dec(packaging.unit_volume_l)).to_integral_value(rounding=ROUND_FLOOR))
            else:
                quantity = payload.quantity
            if quantity <= 0:
                raise BusinessRuleError("INVALID_QUANTITY", "Finished goods quantity must be positive")
            drain_volume = dec(quantity) * dec(packaging.unit_volume_l)
            if payload.volume_l is not None and dec(payload.volume_l) != drain_volume:
                raise BusinessRuleError(
                    "BOTTLING_VOLUME_MISMATCH",
                    "Het volume komt niet overeen met het aantal verpakkingen",
                )
            if current_volume < drain_volume:
                raise BusinessRuleError("INSUFFICIENT_WIP", "Insufficient WIP for finished goods drain")
            if outcome == "EMPTY" and drain_volume != current_volume:
                raise BusinessRuleError(
                    "BOTTLING_TANK_NOT_EMPTY",
                    "Bij een lege tank moet het gebottelde volume gelijk zijn aan de tankinhoud",
                    {"remaining_l": str(current_volume)},
                )
            if outcome == "REMAIN" and drain_volume >= current_volume:
                raise BusinessRuleError(
                    "BOTTLING_REMAINDER_REQUIRED",
                    "Bij bier dat achterblijft moet er na het bottelen nog bier in de tank overblijven",
                )
        unit_volume_l = dec(payload.volume_l) if payload.bulk else dec(packaging.unit_volume_l)
        lot_code = payload.lot_code or f"FG-{batch.batch_number}-{uuid4().hex[:8]}"
        lot = FinishedGoodLot(
            batch_id=batch.id,
            packaging_type_id=packaging.id,
            storage_location_id=storage_location.id if storage_location else None,
            lot_code=lot_code,
            quantity=quantity,
            unit_volume_l=unit_volume_l,
            recognition_reference=payload.recognition_reference,
            status="AVAILABLE",
            tank_outcome=outcome,
            hergisting=payload.hergisting,
            bulk=payload.bulk,
        )
        db.add(lot)
        db.flush()
        reference = f"FINISHED:{lot.lot_code}"
        db.add(
            FermenterTransfer(
                batch_id=batch.id,
                from_fermenter_id=fermenter.id,
                type="drain",
                volume_l=drain_volume,
                occurred_at=utc_now(),
                finished_good_lot_id=lot.id,
                tank_outcome=outcome,
                reference=reference,
            )
        )
        db.add(
            StockMovement(
                type="PRODUCTION",
                quantity=drain_volume,
                unit="l",
                finished_good_lot_id=lot.id,
                batch_id=batch.id,
                reference=reference,
            )
        )
        manage_stock = payload.manage_stock or payload.packaging_code is not None or payload.hergisting
        if manage_stock and not payload.bulk:
            if packaging_option and packaging_option["individual_packaging"]:
                _consume_bottling_component(
                    db, batch, "bottle", dec(quantity), "pcs", payload.bottle_lot_id, "PACKAGING", reference
                )
                _consume_bottling_component(
                    db, batch, "cap", dec(quantity), "pcs", payload.cap_lot_id, "PACKAGING", reference
                )
            elif payload.packaging_code is None and packaging.individual_packaging:
                _consume_bottling_component(
                    db, batch, "bottle", dec(quantity), "pcs", payload.bottle_lot_id, "PACKAGING", reference
                )
                _consume_bottling_component(
                    db, batch, "cap", dec(quantity), "pcs", payload.cap_lot_id, "PACKAGING", reference
                )
            if payload.hergisting:
                defaults = bottling_defaults(drain_volume)
                _consume_bottling_component(
                    db,
                    batch,
                    "sugar",
                    dec(payload.sugar_quantity_g) if payload.sugar_quantity_g is not None else defaults["sugar_g"],
                    "g",
                    payload.sugar_lot_id,
                    "POST_FERMENTATION",
                    reference,
                )
                _consume_bottling_component(
                    db,
                    batch,
                    "yeast",
                    dec(payload.yeast_quantity_g) if payload.yeast_quantity_g is not None else defaults["yeast_g"],
                    "g",
                    payload.yeast_lot_id,
                    "POST_FERMENTATION",
                    reference,
                )
            for aroma in payload.aromas:
                _consume_bottling_component(
                    db,
                    batch,
                    "aroma",
                    dec(aroma.quantity_g),
                    "g",
                    aroma.ingredient_lot_id,
                    "AROMA",
                    reference,
                )
        if outcome == "EMPTY" and fermenter_volume(db, fermenter.id) <= 0:
            _mark_fermenter_emptied(db, fermenter, utc_now())
        audit(db, "finished_good_lots", lot.id, "CREATE", new_values={"lot_code": lot.lot_code})
        db.commit()
        return lot
    except Exception:
        db.rollback()
        raise


def payment_due_date(release_date: date) -> date:
    next_monday = release_date + timedelta(days=7 - release_date.weekday())
    return next_monday + timedelta(days=3)


def brewery_for_batch(db: Session, batch: Batch):
    fermenter = db.get(Fermenter, batch.fermenter_id) if batch and batch.fermenter_id else None
    warehouse = db.get(TaxWarehouse, fermenter.tax_warehouse_id) if fermenter else None
    return db.get(Brewery, warehouse.brewery_id) if warehouse else None


def planned_batches_for_beer(db: Session, beer_id: int, on_date: date | None = None) -> list[Batch]:
    reference_date = on_date or date.today()
    return (
        db.query(Batch)
        .filter(
            Batch.beer_id == beer_id,
            Batch.status == "PLANNED",
            Batch.production_date >= reference_date,
        )
        .order_by(Batch.production_date, Batch.id)
        .all()
    )


def _declaration_basislijst(db: Session, beer_id: int, batch: Batch | None):
    if batch is not None:
        return db.get(BasislijstVersion, batch.basislijst_version_id)
    versions = (
        db.query(BasislijstVersion)
        .filter(
            BasislijstVersion.beer_id == beer_id,
            BasislijstVersion.status.in_(_ACTIVE_BASISLIJST_STATUSES),
        )
        .order_by(BasislijstVersion.effective_from.desc(), BasislijstVersion.id.desc())
        .all()
    )
    today = date.today()
    for version in versions:
        if version.effective_from <= today and (version.effective_to is None or version.effective_to >= today):
            return version
    return versions[0] if versions else None


def brew_declaration_data(db: Session, beer_id: int, batch_id: int | None = None) -> dict:
    beer = db.get(Beer, beer_id)
    if beer is None:
        raise BusinessRuleError("BEER_NOT_FOUND", "Bier bestaat niet")
    selected_batch = db.get(Batch, batch_id) if batch_id is not None else None
    if batch_id is not None and selected_batch is None:
        raise BusinessRuleError("BATCH_NOT_FOUND", "Batch bestaat niet")
    if selected_batch is not None and selected_batch.beer_id != beer.id:
        raise BusinessRuleError("BATCH_BEER_MISMATCH", "Batch hoort bij een andere biernaam")
    batches = planned_batches_for_beer(db, beer.id)
    if selected_batch is not None and all(batch.id != selected_batch.id for batch in batches):
        batches.insert(0, selected_batch)
    version = _declaration_basislijst(db, beer.id, selected_batch)
    if version is None:
        raise BusinessRuleError("BASISLIJST_MISSING", "Er is geen basislijst voor deze biernaam")
    plato = beer.plato
    plato_source = "BEER"
    if selected_batch is not None and selected_batch.final_plato is not None:
        plato = selected_batch.final_plato
        plato_source = "BATCH"
    warehouse_batch = selected_batch or (batches[0] if batches else None)
    fermenter = db.get(Fermenter, warehouse_batch.fermenter_id) if warehouse_batch and warehouse_batch.fermenter_id else None
    warehouse = db.get(TaxWarehouse, fermenter.tax_warehouse_id) if fermenter else None
    if warehouse is None:
        warehouse = db.query(TaxWarehouse).order_by(TaxWarehouse.id).first()
    brewery = db.get(Brewery, warehouse.brewery_id) if warehouse else None
    declaration = (
        db.query(BrewDeclaration).filter_by(batch_id=selected_batch.id).first()
        if selected_batch is not None
        else None
    )
    fermenter_names = {}
    for batch in batches:
        batch_fermenter = db.get(Fermenter, batch.fermenter_id) if batch.fermenter_id else None
        fermenter_names[batch.id] = batch_fermenter.name if batch_fermenter else (str(batch.fermenter_id) if batch.fermenter_id else "Nog te kiezen")
    configuration_complete = bool(
        brewery
        and brewery.name
        and brewery.enterprise_number
        and brewery.address
        and warehouse
        and warehouse.permit_number
        and warehouse.customs_office
        and warehouse.customs_office.name
        and warehouse.customs_office.address
    )
    return {
        "beer": beer,
        "version": version,
        "plato": plato,
        "plato_source": plato_source,
        "plato_missing": plato is None,
        "batches": batches,
        "selected_batch": selected_batch,
        "brewery": brewery,
        "warehouse": warehouse,
        "customs_office": warehouse.customs_office if warehouse else None,
        "declaration_number": declaration.declaration_number if declaration else f"BD-{beer.id}-{date.today():%Y%m%d}",
        "lines": [
            {"line": line, "ingredient": db.get(Ingredient, line.ingredient_id)}
            for line in version.lines
        ],
        "fermenter_names": fermenter_names,
        "configuration_complete": configuration_complete,
    }


def rate_for_release(db: Session, release: ReleaseForConsumption, brewery) -> ExciseRateVersion:
    rate_type = "STANDARD"
    if brewery and brewery.independent_small_brewery:
        rate_type = "SMALL_BREWERY"
    candidates = (
        db.query(ExciseRateVersion)
        .filter(
            ExciseRateVersion.rate_type == rate_type,
            ExciseRateVersion.effective_from <= release.release_date,
            or_(ExciseRateVersion.effective_to.is_(None), ExciseRateVersion.effective_to >= release.release_date),
        )
        .all()
    )
    if rate_type == "SMALL_BREWERY":
        annual = dec(brewery.annual_production_hl)
        candidates = [rate for rate in candidates if rate.production_max_hl is not None and annual <= dec(rate.production_max_hl)]
        candidates.sort(key=lambda rate: dec(rate.production_max_hl))
    if not candidates:
        raise BusinessRuleError("EXCISE_RATE_MISSING", "No applicable excise rate version")
    return candidates[0]


def plato_category_for_release(db: Session, release: ReleaseForConsumption) -> PlatoCategory:
    category = (
        db.query(PlatoCategory)
        .filter(
            PlatoCategory.effective_from <= release.release_date,
            or_(PlatoCategory.effective_to.is_(None), PlatoCategory.effective_to >= release.release_date),
            PlatoCategory.min_plato <= release.plato_measured,
            PlatoCategory.max_plato >= release.plato_measured,
        )
        .order_by(PlatoCategory.min_plato)
        .first()
    )
    if category is None:
        raise BusinessRuleError("PLATO_CATEGORY_MISSING", "No applicable Plato category")
    return category


def packaging_rate_for_release(db: Session, release: ReleaseForConsumption, lot: FinishedGoodLot) -> Decimal:
    packaging = db.get(PackagingType, lot.packaging_type_id)
    if not packaging.individual_packaging:
        return Decimal("0")
    rule_type = "STANDARD"
    if packaging.reusable and lot.recognition_reference:
        rule_type = "REUSABLE_RECOGNIZED"
    rule = (
        db.query(PackagingRule)
        .filter(
            PackagingRule.packaging_type_id == packaging.id,
            PackagingRule.rule_type == rule_type,
            PackagingRule.effective_from <= release.release_date,
            or_(PackagingRule.effective_to.is_(None), PackagingRule.effective_to >= release.release_date),
        )
        .first()
    )
    if rule is None and rule_type != "STANDARD":
        rule = (
            db.query(PackagingRule)
            .filter(
                PackagingRule.packaging_type_id == packaging.id,
                PackagingRule.rule_type == "STANDARD",
                PackagingRule.effective_from <= release.release_date,
                or_(PackagingRule.effective_to.is_(None), PackagingRule.effective_to >= release.release_date),
            )
            .first()
        )
    if rule is None:
        return Decimal("0")
    return dec(rule.rate_eur_per_hl)


def create_excise_declaration(db: Session, release: ReleaseForConsumption) -> ExciseDeclaration:
    existing = db.query(ExciseDeclaration).filter_by(release_for_consumption_id=release.id).first()
    if existing:
        return existing
    lot = db.get(FinishedGoodLot, release.finished_good_lot_id)
    batch = db.get(Batch, lot.batch_id)
    brewery = brewery_for_batch(db, batch)
    rate = rate_for_release(db, release, brewery)
    category = plato_category_for_release(db, release)
    release_liters = (
        dec(release.quantity_l)
        if release.quantity_l is not None
        else dec(release.quantity) * dec(lot.unit_volume_l)
    )
    taxable_liters = floor_int(release_liters)
    taxable_hl = Decimal(taxable_liters) / Decimal("100")
    hl_plato = floor_int(taxable_hl * dec(category.category_plato))
    ordinary_amount = None
    special_amount = None
    warning_code = None
    if rate.ordinary_rate is not None and rate.special_rate is not None:
        ordinary_amount = money(dec(rate.ordinary_rate) * hl_plato)
        special_amount = money(dec(rate.special_rate) * hl_plato)
        excise_total = ordinary_amount + special_amount
    elif rate.total_rate is not None:
        excise_total = money(dec(rate.total_rate) * hl_plato)
        warning_code = "RATE_COMPONENT_SPLIT_UNCONFIGURED"
    else:
        raise BusinessRuleError("EXCISE_RATE_INCOMPLETE", "Excise rate must contain components or a total rate")
    packaging = db.get(PackagingType, lot.packaging_type_id)
    packaging_rate = packaging_rate_for_release(db, release, lot)
    packaging_amount = money(taxable_hl * packaging_rate)
    if warning_code is None and packaging and packaging.individual_packaging and not release.bulk and not lot.bulk and packaging_rate == 0:
        warning_code = "PACKAGING_RULE_MISSING"
    total_amount = money(excise_total + packaging_amount)
    declaration = ExciseDeclaration(
        release_for_consumption_id=release.id,
        status="DRAFT",
        payment_due_date=payment_due_date(release.release_date),
        total_amount=total_amount,
    )
    db.add(declaration)
    db.flush()
    db.add(
        ExciseDeclarationLine(
            excise_declaration_id=declaration.id,
            taxable_liters=taxable_liters,
            taxable_hl=taxable_hl,
            plato_category=dec(category.category_plato),
            hl_plato=hl_plato,
            rate_version_id=rate.id,
            ordinary_rate=dec(rate.ordinary_rate) if rate.ordinary_rate is not None else None,
            special_rate=dec(rate.special_rate) if rate.special_rate is not None else None,
            total_rate=dec(rate.total_rate) if rate.total_rate is not None else None,
            ordinary_amount=ordinary_amount,
            special_amount=special_amount,
            packaging_amount=packaging_amount,
            total_amount=total_amount,
            warning_code=warning_code,
        )
    )
    return declaration


def _release_storage_location(db: Session, lot: FinishedGoodLot) -> StorageLocation:
    location = db.get(StorageLocation, lot.storage_location_id) if lot.storage_location_id else None
    if location is not None:
        if location.type != "ENTREPOT":
            raise BusinessRuleError(
                "ENTREPOT_LOCATION_REQUIRED",
                "Uitslag is alleen mogelijk vanuit een entrepotlocatie",
            )
        return location
    batch = db.get(Batch, lot.batch_id)
    fermenter = db.get(Fermenter, batch.fermenter_id) if batch and batch.fermenter_id else None
    warehouse = db.get(TaxWarehouse, fermenter.tax_warehouse_id) if fermenter else None
    if warehouse is None:
        raise BusinessRuleError(
            "ENTREPOT_LOCATION_REQUIRED",
            "Er kan geen entrepotlocatie voor dit historische lot worden bepaald",
        )
    location = (
        db.query(StorageLocation)
        .filter_by(tax_warehouse_id=warehouse.id, name="Entrepot", type="ENTREPOT")
        .first()
    )
    if location is None:
        location = StorageLocation(tax_warehouse_id=warehouse.id, name="Entrepot", type="ENTREPOT")
        db.add(location)
        db.flush()
    lot.storage_location_id = location.id
    db.flush()
    return location


def create_release(db: Session, payload: ReleaseCreate) -> tuple[ReleaseForConsumption, ExciseDeclaration]:
    lot = db.get(FinishedGoodLot, payload.finished_good_lot_id)
    if lot is None:
        raise BusinessRuleError("FINISHED_LOT_NOT_FOUND", "Finished good lot does not exist")
    if dec(lot.unit_volume_l) <= 0:
        raise BusinessRuleError("INVALID_FINISHED_LOT", "Het eindproductlot heeft geen geldig verpakkingsvolume")
    is_bulk = payload.bulk or lot.bulk
    if payload.bulk and not lot.bulk:
        raise BusinessRuleError("BULK_LOT_REQUIRED", "Bulkuitslag vereist een bulk-eindproductlot")
    if not payload.bulk and lot.bulk and "bulk" in payload.model_fields_set:
        raise BusinessRuleError("BULK_LOT_REQUIRED", "Voor een bulklot moet bulkuitslag worden gekozen")
    if is_bulk:
        if payload.quantity is not None:
            raise BusinessRuleError("INVALID_QUANTITY_TYPE", "Bulkuitslag gebruikt liters, geen stuks")
        if payload.quantity_l is None or dec(payload.quantity_l) <= 0:
            raise BusinessRuleError("INVALID_QUANTITY", "Bulkuitslag vereist een positief volume in liters")
        release_liters = dec(payload.quantity_l)
        release_quantity = 1
    else:
        if payload.quantity_l is not None:
            raise BusinessRuleError("INVALID_QUANTITY_TYPE", "Verpakte uitslag gebruikt stuks, geen liters")
        if payload.quantity is None or payload.quantity <= 0:
            raise BusinessRuleError("INVALID_QUANTITY", "Release quantity must be positive")
        release_liters = dec(payload.quantity) * dec(lot.unit_volume_l)
        release_quantity = payload.quantity
    if release_liters <= 0:
        raise BusinessRuleError("INVALID_QUANTITY", "Release quantity must be positive")
    if finished_lot_balance(db, lot.id) < release_liters:
        raise BusinessRuleError("INSUFFICIENT_FINISHED_STOCK", "Insufficient finished goods stock")
    if payload.destination_country != "BE":
        raise BusinessRuleError("DESTINATION_COUNTRY_UNSUPPORTED", "This excise calculation is only for release in Belgium")
    batch = db.get(Batch, lot.batch_id)
    plato = payload.plato if payload.plato is not None else (batch.final_plato if batch else None)
    if plato is None:
        raise BusinessRuleError("PLATO_MISSING", "Final Plato measurement is required")
    try:
        location = _release_storage_location(db, lot)
        release = ReleaseForConsumption(
            finished_good_lot_id=lot.id,
            storage_location_id=location.id,
            release_date=payload.release_date,
            quantity=release_quantity,
            quantity_l=release_liters if is_bulk else None,
            bulk=is_bulk,
            destination_country=payload.destination_country,
            plato_measured=dec(plato),
            status="READY",
        )
        db.add(release)
        db.flush()
        db.add(
            StockMovement(
                type="RELEASE",
                occurred_at=utc_now(),
                quantity=-release_liters,
                unit="l",
                finished_good_lot_id=lot.id,
                batch_id=lot.batch_id,
                reference=f"RELEASE:{release.id}",
            )
        )
        db.flush()
        if finished_lot_balance(db, lot.id) <= 0:
            lot.status = "RELEASED"
        declaration = create_excise_declaration(db, release)
        audit(db, "release_for_consumptions", release.id, "CREATE")
        db.commit()
        return release, declaration
    except Exception:
        db.rollback()
        raise


def calculate_wip_loss(
    db: Session,
    fermenter_id: int,
    measured_volume_l: Decimal,
    batch_id: int | None = None,
) -> Decimal:
    transfer_query = db.query(FermenterTransfer).filter(
        or_(
            FermenterTransfer.from_fermenter_id == fermenter_id,
            FermenterTransfer.to_fermenter_id == fermenter_id,
        )
    )
    loss_query = db.query(LossEvent).filter_by(fermenter_id=fermenter_id)
    if batch_id is not None:
        transfer_query = transfer_query.filter(FermenterTransfer.batch_id == batch_id)
        loss_query = loss_query.filter(LossEvent.batch_id == batch_id)
    transfers = transfer_query.all()
    input_l = sum((dec(item.volume_l) for item in transfers if item.to_fermenter_id == fermenter_id), Decimal("0"))
    output_l = sum(
        (
            dec(item.volume_l)
            for item in transfers
            if item.from_fermenter_id == fermenter_id and item.reference != "WIP_LOSS"
        ),
        Decimal("0"),
    )
    recorded_loss_l = sum((dec(loss.quantity) for loss in loss_query.all()), Decimal("0"))
    calculated = input_l - output_l - dec(measured_volume_l) - recorded_loss_l
    return max(calculated, Decimal("0"))


def create_wip_loss(db: Session, payload: WipLossCreate) -> LossEvent:
    fermenter = db.get(Fermenter, payload.fermenter_id)
    if fermenter is None:
        raise BusinessRuleError("INVALID_WIP_LOSS", "Batch or fermenter does not exist")
    if payload.batch_id:
        batch = db.get(Batch, payload.batch_id)
        if batch is None:
            raise BusinessRuleError("INVALID_WIP_LOSS", "Batch or fermenter does not exist")
        _require_current_batch_fermenter(db, batch, fermenter)
    else:
        batch = current_batch_for_fermenter(db, fermenter.id)
        if batch is None:
            raise BusinessRuleError("INVALID_WIP_LOSS", "Batch or fermenter does not exist")
    if payload.quantity_l is not None and payload.measured_volume_l is not None:
        raise BusinessRuleError(
            "LOSS_QUANTITY_CONFLICT",
            "Geef óf een verlies óf een gemeten restvolume op, niet beide",
        )
    current_volume = batch_tank_volume(db, batch.id, fermenter.id)
    if payload.quantity_l is None:
        if payload.measured_volume_l is None:
            raise BusinessRuleError("LOSS_QUANTITY_REQUIRED", "Geef een verlies of een gemeten restvolume op")
        quantity = calculate_wip_loss(db, fermenter.id, payload.measured_volume_l, batch.id)
    else:
        quantity = dec(payload.quantity_l)
    if quantity <= 0:
        raise BusinessRuleError("INVALID_QUANTITY", "Loss quantity must be positive")
    if current_volume < quantity:
        raise BusinessRuleError("INSUFFICIENT_WIP", "Insufficient WIP for loss")
    occurred_at = payload.occurred_at or utc_now()
    try:
        outcome = "EMPTY" if quantity == current_volume else "REMAIN"
        transfer = FermenterTransfer(
            batch_id=batch.id,
            from_fermenter_id=fermenter.id,
            type="drain",
            volume_l=quantity,
            occurred_at=occurred_at,
            tank_outcome=outcome,
            reference="WIP_LOSS",
        )
        db.add(transfer)
        db.flush()
        movement = StockMovement(
            type="WIP_LOSS",
            occurred_at=occurred_at,
            quantity=-quantity,
            unit="l",
            batch_id=batch.id,
            reference="WIP_LOSS",
        )
        db.add(movement)
        db.flush()
        loss = LossEvent(
            stock_movement_id=movement.id,
            batch_id=batch.id,
            fermenter_id=fermenter.id,
            quantity=quantity,
            unit="l",
            reason=payload.reason,
            reported_by=payload.reported_by,
            reported_at=occurred_at,
            authority_notified_at=payload.authority_notified_at,
            authority_reference=payload.authority_reference,
        )
        db.add(loss)
        db.flush()
        if outcome == "EMPTY" and fermenter_volume(db, fermenter.id) <= 0:
            _mark_fermenter_emptied(db, fermenter, occurred_at)
        audit(db, "loss_events", loss.id, "CREATE")
        db.commit()
        return loss
    except Exception:
        db.rollback()
        raise


def create_shipment(db: Session, payload: ShipmentCreate) -> Shipment:
    if not payload.lines:
        raise BusinessRuleError("SHIPMENT_LINES_REQUIRED", "Shipment requires at least one line")
    if db.get(Customer, payload.customer_id) is None:
        raise BusinessRuleError("CUSTOMER_NOT_FOUND", "Customer does not exist")
    requested_liters: dict[int, Decimal] = {}
    try:
        shipment = Shipment(
            customer_id=payload.customer_id,
            shipment_date=payload.shipment_date,
            reference=payload.reference,
        )
        db.add(shipment)
        db.flush()
        for line in payload.lines:
            if line.quantity <= 0:
                raise BusinessRuleError("INVALID_QUANTITY", "Shipment line quantity must be positive")
            lot = db.get(FinishedGoodLot, line.finished_good_lot_id)
            if lot is None:
                raise BusinessRuleError("FINISHED_LOT_NOT_FOUND", "Finished good lot does not exist")
            unit = line.unit.strip().casefold()
            if lot.bulk:
                if unit not in {"l", "liter", "liters"}:
                    raise BusinessRuleError("INVALID_SHIPMENT_UNIT", "Bulklevering wordt in liters geregistreerd")
                required_liters = dec(line.quantity)
            else:
                if unit not in {"pc", "pcs", "st", "stuk", "stuks", "unit", "units"}:
                    raise BusinessRuleError("INVALID_SHIPMENT_UNIT", "Verpakte levering wordt in stuks geregistreerd")
                if dec(lot.unit_volume_l) <= 0:
                    raise BusinessRuleError("INVALID_FINISHED_LOT", "Het eindproductlot heeft geen geldig verpakkingsvolume")
                required_liters = dec(line.quantity) * dec(lot.unit_volume_l)
            requested_liters[lot.id] = requested_liters.get(lot.id, Decimal("0")) + required_liters
            if finished_lot_balance(db, lot.id) < requested_liters[lot.id]:
                raise BusinessRuleError("INSUFFICIENT_FINISHED_STOCK", "Insufficient finished goods stock for shipment")
            db.add(
                ShipmentLine(
                    shipment_id=shipment.id,
                    finished_good_lot_id=line.finished_good_lot_id,
                    quantity=line.quantity,
                    unit=line.unit,
                )
            )
        audit(db, "shipments", shipment.id, "CREATE")
        db.commit()
        return shipment
    except Exception:
        db.rollback()
        raise


def trace_ingredient_lot(db: Session, lot_id: int) -> dict:
    lot = db.get(IngredientLot, lot_id)
    if lot is None:
        raise BusinessRuleError("INGREDIENT_LOT_NOT_FOUND", "Ingredient lot does not exist")
    allocations = db.query(BatchIngredientAllocation).filter_by(ingredient_lot_id=lot_id).all()
    batch_ids = {allocation.batch_id for allocation in allocations}
    finished_lots = db.query(FinishedGoodLot).filter(FinishedGoodLot.batch_id.in_(batch_ids)).all() if batch_ids else []
    finished_ids = {lot.id for lot in finished_lots}
    shipment_lines = db.query(ShipmentLine).filter(ShipmentLine.finished_good_lot_id.in_(finished_ids)).all() if finished_ids else []
    return {
        "ingredient_lot_id": lot.id,
        "lot_code": lot.lot_code,
        "batches": [db.get(Batch, batch_id).batch_number for batch_id in batch_ids],
        "finished_good_lots": [lot.lot_code for lot in finished_lots],
        "shipment_lines": [line.id for line in shipment_lines],
    }


def trace_finished_good_lot(db: Session, lot_id: int) -> dict:
    lot = db.get(FinishedGoodLot, lot_id)
    if lot is None:
        raise BusinessRuleError("FINISHED_LOT_NOT_FOUND", "Finished good lot does not exist")
    allocations = db.query(BatchIngredientAllocation).filter_by(batch_id=lot.batch_id).all()
    return {
        "finished_good_lot_id": lot.id,
        "lot_code": lot.lot_code,
        "batch_id": lot.batch_id,
        "ingredient_lots": [
            {
                "ingredient_lot_id": allocation.ingredient_lot_id,
                "quantity": str(allocation.quantity),
                "unit": allocation.unit,
            }
            for allocation in allocations
        ],
    }
