import { useCallback, useEffect, useState } from 'react';
import { fetchLocalAirQuality } from '../services/airQualityApi';

const DEFAULT_RADIUS_METERS = 10000;

/**
 * Fetches live OpenAQ PM2.5 telemetry via FastAPI for the active coordinates.
 * Tracks resolvedKey so switching locations immediately shows loading instead of stale city data.
 */
export function useLocalAirQuality(activeLocation) {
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

    fetchLocalAirQuality({
      lat,
      lon,
      radius: DEFAULT_RADIUS_METERS,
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
          error: err.message || 'Unable to reach the AeroDose backend.',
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
