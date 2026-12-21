# AeroDose

AeroDose is a location-based web application for global PM2.5 air-quality monitoring and transparent inhaled-exposure education. It presents live ground-station measurements from OpenAQ alongside optional modelled regional estimates from Copernicus CAMS Global—keeping the two data types visibly separate so users can understand both what is measured on the ground and what is modelled by atmospheric forecasts.

## Features

### Implemented
- **Automatic GPS location detection & manual search** — Detects browser coordinates (with permission) or lets users search cities/regions via OpenStreetMap-based Photon geocoding.
- **Measured local PM2.5 (OpenAQ v3)** — Discovers nearby monitoring stations and reports the latest PM2.5 concentration, station metadata, distance from the requested location, measurement timestamp, and freshness status (`current`, `stale`, or `unavailable`).
- **Historical air-quality trends** — Displays hourly (`24h`, `7d`) and daily (`30d`) historical PM2.5 measurements for the selected OpenAQ sensor, including interval coverage information.
- **Smog Olympics leaderboard** — Reads a cached SQLite snapshot of curated, regulatory-monitored cities ranked by median PM2.5 concentration. Separates `HIGH`-confidence cities (≥2 fresh stations) from `LIMITED`-coverage cities (1 fresh station) and `UNAVAILABLE` cities.
- **Modelled regional PM2.5 (Copernicus CAMS Global)** — Queries locally ingested CAMS Global forecast NetCDF grids for the nearest grid cell, displaying forecast reference/valid timestamps, lead time, spatial resolution (`0.4°` / ~44 km), freshness, and required Copernicus attribution.
- **Exposure estimator preview** — Presents the transparent inhaled-mass formula (`D = C × V̇E × t`) with an illustrative demo example and scientific disclaimer.

### Planned / Not Yet Interactive
- Interactive user-configurable inputs for the personal inhaled-dose calculator (`Your Exposure`).
- Automated cloud-scheduled CAMS forecast ingestion and persistent production model storage.
- Expanded educational content inside the `Learn` section.

## Scientific Transparency

AeroDose distinguishes between **measured** and **modelled** data at every layer:

- **OpenAQ ground-monitoring measurements** come from physical monitoring stations. They reflect localized conditions near the station sensor, which may be several kilometers from the user's coordinates.
- **Copernicus CAMS Global estimates** come from a gridded numerical atmospheric composition forecast (~44 km resolution). They represent broad regional averages rather than street-level readings.
- **Independent by design:** AeroDose never blends, averages, or silently substitutes CAMS estimates for OpenAQ measurements (or vice versa). Each source has its own API endpoint, loading state, error handling, and dashboard card.

Key scientific safeguards:
- **PM2.5 is not AQI:** AeroDose reports raw PM2.5 mass concentration (`µg/m³`) rather than converting instantaneous readings into an AQI value without specifying an appropriate averaging standard.
- **Inhaled mass is not deposited lung mass:** In the formula `D = C × V̇E × t` (concentration × minute ventilation × duration), `D` estimates particulate mass *inhaled*, not the fraction deposited or retained in the lungs.
- **No medical advice:** AeroDose does not provide medical diagnoses or health risk predictions.
- **Explicit freshness & availability:** Measurements older than the configurable `STALE_THRESHOLD_MINUTES` (default: `180` minutes, an AeroDose application rule) are labelled `stale`. Missing or unavailable data is never replaced with fabricated or demo readings.

## Technology Stack

- **Frontend:** React 19, Vite 8, plain CSS, Oxlint
- **Backend:** Python 3.13, FastAPI, Uvicorn, HTTPX, `python-dotenv`, `h5py`
- **Storage:** SQLite (cached leaderboard and CAMS metadata) + local NetCDF (`.nc`) forecast files
- **Offline Ingestion Worker:** `cdsapi`, `xarray`, `h5netcdf`, `h5py`, `numpy`
- **Containers:** Docker, Docker Compose, Nginx (reverse proxy, static serving, rate limiting, security headers)
- **External Data Sources:** OpenAQ API v3, Copernicus Atmosphere Data Store (CAMS Global `cams-global-atmospheric-composition-forecasts`, CC-BY-4.0), Photon / OpenStreetMap geocoding (`© OpenStreetMap contributors`)

## Architecture

```text
Browser (React + Vite)
  │
  ├─► Photon Geocoding API (city/location autocomplete)
  │
  └─► FastAPI Backend (proxied via Vite in dev, Nginx in Docker)
        ├── /api/air-quality/local     ──► OpenAQ API v3 (TTL cached)
        ├── /api/air-quality/trends    ──► OpenAQ API v3 (TTL cached)
        ├── /api/leaderboard/smog-olympics ──► SQLite cache (no live OpenAQ calls)
        ├── /api/air-quality/modelled  ──► CAMS metadata SQLite + NetCDF files
        ├── /api/health                ──► Liveness check
        └── /api/health/ready          ──► Readiness check (DBs + CAMS status)

CAMS Ingestion Worker (separate container / CLI: backend/scripts/ingest_cams.py)
  └── Copernicus ADS API ──► validated NetCDF (.nc) files + cams_meta.db
```

API keys stay strictly on the backend and are never sent to the browser.

## Local Setup (Windows PowerShell)

### Prerequisites
- Python 3.11+ (Docker images use Python 3.13)
- Node.js 20+ (Docker image uses Node 22)
- An [OpenAQ API v3 key](https://explore.openaq.org/)
- Optional: A [Copernicus ADS](https://ads.atmosphere.copernicus.eu/) account and personal access token if you want to run CAMS Global ingestion locally.

### 1. Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Open `backend/.env` and set `OPENAQ_API_KEY`. Never commit `.env`.

Start the API server:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

See [backend/README.md](backend/README.md) for endpoint details, CAMS ingestion, and tests.

### 2. Frontend

In a second terminal:

```powershell
cd frontend
npm ci
npm run dev
```

Vite runs at `http://localhost:5173` and proxies `/api` requests to `http://127.0.0.1:8000`. See [frontend/README.md](frontend/README.md) for configuration, lint, and build commands.

### 3. Docker Compose

```powershell
Copy-Item .env.docker.example .env.docker
```

Populate `OPENAQ_API_KEY` inside `.env.docker` (and optionally `CDSAPI_KEY` if running the CAMS worker). Then start the frontend and backend:

```powershell
docker compose --env-file .env.docker up --build
```

The application is served via Nginx on `http://localhost:8080`, while the FastAPI backend remains internal on port `8000`. Persistent SQLite databases and CAMS files are stored in the `aerodose-data` named Docker volume mounted at `/data`.

To run the optional CAMS ingestion worker profile manually (requires valid `CDSAPI_KEY`):

```powershell
docker compose --env-file .env.docker --profile worker run --rm cams-worker
```

## Running Tests & Checks

```powershell
# Backend tests (from backend/)
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"

# Frontend lint & production build (from frontend/)
npm run lint
npm run build
```

## Limitations

- **Uneven monitoring coverage:** Many regions have no nearby physical OpenAQ station. AeroDose reports `unavailable` rather than inventing measurements.
- **Modelled spatial resolution:** CAMS Global operates on a `0.4°` (~44 km) grid and cannot capture hyperlocal street-level or indoor pollution spikes.
- **Forecast availability & latency:** CAMS Global forecasts are published twice daily (`00:00` and `12:00` UTC) with publication delays. AeroDose currently supports local CAMS ingestion only; automated cloud-scheduled ingestion and persistent production model storage are not yet implemented. As a result, modelled data availability in any deployment depends on whether forecast files have actually been ingested and stored—when none are present, `/api/air-quality/modelled` honestly returns an `unavailable` status.
- **Leaderboard scope:** Smog Olympics tracks a curated set of verified cities with regulatory monitors—it is not a comprehensive ranking of every city worldwide.
- **Free-hosting trade-offs:** Stateless free-tier deployments can serve OpenAQ local air-quality and trends routes without persistent storage, whereas Smog Olympics snapshots and CAMS NetCDF files require durable storage and scheduled workers.
