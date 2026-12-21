import { useCallback, useEffect, useState } from 'react';
import { fetchSmogOlympics } from '../services/airQualityApi';

/**
 * Loads the cached Smog Olympics city leaderboard from FastAPI (/api/leaderboard/smog-olympics).
 * Supports manual refresh and aborts in-flight requests on unmount.
 */
export function useSmogOlympics() {
  const [reloadTick, setReloadTick] = useState(0);

  const [state, setState] = useState({
    resolvedTick: -1,
    data: null,
    error: null,
  });

  const reload = useCallback(() => {
    setReloadTick((tick) => tick + 1);
  }, []);

  useEffect(() => {
    const controller = new AbortController();

    fetchSmogOlympics({ signal: controller.signal })
      .then((data) => {
        setState({
          resolvedTick: reloadTick,
          data,
          error: null,
        });
      })
      .catch((err) => {
        if (err.name === 'AbortError') {
          return;
        }
        setState({
          resolvedTick: reloadTick,
          data: null,
          error: err.message || 'Unable to load the Smog Olympics leaderboard.',
        });
      });

    return () => controller.abort();
  }, [reloadTick]);

  const isResolved = state.resolvedTick === reloadTick;

  return {
    loading: !isResolved,
    data: isResolved ? state.data : null,
    error: isResolved ? state.error : null,
    reload,
  };
}
