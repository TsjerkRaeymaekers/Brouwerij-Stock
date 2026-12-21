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

## Tests

```bash
PYTHONPATH=. pytest -p no:cacheprovider
```

De tests gebruiken een in-memory SQLite-database. Productie en lokale ontwikkeling gebruiken PostgreSQL.

## Configuratie

- `DATABASE_URL`: databaseverbinding.
- `fermenter.overfill_percent`: maximale overfill buiten de nominale gistvatcapaciteit, standaard `20`.
- `headspace_percent` per gistvat: informatieve headspace, standaard `30`.

Tariefversies, Plato-categorieën en verpakkingsregels worden via de API of het configuratiescherm beheerd. Controleer actuele Belgische accijns- en verpakkingsregels vóór productiegebruik; deze applicatie vervangt geen juridisch of fiscaal advies.

## Kernroutes

- `POST /api/v1/batches`
- `POST /api/v1/batches/{id}/transfers`
- `POST /api/v1/finished-good-lots`
- `POST /api/v1/releases`
- `POST /api/v1/excise-declarations:calculate`
- `GET /api/v1/ingredient-lots/{id}/trace`
- `GET /api/v1/finished-good-lots/{id}/trace`
- `GET /api/v1/reports/werkregister`
- `GET /api/v1/reports/ac4/{id}`
- `GET|PUT /api/v1/settings/fermenter-overfill`
