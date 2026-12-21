const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');

async function parseJsonSafe(response) {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

async function fetchApiJson(path, { params, signal } = {}) {
  const query = params ? `?${new URLSearchParams(params).toString()}` : '';
  const response = await fetch(`${API_BASE_URL}${path}${query}`, {
    method: 'GET',
    headers: { Accept: 'application/json' },
    signal,
  });

  const payload = await parseJsonSafe(response);
  if (!response.ok) {
    const detail =
      payload && typeof payload.detail === 'string'
        ? payload.detail
        : `Request failed with HTTP ${response.status}`;
    throw new Error(detail);
  }

  return payload;
}

/**
 * Fetch normalized local PM2.5 telemetry from the AeroDose FastAPI backend.
 * Never calls OpenAQ directly and never handles API keys on the client.
 */
export function fetchLocalAirQuality({ lat, lon, radius = 10000, signal }) {
  return fetchApiJson('/api/air-quality/local', {
    params: {
      lat: String(lat),
      lon: String(lon),
      radius: String(radius),
    },
    signal,
  });
}

/**
 * Fetch historical hourly or daily PM2.5 measurements for a specific OpenAQ sensor.
 */
export function fetchAirQualityTrends({ sensorId, period = '24h', signal }) {
  return fetchApiJson('/api/air-quality/trends', {
    params: {
      sensor_id: String(sensorId),
      period,
    },
    signal,
  });
}

/**
 * Fetch cached Smog Olympics city PM2.5 leaderboard from the AeroDose backend.
 * Reads exclusively from SQLite cache on the server and never triggers live OpenAQ calls.
 */
export function fetchSmogOlympics({ signal } = {}) {
  return fetchApiJson('/api/leaderboard/smog-olympics', { signal });
}

/**
 * Fetch nearest-grid-cell modelled PM2.5 estimate from Copernicus CAMS Global
 * via the AeroDose FastAPI backend. Never falls back to OpenAQ.
 */
export function fetchModelledAirQuality({ lat, lon, targetTimeUtc, signal }) {
  const params = {
    lat: String(lat),
    lon: String(lon),
  };
  if (targetTimeUtc) {
    params.target_time_utc = targetTimeUtc;
  }
  return fetchApiJson('/api/air-quality/modelled', {
    params,
    signal,
  });
}
