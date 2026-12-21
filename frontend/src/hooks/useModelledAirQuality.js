import { useCallback, useEffect, useState } from 'react';
import { fetchModelledAirQuality } from '../services/airQualityApi';

/**
 * Fetches modelled Copernicus CAMS Global PM2.5 estimates for the active coordinates.
 * Tracks resolvedKey and aborts superseded requests so location switches never flash
 * stale readings from a previously selected city.
 */
export function useModelledAirQuality(activeLocation) {
  const lat = activeLocation?.lat ?? null;
  const lon = activeLocation?.lon ?? null;

  const [reloadTick, setReloadTick] = useState(0);
  const requestKey = lat !== null && lon !== null ? `${lat},${lon},${reloadTick}` : null;

  const [state, setState] = useState({
    resolvedKey: null,
    data: null,
    error: null,
  });

  const reload = useCallback(() => {
    if (lat === null || lon === null) {
      return;
    }
    setReloadTick((tick) => tick + 1);
  }, [lat, lon]);

  useEffect(() => {
    if (!requestKey || lat === null || lon === null) {
      return undefined;
    }

    const controller = new AbortController();

    fetchModelledAirQuality({
      lat,
      lon,
      signal: controller.signal,
    })
      .then((data) => {
        setState({
          resolvedKey: requestKey,
          data,
          error: null,
        });
      })
      .catch((err) => {
        if (err.name === 'AbortError') {
          return;
        }
        setState({
          resolvedKey: requestKey,
          data: null,
          error: err.message || 'Unable to load modelled CAMS air quality.',
        });
      });

    return () => controller.abort();
  }, [lat, lon, requestKey]);

  const isResolved = requestKey !== null && state.resolvedKey === requestKey;

  return {
    loading: requestKey !== null && !isResolved,
    data: isResolved ? state.data : null,
    error: isResolved ? state.error : null,
    reload,
  };
}
