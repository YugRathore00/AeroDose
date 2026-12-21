# AeroDose Backend

Python + FastAPI backend for AeroDose. It proxies and normalizes live **OpenAQ API v3** PM2.5 measurements, caches curated **Smog Olympics** city snapshots in SQLite, and serves nearest-grid-cell **Copernicus CAMS Global** modelled PM2.5 estimates from locally ingested NetCDF files.

API keys and credentials remain exclusively on the backend.

## Setup (Windows PowerShell)

All commands below assume you start from the **repository root**, unless stated otherwise.

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `backend/.env` and set `OPENAQ_API_KEY`. Never commit `.env`.

If you also want to run offline CAMS Global ingestion (`scripts/ingest_cams.py`), install the optional worker dependencies (run from `backend/` with the virtual environment activated):

```powershell
pip install -r requirements-cams.txt
```

## Run FastAPI

From the `backend/` directory:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```

## Environment Variables

See `.env.example` for the full list. Key variables include:

- `OPENAQ_API_KEY` — OpenAQ API v3 key (required for live measured endpoints).
- `OPENAQ_BASE_URL` — Defaults to `https://api.openaq.org/v3`.
- `OPENAQ_TIMEOUT_SECONDS` — Upstream request timeout (default `10.0`).
- `OPENAQ_LOCAL_CACHE_SECONDS` — In-memory TTL cache for `/api/air-quality/local` (default `300`, `0` disables).
- `OPENAQ_TRENDS_CACHE_SECONDS` — In-memory TTL cache for `/api/air-quality/trends` (default `600`, `0` disables).
- `OPENAQ_CACHE_MAX_ENTRIES` — Max entries per in-memory cache (default `500`).
- `STALE_THRESHOLD_MINUTES` — AeroDose freshness rule for OpenAQ readings (default `180`).
- `CORS_ORIGINS` — Comma-separated allowed browser origins (default `http://localhost:5173,http://127.0.0.1:5173`).
- `LEADERBOARD_DB_PATH` — SQLite path for Smog Olympics cache (default `app/data/aerodose.db`).
- `CAMS_DATA_DIR` — Directory for immutable NetCDF forecast files (default `app/data/cams`).
- `CAMS_DB_PATH` — Separate SQLite path for CAMS metadata (default `app/data/cams_meta.db`).
- `CAMS_LEAD_HOURS_MAX` — Max forecast lead hours ingested (default `24`).
- `CAMS_PUBLICATION_DELAY_HOURS` — Availability buffer for `--auto-latest` cycle selection (default `12`).
- `CAMS_RETENTION_DAYS` — Retention window for older ready CAMS cycles (default `7`).
- `CAMS_STALE_HOURS` — Age threshold before a CAMS cycle is reported `stale` (default `36`).

CAMS ingestion authenticates with the Copernicus Atmosphere Data Store (ADS) using the first available option below (implemented in `app/services/cams_ingestion.py`):

1. **Environment variables:** `CDSAPI_KEY`, or `ADS_API_KEY` if `CDSAPI_KEY` is unset. When either key is provided, `CDSAPI_URL` is used as the endpoint (defaulting to `https://ads.atmosphere.copernicus.eu/api`).
2. **Explicit credentials file:** `CDSAPI_RC` pointing to a readable `.cdsapirc`-format file (when neither key env var is set, or checked first by preflight validation—if `CDSAPI_RC` is set to a missing path, ingestion fails explicitly).
3. **Default credentials file:** `~/.cdsapirc` when no env key or `CDSAPI_RC` path is provided.

`debug=True` is never enabled on the `cdsapi` client so credentials are not logged. Never commit or log API keys or tokens.

## Endpoints

### `GET /api/health`
Liveness check. Returns `status` (`"ok"`), `service`, `openaq_key_configured` (boolean only, never the key), and `stale_threshold_minutes`.

### `GET /api/health/ready`
Readiness check that separates API/database health from CAMS forecast availability. Reports `status` (`"ok"` or `"degraded"`), `leaderboard_db` status, `cams_meta_db` status, and `cams` availability (`"ready"`, `"stale"`, `"missing"`, or `"error"`) plus last ingestion status. Never makes upstream OpenAQ or ADS calls, and never exposes paths or secrets. Missing or stale CAMS data does not mark the API unhealthy.

### `GET /api/air-quality/local`
Discovers nearby OpenAQ v3 PM2.5 monitoring stations and returns the latest measurement. Results are cached in memory per rounded coordinates and radius (`AsyncTTLCache`); upstream errors are never cached.

Query parameters:
- `lat` (required, float, `-90` to `90`)
- `lon` (required, float, `-180` to `180`)
- `radius` (optional, int, `1` to `25000`, default `10000` meters)

Response: `LocalAirQualityResponse` with `status` (`"current"`, `"stale"`, or `"unavailable"`), `stale_threshold_minutes`, optional `message`, `station` metadata (`id`, `name`, `locality`, `country`, coordinates, `distance_meters`, `pm25_sensor_id`), and `measurement` (`value`, `unit`, UTC/local timestamps, `age_minutes`).

### `GET /api/air-quality/trends`
Returns historical PM2.5 time-series data for a specific OpenAQ sensor. Results are cached in memory.

Query parameters:
- `sensor_id` (required, int `> 0`)
- `period` (optional, `"24h"`, `"7d"`, or `"30d"`, default `"24h"` — hourly for `24h`/`7d`, daily for `30d`)

Response: `AirQualityTrendsResponse` with `status` (`"available"` or `"unavailable"`), `granularity`, `unit`, time window bounds, `expected_points`, `observed_points`, `coverage_percent`, `is_incomplete`, and `points`.

### `GET /api/leaderboard/smog-olympics`
Reads exclusively from the local SQLite leaderboard cache. Never triggers live OpenAQ API calls.

Response: `SmogOlympicsResponse` containing:
- `metadata` (scope note, cache vs measurement freshness, refresh timestamps, counts)
- `ranked_cities` (`HIGH` confidence: at least 2 fresh contributing stations, ordered by median PM2.5 descending)
- `limited_cities` (`LIMITED` confidence: exactly 1 fresh station, kept separate from the main ranking)
- `unavailable_cities` (`UNAVAILABLE`: excluded from ranking with reason)

### `GET /api/air-quality/modelled`
Reads the nearest grid-cell PM2.5 estimate from locally stored Copernicus CAMS Global NetCDF forecast files (`data_type: "modelled"`). Never calls OpenAQ or Copernicus ADS.

Query parameters:
- `lat` (required, float, `-90` to `90`)
- `lon` (required, float, `-180` to `180`)
- `target_time_utc` (optional, ISO-8601 UTC string; defaults to current UTC time)

Response: `ModelledAirQualityResponse` with `status` (`"current"`, `"stale"`, or `"unavailable"`), `requested_location`, `grid_cell` (`0.4°` / ~44 km resolution, distance to cell center), `pm25` (converted from `kg m**-3` to `µg/m³` with raw value preserved), `forecast` (`reference_time_utc`, `valid_time_utc`, `lead_time_hours`), `freshness`, `attribution`, and `limitations`. Returns HTTP `422` for invalid `target_time_utc`.

## CAMS Ingestion CLI

To ingest a forecast cycle manually (requires `requirements-cams.txt` and ADS credentials). Run from the `backend/` directory:

```powershell
.\.venv\Scripts\python.exe scripts/ingest_cams.py --auto-latest
```

## Running Tests

From the `backend/` directory:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

Tests run offline using mocks/temporary SQLite databases and do not require OpenAQ or ADS credentials. On Windows without Developer Mode / elevated symlink privileges, 1 symlink-escape test in `test_cams_storage.py` is skipped.
