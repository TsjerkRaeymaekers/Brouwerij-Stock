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

De UI bevat schermen voor batches, grondstoffen en lots, gistvaten en WIP, eindproducten en AC4, rapporten, traceerbaarheid, leveringen en wettelijke configuratie. Het dashboard linkt voor Mistral PAYG-usage en -budgetlimiet naar Mistral Admin Panel; budgetwaarden worden niet in de repository of database gekopieerd. De linker sidebar volgt de workflow van ontvangst tot rapportage en biedt gefocuste secties voor formulieren en overzichten. Bestaande URLs zonder `section`-parameter blijven compatibel werken.

- `/incoming`: upload leveringsbonnen, facturen en foto's voor optionele Mistral OCR-extractie, of importeer CSV/XLSX. Geëxtraheerde regels worden eerst getoond ter controle voordat receipts en voorraadbewegingen worden aangemaakt.
- `/inventory`: canonieke grondstoffiches met aliassen per leverancier. Het overzicht **Alle items en aliasvoorstellen** toont alle canonieke items, bestaande aliassen en het AI-aliasformulier. De ficheslijst heeft een zoekveld en paginering (20 rijen per pagina); naam, categorie, eenheid, minimale voorraad en vergistbaarheid kunnen inline worden aangepast. Op smallere schermen worden de rijen als kaarten weergegeven zodat alle details zichtbaar blijven. De eenheid kan niet worden gewijzigd zolang er lots voor de grondstof bestaan. Imports gebruiken exacte canonieke namen en aliassen voordat nieuwe grondstoffen worden aangemaakt. AI doet alleen voorstellen; een alias wordt pas opgeslagen na jouw bevestiging.
- `/basislijsten`: beheer biernamen, basislijstversies en receptuurregels per hectoliter. Meerdere grondstoffen kunnen in één tabel worden opgeslagen. Bij een nieuwe actieve of goedgekeurde versie wordt de vorige actieve versie van dezelfde biernaam automatisch inactief. Bestaande versies, inclusief geïmporteerde conceptversies, kunnen via het statusformulier worden gewijzigd. Receptuurrijen kunnen dynamisch worden toegevoegd en de grondstoffendropdown toont bij zoeken maximaal vijf resultaten. Brewfather PDF's kunnen via drag-and-drop worden geüpload; na Mistral-extractie volgt een controlepagina voordat het recept wordt geïmporteerd. Grondstoffen hebben een vlag `fermentable`: de volledige basislijst toont alle ingrediënten, terwijl accijnsrapporten alleen vergistbare grondstoffen tonen. De vlag kan via de grondstoffiches worden aangepast.
- `/batches`: toekomstige batches inplannen met biernaam. Je selecteert geen basislijstversie: bij het aanmaken wordt automatisch de enige actieve of goedgekeurde versie van dat bier gebruikt. Er mag maar één zo'n versie per bier zijn; bij het aanmaken van een nieuwe actieve of goedgekeurde basislijst wordt de vorige automatisch inactief. Bij een ingevulde startdatum/-tijd worden wort (+1 uur) en het einde van het brouwsel (+8 uur) automatisch voorgesteld; handmatig aangepaste tijden blijven behouden. Inplannen maakt geen voorraadbewegingen of gistvatvullingen; via **Brouwen en controleren** worden die pas na bevestiging aangemaakt.
- `/reports/brouwaangifte`: overzicht van alle toekomstige planning en download van een brouwaangifte-PDF per biernaam. De PDF bevat brouwerij-, entrepot- en douanekantorgegevens, basislijst en geplande batches. Vanuit de planning kun je op **Brouwen** klikken: het werkelijk volume, gistvat en FIFO-lottoewijzing worden eerst gecontroleerd en pas daarna wordt de productie en stockafschrijvingen geregistreerd. Planning vereist geen harde drie-daagsdeadline; een gistvat kan ook pas op de brouwdag worden gekozen. Post-fermentatie-ingrediënten worden niet bij het brouwen maar bij het bottelen afgeschreven.
- `/fermenters`: grafisch tankoverzicht met per tank alleen een standaard gegenereerde CCT-tank-SVG waarin volume, batch, CIP/desinfectie en verliesinformatie binnenin de tank staan, met transfer- en bottelacties en gemiddeld verlies per tank. Het tankoverzicht gebruikt de volledige breedte en een responsief raster dat de beschikbare ruimte vult, met minder kolommen op smaller schermen en één kolom op mobiel. Per tank staan biernaam, batchnummer, volume, CIP/desinfectie en verlies binnenin de afbeelding. Transfers en bottelen vragen of er bier achterblijft of de tank leeg wordt. Verlies kan handmatig of uit een gemeten restvolume worden berekend en krijgt een traceerbare WIP-voorraadbeweging.
- `/finished-goods?section=lots`: bottelen met **Fles 33cl**, **Fles 75cl**, **Vat 20l** of **Vat 30l**, met een aparte keuze voor hergisting (ook op vat). Bij flessen worden fles en kroonkurk afgeschreven; vaten verbruiken geen verpakking. Bij hergisting worden suiker en bottelgist afgeschreven met voorstel **8 g/l** en **25 g/500 l**, beide aanpasbaar. Specifieke lots kunnen worden geselecteerd of automatisch FIFO worden gebruikt; optionele aroma’s worden eveneens uit stock afgeschreven.
- `/finished-goods?section=entrepot`: bulkbier naar een entrepotlocatie registreren. Verpakte en bulkuitslag vanuit de entrepot maken een AC4-aangifte in liters; bulk heeft geen verpakkingsheffing.
- `/reports/verliezen`: overzicht van WIP-verliezen en autoriteitsmeldingen.
- `/configuration`: eenmalig brouwerij-, belastingentrepot- en douanekantorgegevens instellen, naast tarieven en verpakkingsregels. Hier kun je ook Brewfather- en Mistral-credentials opslaan; API-sleutels worden versleuteld opgeslagen en niet in de pagina getoond.
- `/reports/all`: geconsolideerde, printbare accijnsrapporten voor brouwersgegevens, basislijsten, brouwaangifte, voorraadfiches, werkregister, verliezen en AC4. Werkregister en voorraadfiches tonen itemnamen পাশাপাশি lot-, batch- en biergegevens. De grondstoffiche toont de actuele hoeveelheid, delivery-note- of factuurnummer en een PDF-link wanneer het brondocument beschikbaar is. Alleen vergistbare grondstoffen worden in de accijnsvoorraad en -bewegingen getoond; eindproducten blijven opgenomen.
- `/reports/basis-lijsten/pdf`: download een geconsolideerd PDF-rapport met alle basislijstversies, hun statussen en geldigheidsperioden, en de vergistbare grondstoffen per hectoliter. Bestaande dubbele actieve versies kun je bovenaan `/basislijsten` expliciet herstellen door één versie te kiezen; de andere worden inactief.

Mistral API-sleutels maak je in [Mistral Studio → API keys](https://console.mistral.ai/api-keys).

CSV/XLSX-import vereist de kolommen `ingredient`, `unit`, `lot_code` en `quantity`. Optionele kolommen zijn `category`, `expiry_date`, `supplier`, `delivery_note` en `received_at`; een voorbeeld is beschikbaar via `/incoming/template.csv`.

## Brewfather API

Maak in Brewfather via **Settings → API keys** een key met alleen `recipes.read`, stel `APP_SECRET_KEY` in op een geldige Fernet-sleutel en vul je UserID en key in via **Configuratie**. De API key wordt versleuteld opgeslagen en oude plaintext-sleutels worden niet meer gebruikt. De gevoelige Brewfather-routes zijn loopback-only en formulieren gebruiken CSRF-controle.

Bij **Configuratie** kun je de Brewfather-mapselectie op **Masters** zetten. De API heeft geen aparte mappenendpoint; de applicatie filtert daarom het `path`-veld van de recepten. Alleen **Masters** en de submappen daarvan worden getoond, geïmporteerd en gecontroleerd. Recepten in **Default** of andere mappen blijven buiten beschouwing, ook als je een recept-ID handmatig invult.

Bij API-import is de Brewfather-categorie `fermentables` leidend voor vergistbaarheid, tenzij `notFermentable` expliciet is gezet. Zo blijven moutnamen zoals Pilsen MD en Melanoin correct, ook bij een specifieke `grainCategory`; een bestaande grondstoffiche die ten onrechte niet-fermenteerbaar is, wordt bij zo'n import gecorrigeerd.

Open daarna **Basislijsten → Recepten selecteren en importeren**. Je selecteert zelf de recepten, bekijkt de ingrediëntdetails en kiest de status van de nieuwe basislijstversies. Een selectie wordt als één transactie geïmporteerd: bij een fout wordt niets gedeeltelijk opgeslagen. Ontbrekende ingrediënthoeveelheden worden als reviewwaarschuwing gemarkeerd in plaats van stilzwijgend genegeerd.

De Brewfather-pagina controleert bij het openen read-only automatisch de beschikbare API-gegevens en toont nieuwe waarschuwingen direct; via **Controleer nieuwe versies en afwijkingen** wordt de controle persistent gemaakt en handmatig herhaald. Geïmporteerde recepten worden op bron-ID vergeleken. Bestaande PDF- of handmatige basislijsten worden alleen meegenomen bij een unieke biernaam-match. Waarschuwingen verschijnen bij een andere versie, gewijzigde receptinhoud, lokale afwijkingen of een niet meer teruggevonden recept. Er is geen achtergrond-synchronisatie; Brewfather stelt niet noodzakelijk alle historische versies via de API beschikbaar.

## Tests

```bash
PYTHONPATH=. pytest -p no:cacheprovider
```

De tests gebruiken een in-memory SQLite-database. Productie en lokale ontwikkeling gebruiken PostgreSQL.

## Configuratie

- `DATABASE_URL`: databaseverbinding.
- `APP_SECRET_KEY`: geldige Fernet-sleutel voor versleutelde Brewfather- en Mistral-credentials; verplicht zodra je een API-sleutel via Instellingen opslaat.
- `MISTRAL_API_KEY`: optionele API-sleutel voor Mistral OCR en gestructureerde extractie; nooit in de repository of templates zetten. Je kunt de sleutel ook via `/configuration?section=integrations` versleuteld opslaan. Daarvoor is een geldige `APP_SECRET_KEY` nodig. Een via Instellingen opgeslagen sleutel heeft voorrang op deze environmentvariabele.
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
