import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


OFFICIAL_SOURCES = (
    "FOD Financiën — Bier brouwen: basislijst in 5 exemplaren en brouwaangifte per biersoort "
    "in 3 exemplaren vóór de vervaardiging.",
    "Officiële formulierreferentie: ACC_FORM_Brouwaangifte-17-03-2017.pdf. "
    "Controleer het actuele formulier en de bevoegde dienst vóór indiening.",
)


def _text(value) -> str:
    if value is None or value == "":
        value = "—"
    return escape(str(value)).replace("\n", "<br/>")


def _styles():
    base = getSampleStyleSheet()
    body = ParagraphStyle(
        "BreweryBody",
        parent=base["BodyText"],
        fontName="Helvetica",
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#292524"),
    )
    header = ParagraphStyle(
        "BreweryHeader",
        parent=body,
        textColor=colors.white,
        fontName="Helvetica-Bold",
    )
    title = ParagraphStyle(
        "BreweryTitle",
        parent=base["Title"],
        fontName="Helvetica-Bold",
        fontSize=18,
        leading=22,
        textColor=colors.HexColor("#332219"),
        spaceAfter=6,
    )
    section = ParagraphStyle(
        "BrewerySection",
        parent=base["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=14,
        textColor=colors.HexColor("#573c2b"),
        spaceBefore=10,
        spaceAfter=5,
    )
    note = ParagraphStyle(
        "BreweryNote",
        parent=body,
        fontSize=7,
        leading=9,
        textColor=colors.HexColor("#6b625a"),
    )
    return body, header, title, section, note


def _table(rows, widths, body_style, header_style, show_header: bool = True):
    converted = []
    for row_index, row in enumerate(rows):
        style = header_style if show_header and row_index == 0 else body_style
        converted.append([Paragraph(_text(cell), style) for cell in row])
    table = Table(
        converted,
        colWidths=[width * mm for width in widths],
        repeatRows=1 if show_header else 0,
        hAlign="LEFT",
    )
    commands = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#ded5c8")),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    if show_header:
        commands.extend(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#573c2b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ]
        )
    table.setStyle(TableStyle(commands))
    return table


def _footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(colors.HexColor("#6b625a"))
    canvas.drawString(18 * mm, 10 * mm, "Concept brouwaangifte — controleer het officiële formulier vóór indiening")
    canvas.drawRightString(192 * mm, 10 * mm, f"Pagina {doc.page}")
    canvas.restoreState()


def render_brew_declaration_pdf(data: dict) -> bytes:
    body, header, title, section, note = _styles()
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title=f"Brouwaangifte {data['beer'].name}",
        author="Brouwerij Stock",
    )
    brewery = data["brewery"]
    warehouse = data["warehouse"]
    office = data["customs_office"]
    beer = data["beer"]
    version = data["version"]
    story = [
        Paragraph("BROUWAANGIFTE", title),
        Paragraph(_text(beer.name), body),
        Paragraph(_text(f"Graden Plato: {data['plato'] if data['plato'] is not None else 'ONTBREEKT'}"), body),
        Paragraph(_text(data["declaration_number"]), note),
        Spacer(1, 4 * mm),
    ]
    if not data.get("configuration_complete"):
        story.extend(
            [
                Paragraph(
                    "ONVOLLEDIGE CONFIGURATIE: vul de brouwerij-, entrepot- en douanekantorgegevens aan via Configuratie.",
                    body,
                ),
                Spacer(1, 3 * mm),
            ]
        )
    if data.get("plato_missing"):
        story.extend(
            [
                Paragraph("PLATO ONTBREEKT: vul de graden Plato in via Basislijsten vóór indiening.", body),
                Spacer(1, 3 * mm),
            ]
        )
    story.extend(
        [
            Paragraph("1. Brouwerij en belastingentrepot", section),
            _table(
                [
                    ["Veld", "Gegevens"],
                    ["Brouwerij", brewery.name if brewery else "—"],
                    ["Ondernemingsnummer", brewery.enterprise_number if brewery else "—"],
                    ["Adres", brewery.address if brewery else "—"],
                    ["Jaarproductie (hl)", brewery.annual_production_hl if brewery else "—"],
                    [
                        "Kleine zelfstandige brouwerij",
                        ("Ja" if brewery.independent_small_brewery else "Nee") if brewery else "—",
                    ],
                    ["Entrepotnummer / vergunning", warehouse.permit_number if warehouse else "—"],
                    ["Entrepotstatus", warehouse.status if warehouse else "—"],
                    [
                        "Geldig van / tot",
                        f"{warehouse.valid_from} / {warehouse.valid_to or '—'}" if warehouse else "—",
                    ],
                ],
                [55, 119],
                body,
                header,
            ),
            Paragraph("2. Bevoegd douane- of hulpkantoor", section),
            _table(
                [
                    ["Veld", "Gegevens"],
                    ["Kantoor", office.name if office else "—"],
                    ["Adres", office.address if office else "—"],
                    ["Telefoon", office.phone if office else "—"],
                    ["E-mail", office.email if office else "—"],
                    ["Referentie", office.reference if office else "—"],
                ],
                [55, 119],
                body,
                header,
            ),
            Paragraph("3. Bier en basislijst", section),
            _table(
                [
                    ["Veld", "Gegevens"],
                    ["Handelsbenaming", beer.name],
                    ["Graden Plato", data["plato"] if data["plato"] is not None else "ONTBREEKT"],
                    ["Brouwrendement", beer.brewing_yield if beer.brewing_yield is not None else "—"],
                    ["Basislijstversie", version.version_number],
                    ["Status", version.status],
                    ["Geldig vanaf", version.effective_from],
                ],
                [55, 119],
                body,
                header,
            ),
            Paragraph("4. Geplande brouwsels", section),
        ]
    )
    batch_rows = [["Batch", "Productiedatum", "Volume (hl)", "Gistvat", "Status"]]
    for batch in data["batches"]:
        batch_rows.append(
            [
                batch.batch_number,
                batch.production_date,
                batch.planned_volume_hl,
                data["fermenter_names"].get(batch.id, batch.fermenter_id),
                batch.status,
            ]
        )
    if len(batch_rows) == 1:
        batch_rows.append(["Geen toekomstige geplande batches", "—", "—", "—", "—"])
    story.extend(
        [
            _table(batch_rows, [34, 30, 25, 45, 40], body, header),
            Paragraph("5. Grondstoffen per hectoliter afgewerkt product", section),
        ]
    )
    ingredient_rows = [["Grondstof", "Categorie", "Hoeveelheid per hl", "Eenheid", "Vergistbaar"]]
    for row in data["lines"]:
        ingredient = row["ingredient"]
        line = row["line"]
        ingredient_rows.append(
            [
                ingredient.name if ingredient else line.ingredient_id,
                ingredient.category if ingredient else "—",
                line.quantity_per_hl,
                line.unit,
                "Ja" if ingredient and ingredient.fermentable else "Nee",
            ]
        )
    story.extend(
        [
            _table(ingredient_rows, [48, 30, 30, 22, 34], body, header),
            Paragraph("6. Indiening en handtekening", section),
            _table(
                [
                    ["Datum", "Handtekening erkende entrepothouder", "Ontvangst door bevoegde dienst"],
                    ["", "", ""],
                ],
                [45, 70, 59],
                body,
                header,
            ),
            Spacer(1, 4 * mm),
            Paragraph(_text(OFFICIAL_SOURCES[0]), note),
            Paragraph(_text(OFFICIAL_SOURCES[1]), note),
        ]
    )
    document.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buffer.getvalue()
