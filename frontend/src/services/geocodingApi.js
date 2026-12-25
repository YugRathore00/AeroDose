const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');

function buildUniqueParts(parts) {
  const seen = new Set();
  const output = [];

  for (const raw of parts) {
    if (typeof raw !== 'string') {
      continue;
    }
    const trimmed = raw.trim();
    if (!trimmed) {
      continue;
    }
    const key = trimmed.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      output.push(trimmed);
    }
  }

  return output;
}

function normalizePhotonFeature(feature, index) {
  const coords = feature?.geometry?.coordinates;
  const props = feature?.properties;
  if (!Array.isArray(coords) || coords.length < 2 || !props) {
    return null;
  }

  const lon = Number(coords[0]);
  const lat = Number(coords[1]);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
    return null;
  }

  const primary =
    props.name || props.city || props.locality || props.district || props.state || props.country;
  if (!primary) {
    return null;
  }

  const regionParts = buildUniqueParts([
    props.city,
    props.state || props.county,
    props.country,
  ]).filter((part) => part.toLowerCase() !== String(primary).trim().toLowerCase());

  const subtitle = regionParts.join(', ');
  const displayName = subtitle ? `${primary}, ${subtitle}` : String(primary).trim();
  const osmId = props.osm_id || index;
  const osmType = props.osm_type || 'F';

  return {
    id: `${osmType}-${osmId}-${lat.toFixed(4)}-${lon.toFixed(4)}`,
    name: String(primary).trim(),
    subtitle,
    displayName,
    lat,
    lon,
  };
}

/**
 * Forward location search via the AeroDose backend geocoding proxy.
 * Preserves Photon GeoJSON normalization without direct browser requests to Photon.
 */
export async function searchLocations({ query, limit = 6, signal }) {
  const trimmed = (query || '').trim();
  if (trimmed.length < 2) {
    return [];
  }

  const params = new URLSearchParams({
    q: trimmed,
    limit: String(limit),
    lang: 'en',
  });

  let response;
  try {
    response = await fetch(`${API_BASE_URL}/api/geocoding/search?${params.toString()}`, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      signal,
    });
  } catch (err) {
    if (err.name === 'AbortError') {
      throw err;
    }
    throw new Error('Location search is currently unavailable. Please check your connection.');
  }

  if (!response.ok) {
    if (response.status === 429 || response.status === 503) {
      throw new Error('Location search is temporarily busy. Please wait a moment and try again.');
    }
    throw new Error(`Location search failed (HTTP ${response.status}).`);
  }

  const payload = await response.json();
  const features = Array.isArray(payload?.features) ? payload.features : [];

  const deduped = [];
  const seenKeys = new Set();

  for (let i = 0; i < features.length; i += 1) {
    const normalized = normalizePhotonFeature(features[i], i);
    if (!normalized) {
      continue;
    }
    const dedupeKey = `${normalized.displayName.toLowerCase()}|${normalized.lat.toFixed(1)}|${normalized.lon.toFixed(1)}`;
    if (!seenKeys.has(dedupeKey)) {
      seenKeys.add(dedupeKey);
      deduped.push(normalized);
    }
  }

  return deduped;
}

/**
 * Best-effort reverse geocoding for GPS coordinates via the AeroDose backend proxy.
 * Returns a descriptive location name or null if unavailable.
 */
export async function reverseGeocodeLocation({ lat, lon, signal }) {
  const params = new URLSearchParams({
    lat: String(lat),
    lon: String(lon),
    lang: 'en',
  });

  try {
    const response = await fetch(`${API_BASE_URL}/api/geocoding/reverse?${params.toString()}`, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      signal,
    });
    if (!response.ok) {
      return null;
    }
    const payload = await response.json();
    const first = Array.isArray(payload?.features) ? payload.features[0] : null;
    const normalized = first ? normalizePhotonFeature(first, 0) : null;
    return normalized ? normalized.displayName : null;
  } catch (err) {
    if (err.name === 'AbortError') {
      throw err;
    }
    return null;
  }
}
