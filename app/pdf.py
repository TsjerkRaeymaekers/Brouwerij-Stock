import io
import re
from datetime import date
from decimal import Decimal
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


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


def _number(value) -> str:
    if value is None:
        return "—"
    number = Decimal(str(value))
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def _styles():
    base = getSampleStyleSheet()
    body = ParagraphStyle(
        "OfficialBody",
        parent=base["BodyText"],
        fontName="Helvetica",
        fontSize=9,
        leading=11,
        textColor=colors.black,
        alignment=TA_LEFT,
    )
    bold = ParagraphStyle(
        "OfficialBold",
        parent=body,
        fontName="Helvetica-Bold",
    )
    small = ParagraphStyle(
        "OfficialSmall",
        parent=body,
        fontSize=7.5,
        leading=9,
    )
    small_bold = ParagraphStyle(
        "OfficialSmallBold",
        parent=small,
        fontName="Helvetica-Bold",
    )
    centered = ParagraphStyle(
        "OfficialCentered",
        parent=bold,
        alignment=TA_CENTER,
    )
    title = ParagraphStyle(
        "OfficialTitle",
        parent=centered,
        fontSize=11,
        leading=14,
    )
    section = ParagraphStyle(
        "OfficialSection",
        parent=bold,
        fontSize=10,
        leading=12,
        spaceBefore=6,
        spaceAfter=4,
    )
    return body, bold, small, small_bold, centered, title, section


def _paragraph(value, style):
    return Paragraph(_text(value), style)


def _table(rows, widths, body_style, header_style=None, grid=True, header=False):
    converted = []
    for row_index, row in enumerate(rows):
        style = header_style if header and row_index == 0 and header_style else body_style
        converted.append([_paragraph(cell, style) for cell in row])
    table = Table(
        converted,
        colWidths=[width * mm for width in widths],
        repeatRows=1 if header else 0,
        hAlign="LEFT",
    )
    commands = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    if grid:
        commands.append(("GRID", (0, 0), (-1, -1), 0.45, colors.black))
    if header:
        commands.append(("BACKGROUND", (0, 0), (-1, 0), colors.white))
    table.setStyle(TableStyle(commands))
    return table


def _footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(colors.black)
    canvas.drawString(13 * mm, 9 * mm, "Concept brouwaangifte — controleer het officiële formulier vóór indiening")
    canvas.drawRightString(197 * mm, 9 * mm, f"Pagina {doc.page}")
    canvas.restoreState()


def _date_and_time(value, fallback_date=None):
    if value is None:
        return fallback_date or "—", "—"
    return value.strftime("%d/%m/%Y"), value.strftime("%H:%M")


def _email_addresses(office):
    if not office or not office.email:
        return []
    return [part.strip() for part in re.split(r"[,;\n]+", office.email) if part.strip()]


def _batch_plato(batch, default_plato):
    return batch.final_plato if batch.final_plato is not None else default_plato


def _official_form_story(data, styles):
    body, bold, small, small_bold, centered, title, section = styles
    brewery = data["brewery"]
    warehouse = data["warehouse"]
    office = data["customs_office"]
    beer = data["beer"]
    batches = data["batches"]
    plato = data.get("plato", beer.plato)
    permit = warehouse.permit_number if warehouse else "—"
    brewery_name = brewery.name if brewery else "—"
    brewery_address = brewery.address if brewery else "—"
    production_location = (
        brewery.production_location
        if brewery and brewery.production_location
        else brewery_address
    )
    contact_person = brewery.contact_person if brewery and brewery.contact_person else "—"
    office_name = office.name if office else "—"
    declaration_date = (
        data["selected_batch"].production_date
        if data.get("selected_batch")
        else batches[0].production_date
        if batches
        else date.today()
    )
    story = [
        _paragraph(
            f"{brewery_name}, {brewery_address} met productie te {production_location}",
            bold,
        ),
        Spacer(1, 2 * mm),
        _paragraph(f"ERKEND ENTREPOTHOUDER Nr.: {permit}", centered),
        Spacer(1, 2 * mm),
        _table(
            [
                ["EXEMPLAAR HULPKANTOOR", f"HULPKANTOOR: {office_name}"],
                ["EXEMPLAAR AANGEVER", f"NR.: {permit}"],
                ["EXEMPLAAR KLAMA ABC-SBC", " "],
            ],
            [70, 114],
            small_bold,
            grid=False,
        ),
        Spacer(1, 2 * mm),
        _table(
            [[f"(elektronische) BROUWAANGIFTE {data['declaration_number']}"]],
            [184],
            title,
            grid=True,
        ),
        Spacer(1, 3 * mm),
        _paragraph(
            f"Ondergetekende {contact_person}, verklaart in het belastingentrepot "
            f"(brouwerij {brewery_name}) te {production_location}, volgend(e) brouwsel(s) "
            "te willen vervaardigen, in overeenstemming met de gegevens van de onderstaande tabel.",
            body,
        ),
        Spacer(1, 2 * mm),
        _paragraph(f"Belastingentrepot nr.: {permit}", body),
        _paragraph(f"Te {production_location}, {declaration_date.strftime('%d/%m/%Y')}", body),
        _paragraph(f"{contact_person},", body),
        _paragraph("brouwmeester", body),
        _paragraph("(handtekening) (2)", body),
        Spacer(1, 4 * mm),
    ]
    if not data.get("configuration_complete"):
        story.extend(
            [
                _paragraph(
                    "ONVOLLEDIGE CONFIGURATIE: vul de brouwerij-, entrepot- en douanekantorgegevens aan via Configuratie.",
                    small_bold,
                ),
                Spacer(1, 2 * mm),
            ]
        )
    if data.get("plato_missing"):
        story.extend(
            [
                _paragraph("PLATO ONTBREEKT: vul de graden Plato in via Basislijsten vóór indiening.", small_bold),
                Spacer(1, 2 * mm),
            ]
        )
    batch_rows = [
        [
            "Nummer van het brouwsel (3)",
            "Begin van de werken in de roerkuip\ndatum\nuur",
            "Bijeenbrengen van het wort\ndatum\nuur",
            "Einde van het brouwsel\ndatum\nuur",
            "Naam bier / liter / graden plato / opmerkingen",
        ]
    ]
    for batch in batches:
        mash_date, mash_time = _date_and_time(batch.mash_start_at, batch.production_date)
        wort_date, wort_time = _date_and_time(batch.wort_at)
        end_date, end_time = _date_and_time(batch.production_end_at)
        batch_plato = _batch_plato(batch, plato)
        liters = Decimal(str(batch.planned_volume_hl)) * Decimal("100")
        batch_rows.append(
            [
                batch.batch_number,
                f"{mash_date}\n{mash_time}",
                f"{wort_date}\n{wort_time}",
                f"{end_date}\n{end_time}",
                f"{beer.name} / {_number(liters)} l / "
                f"{_number(batch_plato) if batch_plato is not None else 'ONTBREEKT'}P / "
                f"{batch.remarks or '—'}",
            ]
        )
    if len(batch_rows) == 1:
        batch_rows.append(["—", "—", "—", "—", "Geen geplande brouwsels"])
    story.extend(
        [
            _table(batch_rows, [24, 35, 40, 40, 45], small, small_bold, header=True),
            Spacer(1, 4 * mm),
            _paragraph("Toelichting en modus vivendi:-", small_bold),
        ]
    )
    email_addresses = _email_addresses(office)
    first_email = email_addresses[0] if email_addresses else "—"
    story.append(
        _paragraph(
            "Brouwaangifte (dag- of weekaangifte) 3 dagen voor het begin van de productie "
            f"doormailen naar {first_email}",
            small,
        )
    )
    for email_address in email_addresses[1:]:
        story.append(_paragraph(email_address, small))
    story.extend(
        [
            Spacer(1, 2 * mm),
            _paragraph(
                "De brouwaangiften worden doorlopend genummerd vanaf 1 januari tot 31 december van hetzelfde jaar.",
                small,
            ),
            _paragraph(
                "Niet nodig wanneer verzonden met een herkenbaar of gekend e-mailadres van de verzender of de erkend entrepothouder.",
                small,
            ),
            _paragraph(
                "Ieder brouwsel krijgt een doorlopend nummer te beginnen met het eerste brouwsel van het kalenderjaar.",
                small,
            ),
            _paragraph(
                "Wijzigingen van de brouwgegevens zoals hierboven vermeld na indienen van de aangifte of bij het brouwen moeten zo snel als mogelijk worden gemeld, al dan niet met dit model van aangifte. (e-mail, telefoon, ..)",
                small,
            ),
        ]
    )
    return story


def _appendix_story(data, styles):
    body, bold, small, small_bold, centered, title, section = styles
    beer = data["beer"]
    version = data["version"]
    plato = data.get("plato", beer.plato)
    story = [
        PageBreak(),
        _paragraph("Bijlage — basislijst en traceerbaarheid", title),
        _paragraph("Deze bijlage is geen onderdeel van het officiële brouwaangifteformulier.", small),
        Spacer(1, 3 * mm),
        _paragraph("Bier en basislijst", section),
        _table(
            [
                ["Veld", "Gegevens"],
                ["Handelsbenaming", beer.name],
                ["Graden Plato", _number(plato) if plato is not None else "ONTBREEKT"],
                ["Brouwrendement", _number(beer.brewing_yield)],
                ["Basislijstversie", version.version_number],
                ["Status", version.status],
                ["Geldig vanaf", version.effective_from],
            ],
            [55, 129],
            body,
            small_bold,
            header=True,
        ),
        Spacer(1, 3 * mm),
        _paragraph("Grondstoffen per hectoliter afgewerkt product", section),
    ]
    ingredient_rows = [["Grondstof", "Categorie", "Hoeveelheid per hl", "Eenheid", "Vergistbaar"]]
    for row in data["lines"]:
        ingredient = row["ingredient"]
        line = row["line"]
        ingredient_rows.append(
            [
                ingredient.name if ingredient else line.ingredient_id,
                ingredient.category if ingredient else "—",
                _number(line.quantity_per_hl),
                line.unit,
                "Ja" if ingredient and ingredient.fermentable else "Nee",
            ]
        )
    story.extend(
        [
            _table(ingredient_rows, [48, 30, 30, 22, 34], body, small_bold, header=True),
            Spacer(1, 4 * mm),
            _paragraph(OFFICIAL_SOURCES[0], small),
            _paragraph(OFFICIAL_SOURCES[1], small),
        ]
    )
    return story


def render_brew_declaration_pdf(data: dict) -> bytes:
    styles = _styles()
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=13 * mm,
        leftMargin=13 * mm,
        topMargin=8 * mm,
        bottomMargin=18 * mm,
        title=f"Brouwaangifte {data['beer'].name}",
        author="Brouwerij Stock",
    )
    story = _official_form_story(data, styles)
    story.extend(_appendix_story(data, styles))
    document.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buffer.getvalue()


def _basislijst_footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(colors.black)
    canvas.drawString(13 * mm, 9 * mm, "Concept accijnsbasislijsten — controleer de actuele wetgeving")
    canvas.drawRightString(197 * mm, 9 * mm, f"Pagina {doc.page}")
    canvas.restoreState()


def _basislijst_date(value):
    return value.strftime("%d/%m/%Y") if value else "—"


def render_basislijst_pdf(rows: list[dict]) -> bytes:
    body, bold, small, small_bold, centered, title, section = _styles()
    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=13 * mm,
        leftMargin=13 * mm,
        topMargin=8 * mm,
        bottomMargin=18 * mm,
        title="Accijnsbasislijsten",
        author="Brouwerij Stock",
    )
    story = [
        _paragraph("Accijnsbasislijsten", title),
        _paragraph("Geconsolideerd overzicht van alle basislijstversies", section),
        _paragraph(
            "Alle statussen zijn opgenomen. Voor de accijnsadministratie worden alleen "
            "grondstoffen weergegeven die in de grondstoffiche als vergistbaar zijn gemarkeerd.",
            small,
        ),
        _paragraph(
            "Concept voor controle: raadpleeg de actuele accijnswetgeving en de bevoegde dienst "
            "vóór gebruik als officieel document.",
            small,
        ),
        Spacer(1, 4 * mm),
    ]
    if not rows:
        story.append(_paragraph("Geen basislijsten geregistreerd.", body))
    for index, row in enumerate(rows):
        if index:
            story.append(PageBreak())
        version = row["version"]
        beer = row["beer"]
        story.extend(
            [
                _paragraph(
                    f"{beer.name if beer else 'Onbekende biernaam'} — basislijst {version.version_number}",
                    section,
                ),
                _table(
                    [
                        ["Veld", "Gegevens"],
                        ["Biernaam", beer.name if beer else "—"],
                        ["Basislijstversie", version.version_number],
                        ["Status", version.status],
                        ["Geldig vanaf", _basislijst_date(version.effective_from)],
                        ["Geldig tot", _basislijst_date(version.effective_to)],
                        [
                            "Graden Plato",
                            _number(beer.plato) if beer and beer.plato is not None else "—",
                        ],
                        ["Brouwrendement", _number(beer.brewing_yield) if beer else "—"],
                        ["Documentreferentie", version.document_reference or "—"],
                    ],
                    [55, 129],
                    body,
                    small_bold,
                    header=True,
                ),
                Spacer(1, 3 * mm),
                _paragraph("Vergistbare grondstoffen per hectoliter afgewerkt product", small_bold),
            ]
        )
        ingredient_rows = [
            ["Grondstof", "Categorie", "Hoeveelheid per hl", "Eenheid", "Na gisting"]
        ]
        for line_row in row["lines"]:
            ingredient = line_row["ingredient"]
            if not ingredient or not ingredient.fermentable:
                continue
            line = line_row["line"]
            ingredient_rows.append(
                [
                    ingredient.name,
                    ingredient.category,
                    _number(line.quantity_per_hl),
                    line.unit,
                    "Ja" if line.post_fermentation else "Nee",
                ]
            )
        if len(ingredient_rows) == 1:
            story.append(_paragraph("Geen vergistbare grondstoffen gemarkeerd voor deze versie.", body))
        else:
            story.append(
                _table(ingredient_rows, [48, 32, 32, 22, 50], body, small_bold, header=True)
            )
    document.build(story, onFirstPage=_basislijst_footer, onLaterPages=_basislijst_footer)
    return buffer.getvalue()
