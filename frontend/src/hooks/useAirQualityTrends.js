import { useCallback, useEffect, useState } from 'react';
import { fetchAirQualityTrends } from '../services/airQualityApi';

/**
 * Fetches historical hourly (24h, 7d) or daily (30d) PM2.5 measurements
 * for the active monitoring station's PM2.5 sensor.
 */
export function useAirQualityTrends(sensorId, period = '24h') {
  const [reloadTick, setReloadTick] = useState(0);
  const requestKey = sensorId ? `${sensorId}:${period}:${reloadTick}` : null;

  const [state, setState] = useState({
    resolvedKey: null,
    data: null,
    error: null,
  });

  const reload = useCallback(() => {
    if (!sensorId) {
      return;
    }
    setReloadTick((tick) => tick + 1);
  }, [sensorId]);

  useEffect(() => {
    if (!requestKey || !sensorId) {
      return undefined;
    }

    const controller = new AbortController();

    fetchAirQualityTrends({
      sensorId,
      period,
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
          error: err.message || 'Unable to load historical PM2.5 trends.',
        });
      });

    return () => controller.abort();
  }, [sensorId, period, requestKey]);

  const isResolved = requestKey !== null && state.resolvedKey === requestKey;

  return {
    loading: requestKey !== null && !isResolved,
    data: isResolved ? state.data : null,
    error: isResolved ? state.error : null,
    reload,
  };
}
