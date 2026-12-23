# Brouwerij-Stock

FastAPI- en SQLAlchemy-MVP voor Belgische brouwerijvoorraad, batchtraceerbaarheid en accijnsvoorbereiding.

## Lokale ontwikkeling

De ontwikkelserver en PostgreSQL worden uitsluitend op `127.0.0.1` beschikbaar gemaakt.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
docker compose up -d db
export DATABASE_URL='postgresql+psycopg2://brouwerij:brouwerij@127.0.0.1:5432/brouwerij'
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` voor de UI en `http://127.0.0.1:8000/docs` voor de API-documentatie.

Laad optioneel demogegevens met:

```bash
python -m app.seed
```

De UI bevat schermen voor batches, grondstoffen en lots, gistvaten en WIP, eindproducten en AC4, rapporten, traceerbaarheid, leveringen en wettelijke configuratie.

- `/incoming`: upload leveringsbonnen, facturen en foto's voor optionele Mistral OCR-extractie, of importeer CSV/XLSX. Geëxtraheerde regels worden eerst getoond ter controle voordat receipts en voorraadbewegingen worden aangemaakt.
- `/inventory`: canonieke grondstoffiches met aliassen per leverancier. Imports gebruiken exacte canonieke namen en aliassen voordat nieuwe grondstoffen worden aangemaakt. AI doet alleen voorstellen; een alias wordt pas opgeslagen na jouw bevestiging.
- `/basislijsten`: beheer biernamen, basislijstversies en receptuurregels per hectoliter. Meerdere grondstoffen kunnen in één tabel worden opgeslagen. Bij een nieuwe actieve of goedgekeurde versie wordt de vorige actieve versie van dezelfde biernaam automatisch inactief. Receptuurrijen kunnen dynamisch worden toegevoegd en de grondstoffendropdown toont bij zoeken maximaal vijf resultaten. Brewfather PDF's kunnen via drag-and-drop worden geüpload; na Mistral-extractie volgt een controlepagina voordat het recept wordt geïmporteerd. Grondstoffen hebben een vlag `fermentable`: de volledige basislijst toont alle ingrediënten, terwijl accijnsrapporten alleen vergistbare grondstoffen tonen. De vlag kan via de grondstoffiches worden aangepast.
- `/batches`: toekomstige batches inplannen met biernaam en actieve basislijst. Inplannen maakt geen voorraadbewegingen of gistvatvullingen; via **Start productie** worden die pas aangemaakt.
- `/reports/brouwaangifte`: overzicht van alle toekomstige planning en download van een brouwaangifte-PDF per biernaam. De PDF bevat brouwerij-, entrepot- en douanekantorgegevens, basislijst en geplande batches.
- `/reports/verliezen`: overzicht van WIP-verliezen en autoriteitsmeldingen.
- `/configuration`: eenmalig brouwerij-, belastingentrepot- en douanekantorgegevens instellen, naast tarieven en verpakkingsregels. Hier kun je ook je Brewfather UserID en API key met scope `recipes.read` opslaan; de key wordt niet in de pagina getoond.
- `/reports/all`: geconsolideerde, printbare accijnsrapporten voor brouwersgegevens, basislijsten, brouwaangifte, voorraadfiches, werkregister, verliezen en AC4.

CSV/XLSX-import vereist de kolommen `ingredient`, `unit`, `lot_code` en `quantity`. Optionele kolommen zijn `category`, `expiry_date`, `supplier`, `delivery_note` en `received_at`; een voorbeeld is beschikbaar via `/incoming/template.csv`.

## Brewfather API

Maak in Brewfather via **Settings → API keys** een key met alleen `recipes.read` en vul je UserID en key in via **Configuratie**. Open daarna **Basislijsten → Recepten selecteren en importeren**. Je selecteert zelf de recepten en de status van de nieuwe basislijstversies; er wordt niets automatisch geïmporteerd.

Via **Controleer nieuwe versies en afwijkingen** worden de huidige Brewfather API-versie en receptinhoud vergeleken met geïmporteerde basislijsten. Waarschuwingen verschijnen bij een andere versie, gewijzigde inhoud of een niet meer teruggevonden recept. Dit is een handmatige controle van de beschikbare API-gegevens, geen achtergrond-synchronisatie; Brewfather stelt niet noodzakelijk alle historische versies via de API beschikbaar.

## Tests

```bash
PYTHONPATH=. pytest -p no:cacheprovider
```

De tests gebruiken een in-memory SQLite-database. Productie en lokale ontwikkeling gebruiken PostgreSQL.

## Configuratie

- `DATABASE_URL`: databaseverbinding.
- `MISTRAL_API_KEY`: optionele API-sleutel voor Mistral OCR en gestructureerde extractie; nooit in de repository of templates zetten.
- `MISTRAL_OCR_MODEL`: optioneel, standaard `mistral-ocr-latest`.
- `MISTRAL_CHAT_MODEL`: optioneel, standaard `mistral-small-latest`.
- `fermenter.overfill_percent`: maximale overfill buiten de nominale gistvatcapaciteit, standaard `20`; centraal beheerd via Settings/API.
- `headspace_percent` per gistvat: informatieve headspace, standaard `30`.

Tariefversies, Plato-categorieën en verpakkingsregels worden via de API of het configuratiescherm beheerd. De brouwaangifte-PDF is een concept gebaseerd op de FOD-documentatie; controleer het actuele officiële formulier en de bevoegde dienst vóór indiening. Controleer actuele Belgische accijns- en verpakkingsregels vóór productiegebruik; deze applicatie vervangt geen juridisch of fiscaal advies.

## Kernroutes

- `POST /api/v1/beers` — biernaam; de oude route `/api/v1/beer-types` blijft beschikbaar.
- `POST /api/v1/basislijst-versions` — gebruikt `beer_id`; oude payloads met `beer_type_id` worden nog geaccepteerd.
- `POST /api/v1/batches` — direct in productie;
- `POST /api/v1/batches/plan` — alleen inplannen;
- `POST /api/v1/batches/{id}/start` — geplande batch starten;
- `POST /api/v1/customs-offices` — douanekantoor toevoegen of bijwerken;
- `GET /api/v1/reports/brouwaangifte/{beer_id}/pdf` — brouwaangifte-PDF;
- `POST /api/v1/batches/{id}/transfers`
- `POST /api/v1/finished-good-lots`
- `POST /api/v1/releases`
- `POST /api/v1/excise-declarations:calculate`
- `GET /api/v1/ingredient-lots/{id}/trace`
- `GET /api/v1/finished-good-lots/{id}/trace`
- `GET /api/v1/reports/werkregister`
- `GET /api/v1/reports/ac4/{id}`
- `GET|PUT /api/v1/settings/fermenter-overfill`
