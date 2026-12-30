import io
import json
from datetime import date
from decimal import Decimal

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import services
from app.errors import BusinessRuleError
from app.main import app
from app.schemas import BrewfatherRecipe, IncomingReviewRow
from app.models import (
    BasislijstLine,
    BasislijstVersion,
    Beer,
    IncomingDocument,
    Invoice,
    InvoiceLine,
    Ingredient,
    IngredientAlias,
    IngredientLot,
    Receipt,
    StockMovement,
    Supplier,
)


CSV_CONTENT = (
    "ingredient,category,unit,lot_code,quantity,expiry_date,supplier,delivery_note\n"
    "Mout,mout,kg,LOT-001,25,2027-01-01,Leverd,DL-001\n"
)


def test_csv_import_creates_and_supplements_traceable_lots(db, client):
    response = client.post(
        "/ui/incoming/import-file",
        files={"file": ("delivery.csv", CSV_CONTENT, "text/csv")},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    document = db.query(IncomingDocument).one()
    ingredient = db.query(Ingredient).filter_by(name="Mout").one()
    lot = db.query(IngredientLot).filter_by(lot_code="LOT-001").one()
    assert lot.ingredient_id == ingredient.id
    assert lot.incoming_document_id == document.id
    receipt = db.query(Receipt).one()
    assert receipt.incoming_document_id == document.id
    assert db.query(StockMovement).count() == 1
    assert client.get(f"/incoming/{document.id}").status_code == 200
    assert client.get("/reports/all").status_code == 200

    response = client.post(
        "/ui/incoming/import-file",
        files={"file": ("delivery.csv", CSV_CONTENT, "text/csv")},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert db.query(IngredientLot).count() == 1
    assert db.query(Receipt).count() == 2
    assert db.query(StockMovement).count() == 2


def test_stock_fiche_shows_balance_source_numbers_and_pdf(db, client):
    supplier = Supplier(name="Rapport Leverancier")
    ingredient = Ingredient(
        name="Rapport Mout",
        category="mout",
        unit="kg",
        fermentable=True,
    )
    db.add_all([supplier, ingredient])
    db.flush()
    document = IncomingDocument(
        document_type="DELIVERY_NOTE",
        supplier_id=supplier.id,
        delivery_note_number="DL-RAPPORT-42",
        file_name="delivery.pdf",
        content_type="application/pdf",
        file_data=b"%PDF-1.4 test",
        status="IMPORTED",
    )
    invoice = Invoice(
        supplier_id=supplier.id,
        invoice_number="FA-RAPPORT-7",
        invoice_date=date(2026, 1, 1),
    )
    db.add_all([document, invoice])
    db.flush()
    invoice_line = InvoiceLine(
        invoice_id=invoice.id,
        ingredient_id=ingredient.id,
        description="Rapport Mout",
        quantity=Decimal("10"),
    )
    db.add(invoice_line)
    db.flush()
    lot = IngredientLot(
        ingredient_id=ingredient.id,
        supplier_id=supplier.id,
        incoming_document_id=document.id,
        lot_code="RAPPORT-LOT-1",
    )
    db.add(lot)
    db.flush()
    db.add_all(
        [
            Receipt(
                ingredient_lot_id=lot.id,
                incoming_document_id=document.id,
                invoice_line_id=invoice_line.id,
                quantity=Decimal("10"),
                unit="kg",
            ),
            StockMovement(
                type="RECEIPT",
                ingredient_lot_id=lot.id,
                quantity=Decimal("10"),
                unit="kg",
                reference="DL-RAPPORT-42",
            ),
            StockMovement(
                type="CONSUMPTION",
                ingredient_lot_id=lot.id,
                quantity=Decimal("-2.5"),
                unit="kg",
                reference="PRODUCTION",
            ),
        ]
    )
    db.commit()

    page = client.get("/reports/all")
    assert page.status_code == 200
    raw_materials = page.text.split("4. Voorraadfiche grondstoffen", 1)[1].split(
        "5. Werkregister", 1
    )[0]
    assert "Rapport Mout" in raw_materials
    assert "7.5" in raw_materials
    assert "kg" in raw_materials
    assert "DL-RAPPORT-42" in raw_materials
    assert "FA-RAPPORT-7" in raw_materials
    assert f"/incoming/{document.id}/pdf" in raw_materials

    pdf = client.get(f"/incoming/{document.id}/pdf")
    assert pdf.status_code == 200
    assert pdf.content == b"%PDF-1.4 test"
    assert pdf.headers["content-type"].startswith("application/pdf")


def test_semicolon_csv_import_parser():
    rows = services.parse_incoming_file(
        "delivery.csv",
        "ingredient;unit;lot_code;quantity\nMout;kg;LOT-2;10\n".encode(),
    )
    assert rows[0].lot_code == "LOT-2"
    assert rows[0].quantity == Decimal("10")


def test_excel_import_parser(db):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["ingredient", "unit", "lot_code", "quantity", "expiry_date"])
    sheet.append(["Hop", "kg", "HOP-1", "12,5", "2027-02-01"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    rows = services.parse_incoming_file("incoming.xlsx", buffer.getvalue())
    assert len(rows) == 1
    assert rows[0].ingredient == "Hop"
    assert rows[0].quantity == Decimal("12.5")
    assert str(rows[0].expiry_date) == "2027-02-01"


def test_basislijst_forms_and_report_pages(db, client):
    response = client.post(
        "/ui/beers",
        data={"name": "Testbier", "plato": "12.5", "brewing_yield": "85"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    beer = db.query(Beer).filter_by(name="Testbier").one()
    response = client.post(
        "/ui/basislijst-versions",
        data={
            "beer_id": str(beer.id),
            "version_number": "V1",
            "status": "ACTIVE",
            "effective_from": "2026-01-01",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    version = db.query(BasislijstVersion).filter_by(version_number="V1").one()
    ingredient = Ingredient(name="Testmout", category="mout", unit="kg", min_stock=0, fermentable=True)
    db.add(ingredient)
    db.commit()
    response = client.post(
        "/ui/basislijst-lines",
        data={
            "basislijst_version_id": str(version.id),
            "ingredient_id": str(ingredient.id),
            "quantity_per_hl": "250",
            "unit": "kg",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert db.query(BasislijstLine).count() == 1
    manage_page = client.get("/basislijsten")
    assert manage_page.status_code == 200
    assert "Naam bier" in manage_page.text
    assert "Biertype" not in manage_page.text
    assert "data-add-row" in manage_page.text
    assert "data-ingredient-combobox" in manage_page.text
    assert "data-drop-zone" in manage_page.text
    assert "Brewfather" in manage_page.text
    menu = client.get("/")
    assert menu.status_code == 200
    assert "menu-group-title" in menu.text
    assert "Voorraad" in menu.text
    assert "Productie" in menu.text
    report = client.get(f"/reports/basislijst?version_id={version.id}")
    assert report.status_code == 200
    assert "Testbier" in report.text
    assert "Testmout" in report.text
    assert "12.5" in report.text
    assert "Naam bier" in report.text
    assert "Biertype" not in report.text


def test_ai_upload_without_api_key_is_reviewable_error(db, client, monkeypatch):
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    response = client.post(
        "/ui/incoming/upload",
        data={"use_ai": "true", "document_type": "DELIVERY_NOTE", "supplier_id": ""},
        files={"file": ("delivery.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    document = db.query(IncomingDocument).one()
    assert document.supplier_id is None
    assert document.status == "ERROR"
    assert "AI_NOT_CONFIGURED" in document.error_message
    assert client.get(f"/incoming/{document.id}").status_code == 200


def test_incoming_upload_rejects_invalid_supplier(db, client):
    response = client.post(
        "/ui/incoming/upload",
        data={"supplier_id": "not-an-integer"},
        files={"file": ("delivery.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )
    assert response.status_code == 422
    assert db.query(IncomingDocument).count() == 0


def test_mistral_extraction_uses_ocr_and_validates_items(db, monkeypatch):
    monkeypatch.setenv("APP_SECRET_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    services.save_mistral_api_key(db, "test-only")
    requests = []

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def post(self, url, **kwargs):
            requests.append((url, kwargs))
            if url.endswith("/ocr"):
                return FakeResponse({"pages": [{"markdown": "Mout 25 kg lot LOT-1"}]})
            return FakeResponse(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "items": [
                                            {
                                                "ingredient": "Mout",
                                                "category": "mout",
                                                "unit": "kg",
                                                "lot_code": "LOT-1",
                                                "quantity": 25,
                                                "expiry_date": None,
                                                "supplier": "Leverd",
                                                "delivery_note": "DL-1",
                                                "received_at": None,
                                            }
                                        ]
                                    }
                                )
                            }
                        }
                    ]
                }
            )

    monkeypatch.setattr(httpx, "Client", FakeClient)
    document = IncomingDocument(
        file_name="delivery.pdf",
        content_type="application/pdf",
        file_data=b"%PDF-1.4 test",
    )
    rows = services.extract_incoming_document(document, db=db)
    assert len(rows) == 1
    assert rows[0].lot_code == "LOT-1"
    assert rows[0].quantity == Decimal("25")
    assert requests[0][0].endswith("/ocr")
    assert requests[0][1]["headers"]["Authorization"] == "Bearer test-only"
    assert requests[0][1]["json"]["document"]["document_url"].startswith(
        "data:application/pdf;base64,"
    )
    assert requests[1][0].endswith("/chat/completions")


def test_beer_name_api_accepts_new_and_legacy_identifiers(client):
    new_beer = client.post("/api/v1/beers", json={"name": "API Nieuwe Bier"})
    assert new_beer.status_code == 201, new_beer.text
    legacy_beer = client.post("/api/v1/beer-types", json={"name": "API Oude Bier"})
    assert legacy_beer.status_code == 201, legacy_beer.text
    for payload in [
        {
            "beer_id": new_beer.json()["id"],
            "version_number": "NEW-1",
            "effective_from": "2026-01-01",
        },
        {
            "beer_type_id": legacy_beer.json()["id"],
            "version_number": "LEGACY-1",
            "effective_from": "2026-01-01",
        },
    ]:
        response = client.post("/api/v1/basislijst-versions", json=payload)
        assert response.status_code == 201, response.text


def test_new_active_basislijst_deactivates_previous(db, client):
    beer = Beer(name="Versiebier")
    db.add(beer)
    db.commit()
    for version_number in ("V1", "V2"):
        response = client.post(
            "/ui/basislijst-versions",
            data={
                "beer_id": str(beer.id),
                "version_number": version_number,
                "status": "ACTIVE",
                "effective_from": "2026-01-01",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
    first = db.query(BasislijstVersion).filter_by(beer_id=beer.id, version_number="V1").one()
    second = db.query(BasislijstVersion).filter_by(beer_id=beer.id, version_number="V2").one()
    db.refresh(first)
    db.refresh(second)
    assert first.status == "INACTIVE"
    assert second.status == "ACTIVE"


def test_bulk_basislijst_lines_save_together(db, client):
    beer = Beer(name="Bulkbier")
    db.add(beer)
    db.flush()
    version = BasislijstVersion(
        beer_id=beer.id,
        version_number="V1",
        status="ACTIVE",
        effective_from=date(2026, 1, 1),
    )
    db.add(version)
    db.flush()
    mout = Ingredient(name="Bulk Mout", category="mout", unit="kg", min_stock=0)
    hop = Ingredient(name="Bulk Hop", category="hop", unit="kg", min_stock=0)
    db.add_all([mout, hop])
    db.commit()
    response = client.post(
        "/ui/basislijst-lines/bulk",
        data={
            "basislijst_version_id": str(version.id),
            "ingredient_id_0": str(mout.id),
            "quantity_per_hl_0": "100",
            "unit_0": "kg",
            "ingredient_id_6": str(hop.id),
            "quantity_per_hl_6": "0.2",
            "unit_6": "kg",
            "post_fermentation_6": "true",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    lines = db.query(BasislijstLine).filter_by(basislijst_version_id=version.id).all()
    assert len(lines) == 2
    assert {line.ingredient_id for line in lines} == {mout.id, hop.id}
    assert any(line.post_fermentation for line in lines)


def test_brewfather_upload_without_api_key(db, client, monkeypatch):
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    response = client.post(
        "/ui/brewfather/upload",
        files={"file": ("brewfather.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    document = db.query(IncomingDocument).one()
    assert document.document_type == "BREWFATHER_PDF"
    assert document.status == "ERROR"
    assert "AI_NOT_CONFIGURED" in document.error_message
    assert client.get(f"/basislijsten/brewfather/{document.id}").status_code == 200


def test_brewfather_import_creates_basislijst(db, client):
    beer = Beer(name="Brewfather Bier")
    db.add(beer)
    db.flush()
    previous = BasislijstVersion(
        beer_id=beer.id,
        version_number="Vorige",
        status="ACTIVE",
        effective_from=date(2026, 1, 1),
    )
    db.add(previous)
    db.commit()
    document = IncomingDocument(
        document_type="BREWFATHER_PDF",
        file_name="brewfather.pdf",
        content_type="application/pdf",
        file_data=b"%PDF-1.4 test",
        status="REVIEW",
        extracted_data={
            "recipe": {
                "beer_name": "Brewfather Bier",
                "plato": "12.5",
                "brewing_yield": "85",
                "source_volume_l": "20",
                "version_number": "BF-1",
                "items": [
                    {
                        "ingredient": "Brewfather Mout",
                        "quantity_per_hl": "125.5",
                        "unit": "kg",
                        "post_fermentation": False,
                    },
                    {
                        "ingredient": "Brewfather Hop",
                        "quantity_per_hl": "100",
                        "unit": "g",
                        "post_fermentation": True,
                    },
                ],
            }
        },
    )
    db.add(document)
    db.commit()
    review = client.get(f"/basislijsten/brewfather/{document.id}")
    assert review.status_code == 200
    assert "Brewfather Bier" in review.text
    response = client.post(
        f"/ui/brewfather/{document.id}/import",
        data={"status": "DRAFT"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    beer = db.query(Beer).filter_by(name="Brewfather Bier").one()
    version = db.query(BasislijstVersion).filter_by(beer_id=beer.id, version_number="BF-1").one()
    lines = db.query(BasislijstLine).filter_by(basislijst_version_id=version.id).all()
    assert version.status == "DRAFT"
    assert version.document_reference == f"BREWFATHER:{document.id}"
    assert len(lines) == 2
    assert {line.unit for line in lines} == {"kg", "g"}
    db.refresh(document)
    assert document.status == "IMPORTED"
    assert client.get(f"/basislijsten/brewfather/{document.id}").status_code == 200
    manage_page = client.get("/basislijsten")
    assert manage_page.status_code == 200
    assert f'action="/ui/basislijst-versions/{version.id}/status"' in manage_page.text
    token = client.cookies.get("brewfather_csrf")
    assert token
    response = client.post(
        f"/ui/basislijst-versions/{version.id}/status",
        data={"status": "ACTIVE", "_csrf": token},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.refresh(previous)
    db.refresh(version)
    assert version.status == "ACTIVE"
    assert previous.status == "INACTIVE"


def test_brewfather_extraction_parses_recipe(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-only")

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def post(self, url, **kwargs):
            if url.endswith("/ocr"):
                return FakeResponse({"pages": [{"markdown": "Brewfather Bier 20 l"}]})
            return FakeResponse(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "beer_name": "Brewfather Bier",
                                        "plato": "12.5",
                                        "brewing_yield": "85",
                                        "source_volume_l": "20",
                                        "version_number": "BF-1",
                                        "items": [
                                            {
                                                "ingredient": "Brewfather Mout",
                                                "quantity_per_hl": "125.5",
                                                "unit": "kg",
                                                "post_fermentation": False,
                                            }
                                        ],
                                    }
                                )
                            }
                        }
                    ]
                }
            )

    monkeypatch.setattr(httpx, "Client", FakeClient)
    document = IncomingDocument(
        content_type="application/pdf",
        file_data=b"%PDF-1.4 test",
    )
    recipe = services.extract_brewfather_recipe(document)
    assert recipe.beer_name == "Brewfather Bier"
    assert recipe.items[0].quantity_per_hl == Decimal("125.5")
    assert recipe.source_volume_l == Decimal("20")


def test_excise_report_filters_non_fermentable_ingredients(db, client):
    beer = Beer(name="Filterbier")
    db.add(beer)
    db.flush()
    version = BasislijstVersion(
        beer_id=beer.id,
        version_number="V1",
        status="ACTIVE",
        effective_from=date(2026, 1, 1),
    )
    db.add(version)
    db.flush()
    malt = Ingredient(name="Filter Mout", category="mout", unit="kg", fermentable=True)
    hop = Ingredient(name="Filter Hop", category="hop", unit="g", fermentable=False)
    db.add_all([malt, hop])
    db.flush()
    db.add_all(
        [
            BasislijstLine(
                basislijst_version_id=version.id,
                ingredient_id=malt.id,
                quantity_per_hl=100,
                unit="kg",
            ),
            BasislijstLine(
                basislijst_version_id=version.id,
                ingredient_id=hop.id,
                quantity_per_hl=100,
                unit="g",
            ),
        ]
    )
    db.commit()
    manage_page = client.get("/basislijsten")
    assert "Filter Mout" in manage_page.text
    assert "Filter Hop" in manage_page.text
    report = client.get(f"/reports/basislijst?version_id={version.id}")
    assert "Filter Mout" in report.text
    assert "Filter Hop" not in report.text
    consolidated = client.get("/reports/all")
    assert "Filter Mout" in consolidated.text
    assert "Filter Hop" not in consolidated.text
    pdf = client.get("/reports/basis-lijsten/pdf")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"].startswith("application/pdf")
    assert pdf.headers["content-disposition"].startswith("attachment")
    assert pdf.content.startswith(b"%PDF")


def test_supplier_alias_uses_canonical_ingredient(db):
    supplier = Supplier(name="Supplier X")
    pils = Ingredient(name="Pilsmout", category="mout", unit="kg", fermentable=True)
    db.add_all([supplier, pils])
    db.flush()
    db.add(
        IngredientAlias(
            ingredient_id=pils.id,
            alias_name="Pilsen MD",
            normalized_name=services.normalize_alias("Pilsen MD"),
            supplier_id=supplier.id,
            source="MANUAL",
        )
    )
    db.commit()
    assert services.canonical_ingredient_candidates(db, "Pilsen MD", supplier.id) == [pils]
    summary = services.import_incoming_rows(
        db,
        [
            {
                "ingredient": "Pilsen MD",
                "category": "mout",
                "unit": "kg",
                "lot_code": "ALIAS-LOT",
                "quantity": "10",
                "supplier": "Supplier X",
            }
        ],
    )
    assert summary["ingredients_created"] == 0
    assert db.query(Ingredient).count() == 1
    assert db.query(IngredientLot).filter_by(lot_code="ALIAS-LOT").one().ingredient_id == pils.id


def test_ai_alias_suggestion_is_not_saved_until_confirmation(db, client, monkeypatch):
    supplier = Supplier(name="Supplier AI")
    pils = Ingredient(name="Pilsmout", category="mout", unit="kg", fermentable=True)
    db.add_all([supplier, pils])
    db.commit()
    monkeypatch.setenv("MISTRAL_API_KEY", "test-only")

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def post(self, url, **kwargs):
            return FakeResponse(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"candidates": [{"ingredient_id": pils.id, "reason": "Pilsmout"}]}
                                )
                            }
                        }
                    ]
                }
            )

    monkeypatch.setattr(httpx, "Client", FakeClient)
    candidates = services.suggest_canonical_ingredients(db, "Pilsen MD", supplier.id)
    assert [candidate.id for candidate in candidates] == [pils.id]
    assert db.query(IngredientAlias).count() == 0
    response = client.post(
        "/ui/ingredients/map-suggest",
        data={"alias_name": "Pilsen MD", "supplier_id": str(supplier.id)},
    )
    assert response.status_code == 200
    assert "Pilsmout" in response.text
    response = client.post(
        "/ui/ingredients/alias",
        data={
            "ingredient_id": str(pils.id),
            "alias_name": "Pilsen MD",
            "supplier_id": str(supplier.id),
            "source": "AI",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    alias = db.query(IngredientAlias).one()
    assert alias.ingredient_id == pils.id
    assert alias.source == "AI"


def test_approved_brewfather_import_updates_existing_beer_plato(db):
    beer = Beer(name="Brewfather Bier")
    db.add(beer)
    db.commit()
    document = IncomingDocument(
        document_type="BREWFATHER_PDF",
        file_name="brewfather.pdf",
        content_type="application/pdf",
        file_data=b"%PDF-1.4 test",
    )
    db.add(document)
    db.commit()
    recipe = BrewfatherRecipe.model_validate(
        {
            "beer_name": "Brewfather Bier",
            "plato": "12.5",
            "brewing_yield": "85",
            "items": [
                {
                    "ingredient": "Brewfather Mout",
                    "quantity_per_hl": "125.5",
                    "unit": "kg",
                }
            ],
        }
    )
    services.import_brewfather_recipe(db, document, recipe, status="ACTIVE")
    db.refresh(beer)
    assert beer.plato == Decimal("12.5")
    assert beer.brewing_yield == Decimal("85")


def test_ai_upload_stores_editable_review_rows(db, client, monkeypatch):
    def fake_extract(document, db=None):
        return [
            IncomingReviewRow(
                ingredient="AI Mout",
                unit="kg",
                quantity="25",
                lot_code=None,
                warnings=["lotnummer ontbreekt; vul aan"],
            )
        ]

    monkeypatch.setattr(services, "extract_incoming_document", fake_extract)
    response = client.post(
        "/ui/incoming/upload",
        data={"use_ai": "true", "document_type": "DELIVERY_NOTE"},
        files={"file": ("delivery.pdf", b"%PDF-1.4 test", "application/pdf")},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    document = db.query(IncomingDocument).one()
    assert document.status == "REVIEW"
    assert document.extracted_data["items"][0]["lot_code"] is None
    page = client.get(f"/incoming/{document.id}")
    assert page.status_code == 200
    assert 'name="item_0_lot_code"' in page.text


def _review_document(db):
    document = IncomingDocument(
        document_type="DELIVERY_NOTE",
        file_name="review-delivery.pdf",
        content_type="application/pdf",
        file_data=b"%PDF-1.4 test",
        status="REVIEW",
        extracted_data={
            "items": [
                {
                    "ingredient": "Review Mout",
                    "category": "RAW_MATERIAL",
                    "unit": "kg",
                    "lot_code": None,
                    "quantity": "25",
                    "expiry_date": None,
                    "supplier": None,
                    "delivery_note": "DL-REVIEW",
                    "received_at": None,
                    "warnings": ["lotnummer ontbreekt; vul aan"],
                }
            ]
        },
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    return document


def test_ai_delivery_note_keeps_incomplete_rows_for_review(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "test-only")

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def post(self, url, **kwargs):
            if url.endswith("/ocr"):
                return FakeResponse({"pages": [{"markdown": "Leveringsbon met on-duidelijke regels"}]})
            payload = {
                "items": [
                    {
                        "ingredient": "Mout",
                        "unit": "kg",
                        "lot_code": None,
                        "quantity": "30 750",
                        "expiry_date": "13/45/2026",
                        "received_at": "03/12/2026",
                    },
                    "geen geldig object",
                    {
                        "ingredient": "Hop",
                        "unit": "kg",
                        "lot_code": "HOP-1",
                        "quantity": True,
                    },
                ]
            }
            content = f"```json\n{json.dumps(payload)}\n```"
            return FakeResponse({"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(httpx, "Client", FakeClient)
    document = IncomingDocument(
        file_name="delivery.pdf",
        content_type="application/pdf",
        file_data=b"%PDF-1.4 test",
    )
    rows = services.extract_incoming_document(document)
    assert len(rows) == 3
    assert rows[0].lot_code is None
    assert rows[0].quantity == "30 750"
    assert rows[0].expiry_date == "13/45/2026"
    assert any("lotnummer" in warning for warning in rows[0].warnings)
    assert any("hoeveelheid" in warning for warning in rows[0].warnings)
    assert any("houdbaarheidsdatum" in warning for warning in rows[0].warnings)
    assert rows[1].ingredient is None
    assert rows[1].warnings == ["Ongeldige AI-regel; vul de gegevens handmatig in"]
    assert rows[2].quantity == "True"
    assert any("hoeveelheid" in warning for warning in rows[2].warnings)


def test_csv_import_remains_strict_when_lot_is_missing():
    with pytest.raises(BusinessRuleError) as error:
        services.parse_incoming_file(
            "delivery.csv",
            b"ingredient,unit,lot_code,quantity\nMout,kg,,25\n",
        )
    assert error.value.code == "INVALID_IMPORT_ROW"


def test_incoming_review_edits_are_preserved_until_complete(db, client):
    document = _review_document(db)
    page = client.get(f"/incoming/{document.id}")
    assert page.status_code == 200
    assert 'name="item_0_lot_code"' in page.text
    assert "lotnummer ontbreekt; vul aan" in page.text
    token = client.cookies.get("brewfather_csrf")
    assert token
    payload = {
        "_csrf": token,
        "item_0_ingredient": "Review Mout",
        "item_0_category": "RAW_MATERIAL",
        "item_0_unit": "kg",
        "item_0_lot_code": "",
        "item_0_quantity": "25",
        "item_0_expiry_date": "",
        "item_0_supplier": "",
        "item_0_delivery_note": "DL-REVIEW",
        "item_0_received_at": "",
    }
    response = client.post(
        f"/ui/incoming/{document.id}/import",
        data=payload,
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.refresh(document)
    assert document.status == "REVIEW"
    assert "INCOMPLETE_REVIEW_ROW" in document.error_message
    assert document.extracted_data["items"][0]["quantity"] == "25"
    assert db.query(IngredientLot).count() == 0
    page = client.get(f"/incoming/{document.id}")
    assert "INCOMPLETE_REVIEW_ROW" in page.text
    assert 'value="25"' in page.text

    payload["item_0_lot_code"] = "LOT-REVIEW-1"
    response = client.post(
        f"/ui/incoming/{document.id}/import",
        data=payload,
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.refresh(document)
    assert document.status == "IMPORTED"
    assert document.error_message is None
    ingredient = db.query(Ingredient).filter_by(name="Review Mout").one()
    lot = db.query(IngredientLot).filter_by(lot_code="LOT-REVIEW-1").one()
    assert lot.ingredient_id == ingredient.id
    assert db.query(Receipt).count() == 1


def test_incoming_review_handles_null_warnings(db, client):
    document = _review_document(db)
    document.extracted_data["items"][0]["warnings"] = None
    db.commit()
    page = client.get(f"/incoming/{document.id}")
    assert page.status_code == 200
    assert 'name="item_0_lot_code"' in page.text


def test_incoming_review_import_requires_csrf(db, client):
    document = _review_document(db)
    response = client.post(
        f"/ui/incoming/{document.id}/import",
        data={"item_0_ingredient": "Review Mout"},
        follow_redirects=False,
    )
    assert response.status_code == 403
    db.refresh(document)
    assert document.status == "REVIEW"
    assert db.query(IngredientLot).count() == 0


def test_incoming_review_import_rejects_non_loopback(db):
    document = _review_document(db)
    with TestClient(app, client=("203.0.113.10", 50000)) as remote_client:
        response = remote_client.post(
            f"/ui/incoming/{document.id}/import",
            data={},
            follow_redirects=False,
        )
    assert response.status_code == 403
    assert "Alleen lokale toegang" in response.text
    db.refresh(document)
    assert document.status == "REVIEW"
