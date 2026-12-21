"""SQLite database initialization and persistence for AeroDose Smog Olympics."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator

DATA_DIR = Path(__file__).resolve().parent / "data"
VERIFIED_CITIES_PATH = DATA_DIR / "verified_cities.json"


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cities (
    city_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    country TEXT NOT NULL,
    region TEXT NOT NULL DEFAULT '',
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    radius_meters INTEGER NOT NULL CHECK (radius_meters > 0),
    confidence_category TEXT NOT NULL CHECK (confidence_category IN ('HIGH', 'LIMITED', 'UNAVAILABLE')),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    UNIQUE(name, country)
);

CREATE TABLE IF NOT EXISTS stations (
    location_id INTEGER PRIMARY KEY,
    city_id INTEGER NOT NULL REFERENCES cities(city_id) ON DELETE CASCADE,
    station_name TEXT NOT NULL,
    latitude REAL,
    longitude REAL,
    distance_meters REAL,
    pm25_sensor_id INTEGER NOT NULL,
    unit TEXT,
    is_regulatory_monitor INTEGER NOT NULL DEFAULT 1 CHECK (is_regulatory_monitor IN (0, 1)),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1))
);

CREATE INDEX IF NOT EXISTS idx_stations_city_enabled
    ON stations(city_id, enabled);

CREATE TABLE IF NOT EXISTS station_readings (
    reading_id INTEGER PRIMARY KEY AUTOINCREMENT,
    sensor_id INTEGER NOT NULL,
    location_id INTEGER NOT NULL REFERENCES stations(location_id) ON DELETE CASCADE,
    value REAL NOT NULL CHECK (value >= 0),
    unit TEXT NOT NULL DEFAULT 'µg/m³',
    measured_at_utc TEXT NOT NULL,
    fetched_at_utc TEXT NOT NULL,
    UNIQUE(location_id, sensor_id, measured_at_utc)
);

CREATE INDEX IF NOT EXISTS idx_station_readings_loc_measured
    ON station_readings(location_id, measured_at_utc DESC);

CREATE INDEX IF NOT EXISTS idx_station_readings_fetched
    ON station_readings(fetched_at_utc);

CREATE TABLE IF NOT EXISTS city_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    city_id INTEGER NOT NULL REFERENCES cities(city_id) ON DELETE CASCADE,
    median_pm25 REAL,
    station_count INTEGER NOT NULL CHECK (station_count >= 0),
    selected_station_count INTEGER NOT NULL DEFAULT 0 CHECK (selected_station_count >= 0),
    contributing_station_count INTEGER NOT NULL DEFAULT 0 CHECK (contributing_station_count >= 0),
    latest_measured_at_utc TEXT,
    calculated_at_utc TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('HIGH', 'LIMITED', 'UNAVAILABLE')),
    confidence_category TEXT NOT NULL CHECK (confidence_category IN ('HIGH', 'LIMITED', 'UNAVAILABLE')),
    error_note TEXT
);

CREATE INDEX IF NOT EXISTS idx_city_snapshots_city_calc
    ON city_snapshots(city_id, calculated_at_utc DESC, snapshot_id DESC);

CREATE TABLE IF NOT EXISTS refresh_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at_utc TEXT NOT NULL,
    completed_at_utc TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'partial', 'failed')),
    requests_made INTEGER NOT NULL DEFAULT 0,
    cities_updated INTEGER NOT NULL DEFAULT 0,
    error_message TEXT
);
"""


def classify_confidence(station_count: int) -> str:
    """Assign HIGH, LIMITED, or UNAVAILABLE based on eligible station count."""
    if station_count >= 2:
        return "HIGH"
    if station_count == 1:
        return "LIMITED"
    return "UNAVAILABLE"


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _apply_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    _ensure_column(conn, "stations", "unit", "TEXT")
    _ensure_column(
        conn,
        "city_snapshots",
        "selected_station_count",
        "INTEGER NOT NULL DEFAULT 0 CHECK (selected_station_count >= 0)",
    )
    _ensure_column(
        conn,
        "city_snapshots",
        "contributing_station_count",
        "INTEGER NOT NULL DEFAULT 0 CHECK (contributing_station_count >= 0)",
    )


@contextmanager
def get_connection(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with foreign keys enabled."""
    db_str = str(db_path)
    if db_str != ":memory:":
        Path(db_str).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_str)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        if db_str != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | str) -> None:
    """Initialize all SQLite tables and indexes idempotently."""
    with get_connection(db_path) as conn:
        _apply_schema(conn)


def seed_verified_cities(
    db_path: Path | str,
    registry_path: Path = VERIFIED_CITIES_PATH,
    max_stations_per_city: int = 5,
) -> dict[str, int]:
    """Load verified cities and stations into SQLite idempotently.

    Up to max_stations_per_city nearest regulatory stations per city are marked enabled=1;
    remaining verified stations are stored with enabled=0 to keep OpenAQ requests bounded.
    """
    payload = json.loads(Path(registry_path).read_text(encoding="utf-8"))
    cities = payload.get("cities") or []
    default_radius = int(payload.get("search_radius_meters", 25000))

    cities_upserted = 0
    stations_upserted = 0
    stations_enabled = 0

    with get_connection(db_path) as conn:
        _apply_schema(conn)

        for city in cities:
            stations = sorted(
                city.get("stations") or [],
                key=lambda s: (
                    s.get("distance_meters") is None,
                    float(s.get("distance_meters") or 0.0),
                    int(s["location_id"]),
                ),
            )
            enabled_station_count = min(len(stations), max(1, max_stations_per_city))
            confidence = classify_confidence(enabled_station_count)
            coords = city.get("coordinates") or {}

            conn.execute(
                """
                INSERT INTO cities (
                    name, country, region, latitude, longitude, radius_meters,
                    confidence_category, enabled
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(name, country) DO UPDATE SET
                    region = excluded.region,
                    latitude = excluded.latitude,
                    longitude = excluded.longitude,
                    radius_meters = excluded.radius_meters,
                    enabled = 1
                """,
                (
                    city["city"],
                    city["country"],
                    city.get("region", ""),
                    float(coords["latitude"]),
                    float(coords["longitude"]),
                    int(city.get("search_radius_meters", default_radius)),
                    confidence,
                ),
            )
            row = conn.execute(
                "SELECT city_id FROM cities WHERE name = ? AND country = ?",
                (city["city"], city["country"]),
            ).fetchone()
            city_id = int(row["city_id"])
            cities_upserted += 1

            for idx, station in enumerate(stations):
                is_enabled = 1 if idx < max(1, max_stations_per_city) else 0
                raw_unit = station.get("unit")
                station_unit = (
                    raw_unit.strip() if isinstance(raw_unit, str) and raw_unit.strip() else None
                )
                conn.execute(
                    """
                    INSERT INTO stations (
                        location_id, city_id, station_name, latitude, longitude,
                        distance_meters, pm25_sensor_id, unit, is_regulatory_monitor, enabled
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    ON CONFLICT(location_id) DO UPDATE SET
                        city_id = excluded.city_id,
                        station_name = excluded.station_name,
                        latitude = excluded.latitude,
                        longitude = excluded.longitude,
                        distance_meters = excluded.distance_meters,
                        pm25_sensor_id = excluded.pm25_sensor_id,
                        unit = excluded.unit,
                        is_regulatory_monitor = 1,
                        enabled = excluded.enabled
                    """,
                    (
                        int(station["location_id"]),
                        city_id,
                        station["name"],
                        station.get("latitude"),
                        station.get("longitude"),
                        station.get("distance_meters"),
                        int(station["pm25_sensor_id"]),
                        station_unit,
                        is_enabled,
                    ),
                )
                stations_upserted += 1
                stations_enabled += is_enabled

    return {
        "cities_upserted": cities_upserted,
        "stations_upserted": stations_upserted,
        "stations_enabled": stations_enabled,
    }


def list_enabled_cities_with_stations(db_path: Path | str) -> list[dict[str, Any]]:
    """Return all enabled cities paired with their enabled regulatory PM2.5 stations."""
    with get_connection(db_path) as conn:
        city_rows = conn.execute(
            """
            SELECT city_id, name, country, region, latitude, longitude,
                   radius_meters, confidence_category
            FROM cities
            WHERE enabled = 1
            ORDER BY city_id ASC
            """
        ).fetchall()

        results: list[dict[str, Any]] = []
        for city_row in city_rows:
            station_rows = conn.execute(
                """
                SELECT location_id, station_name, latitude, longitude,
                       distance_meters, pm25_sensor_id, unit, is_regulatory_monitor
                FROM stations
                WHERE city_id = ? AND enabled = 1 AND is_regulatory_monitor = 1
                ORDER BY
                    CASE WHEN distance_meters IS NULL THEN 1 ELSE 0 END,
                    distance_meters ASC,
                    location_id ASC
                """,
                (city_row["city_id"],),
            ).fetchall()

            results.append(
                {
                    **dict(city_row),
                    "stations": [dict(st) for st in station_rows],
                }
            )
        return results


def save_station_reading(
    db_path: Path | str,
    *,
    sensor_id: int,
    location_id: int,
    value: float,
    unit: str,
    measured_at_utc: str,
    fetched_at_utc: str,
) -> bool:
    """Persist a validated station reading, ignoring exact duplicate timestamps."""
    with get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO station_readings (
                sensor_id, location_id, value, unit, measured_at_utc, fetched_at_utc
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (sensor_id, location_id, value, unit, measured_at_utc, fetched_at_utc),
        )
        return cursor.rowcount > 0


def save_city_refresh_bundle(
    db_path: Path | str,
    *,
    city_id: int,
    readings: list[dict[str, Any]],
    fetched_at_utc: str,
    median_pm25: float | None,
    selected_station_count: int,
    contributing_station_count: int,
    latest_measured_at_utc: str | None,
    calculated_at_utc: str,
    status: str,
    confidence_category: str,
    error_note: str | None = None,
) -> int:
    """Atomically store a city's station readings and city snapshot in one transaction."""
    with get_connection(db_path) as conn:
        for reading in readings:
            conn.execute(
                """
                INSERT OR IGNORE INTO station_readings (
                    sensor_id, location_id, value, unit, measured_at_utc, fetched_at_utc
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    reading["sensor_id"],
                    reading["location_id"],
                    reading["value"],
                    reading["unit"],
                    reading["measured_at_utc"],
                    fetched_at_utc,
                ),
            )

        cursor = conn.execute(
            """
            INSERT INTO city_snapshots (
                city_id, median_pm25, station_count, selected_station_count,
                contributing_station_count, latest_measured_at_utc,
                calculated_at_utc, status, confidence_category, error_note
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                city_id,
                median_pm25,
                contributing_station_count,
                selected_station_count,
                contributing_station_count,
                latest_measured_at_utc,
                calculated_at_utc,
                status,
                confidence_category,
                error_note,
            ),
        )
        conn.execute(
            "UPDATE cities SET confidence_category = ? WHERE city_id = ?",
            (confidence_category, city_id),
        )
        return int(cursor.lastrowid)


def start_refresh_run(db_path: Path | str, started_at_utc: str) -> int:
    """Mark any orphaned running jobs failed and record a new refresh run start."""
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE refresh_runs
            SET status = 'failed',
                completed_at_utc = ?,
                error_message = COALESCE(error_message, 'Interrupted before completion.')
            WHERE status = 'running'
            """,
            (started_at_utc,),
        )
        cursor = conn.execute(
            """
            INSERT INTO refresh_runs (started_at_utc, status)
            VALUES (?, 'running')
            """,
            (started_at_utc,),
        )
        return int(cursor.lastrowid)


def finish_refresh_run(
    db_path: Path | str,
    run_id: int,
    *,
    completed_at_utc: str,
    status: str,
    requests_made: int,
    cities_updated: int,
    error_message: str | None = None,
) -> None:
    """Finalize a refresh run audit record."""
    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE refresh_runs
            SET completed_at_utc = ?,
                status = ?,
                requests_made = ?,
                cities_updated = ?,
                error_message = ?
            WHERE run_id = ?
            """,
            (completed_at_utc, status, requests_made, cities_updated, error_message, run_id),
        )


def get_last_successful_refresh(db_path: Path | str) -> dict[str, Any] | None:
    """Return metadata for the most recent completed or partial refresh run."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT run_id, started_at_utc, completed_at_utc, status,
                   requests_made, cities_updated, error_message
            FROM refresh_runs
            WHERE status IN ('completed', 'partial')
            ORDER BY run_id DESC
            LIMIT 1
            """
        ).fetchone()
        return dict(row) if row else None


def get_latest_city_snapshots(db_path: Path | str) -> list[dict[str, Any]]:
    """Return the newest snapshot for each enabled city."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                c.city_id,
                c.name AS city,
                c.country,
                c.region,
                c.latitude,
                c.longitude,
                cs.snapshot_id,
                cs.median_pm25,
                cs.station_count,
                cs.selected_station_count,
                cs.contributing_station_count,
                cs.latest_measured_at_utc,
                cs.calculated_at_utc,
                cs.status,
                cs.confidence_category,
                cs.error_note,
                (
                    SELECT COUNT(*)
                    FROM stations s
                    WHERE s.city_id = c.city_id AND s.enabled = 1 AND s.is_regulatory_monitor = 1
                ) AS configured_station_count
            FROM cities c
            LEFT JOIN city_snapshots cs
                ON cs.snapshot_id = (
                    SELECT cs2.snapshot_id
                    FROM city_snapshots cs2
                    WHERE cs2.city_id = c.city_id
                    ORDER BY cs2.calculated_at_utc DESC, cs2.snapshot_id DESC
                    LIMIT 1
                )
            WHERE c.enabled = 1
            ORDER BY
                CASE WHEN cs.median_pm25 IS NULL THEN 1 ELSE 0 END,
                cs.median_pm25 DESC,
                c.name ASC
            """
        ).fetchall()
        return [dict(row) for row in rows]


def prune_old_records(
    db_path: Path | str,
    *,
    reading_retention_days: int = 7,
    snapshot_retention_days: int = 30,
    now_utc: datetime | None = None,
) -> dict[str, int]:
    """Delete expired readings, snapshots, and refresh logs while keeping each city's newest snapshot."""
    reference_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    reading_cutoff = (reference_now - timedelta(days=reading_retention_days)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    snapshot_cutoff = (reference_now - timedelta(days=snapshot_retention_days)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )

    with get_connection(db_path) as conn:
        readings_cur = conn.execute(
            "DELETE FROM station_readings WHERE measured_at_utc < ?",
            (reading_cutoff,),
        )
        snapshots_cur = conn.execute(
            """
            DELETE FROM city_snapshots
            WHERE calculated_at_utc < ?
              AND snapshot_id NOT IN (
                  SELECT MAX(snapshot_id)
                  FROM city_snapshots
                  GROUP BY city_id
              )
            """,
            (snapshot_cutoff,),
        )
        runs_cur = conn.execute(
            """
            DELETE FROM refresh_runs
            WHERE started_at_utc < ?
              AND run_id != (SELECT COALESCE(MAX(run_id), 0) FROM refresh_runs)
            """,
            (snapshot_cutoff,),
        )

    return {
        "readings_deleted": readings_cur.rowcount,
        "snapshots_deleted": snapshots_cur.rowcount,
        "runs_deleted": runs_cur.rowcount,
    }
