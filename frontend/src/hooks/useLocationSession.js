import { useCallback, useEffect, useRef, useState } from 'react';
import { reverseGeocodeLocation } from '../services/geocodingApi';

function mapGeolocationError(error) {
  if (!error) {
    return 'unavailable';
  }
  if (error.code === 1) {
    return 'denied';
  }
  if (error.code === 3) {
    return 'timeout';
  }
  return 'unavailable';
}

function formatCoords(lat, lon) {
  return `${lat.toFixed(4)}, ${lon.toFixed(4)}`;
}

function getInitialLocationState() {
  if (typeof navigator === 'undefined' || !navigator.geolocation) {
    return {
      locationStatus: 'fallback',
      fallbackReason: 'unavailable',
      activeLocation: null,
    };
  }
  return {
    locationStatus: 'detecting',
    fallbackReason: null,
    activeLocation: null,
  };
}

/**
 * Manages active session location:
 * - Attempts browser GPS detection on a fresh visit.
 * - Falls back cleanly to manual search prompt on denial, timeout, or unavailability.
 * - Keeps manual selection active for the current session without overwriting by late GPS events.
 */
export function useLocationSession() {
  const [attemptTick, setAttemptTick] = useState(0);
  const selectionModeRef = useRef('auto');
  const reverseAbortRef = useRef(null);

  const [state, setState] = useState(getInitialLocationState);

  useEffect(() => {
    let cancelled = false;

    if (selectionModeRef.current === 'manual') {
      return undefined;
    }

    if (typeof navigator === 'undefined' || !navigator.geolocation) {
      return undefined;
    }

    navigator.geolocation.getCurrentPosition(
      (position) => {
        if (cancelled || selectionModeRef.current === 'manual') {
          return;
        }

        const lat = position.coords.latitude;
        const lon = position.coords.longitude;
        const coordinatesText = formatCoords(lat, lon);

        setState({
          locationStatus: 'ready',
          fallbackReason: null,
          activeLocation: {
            lat,
            lon,
            label: `Detected GPS location (${coordinatesText})`,
            coordinatesText,
            source: 'gps',
          },
        });

        if (reverseAbortRef.current) {
          reverseAbortRef.current.abort();
        }
        const controller = new AbortController();
        reverseAbortRef.current = controller;

        reverseGeocodeLocation({ lat, lon, signal: controller.signal })
          .then((resolvedName) => {
            if (!resolvedName || cancelled || selectionModeRef.current === 'manual') {
              return;
            }
            setState((prev) => {
              if (!prev.activeLocation || prev.activeLocation.source !== 'gps') {
                return prev;
              }
              return {
                ...prev,
                activeLocation: {
                  ...prev.activeLocation,
                  label: resolvedName,
                },
              };
            });
          })
          .catch(() => {
            // Reverse geocoding is best-effort; coordinates remain active.
          });
      },
      (geoError) => {
        if (cancelled || selectionModeRef.current === 'manual') {
          return;
        }
        setState({
          locationStatus: 'fallback',
          fallbackReason: mapGeolocationError(geoError),
          activeLocation: null,
        });
      },
      {
        enableHighAccuracy: false,
        timeout: 10000,
        maximumAge: 60000,
      },
    );

    return () => {
      cancelled = true;
      if (reverseAbortRef.current) {
        reverseAbortRef.current.abort();
      }
    };
  }, [attemptTick]);

  const selectManualLocation = useCallback((place) => {
    selectionModeRef.current = 'manual';
    if (reverseAbortRef.current) {
      reverseAbortRef.current.abort();
    }

    const coordinatesText = formatCoords(place.lat, place.lon);
    setState({
      locationStatus: 'ready',
      fallbackReason: null,
      activeLocation: {
        lat: place.lat,
        lon: place.lon,
        label: place.displayName,
        coordinatesText,
        source: 'manual',
      },
    });
  }, []);

  const retryGpsDetection = useCallback(() => {
    if (reverseAbortRef.current) {
      reverseAbortRef.current.abort();
    }

    if (typeof navigator === 'undefined' || !navigator.geolocation) {
      selectionModeRef.current = 'auto';
      setState({
        locationStatus: 'fallback',
        fallbackReason: 'unavailable',
        activeLocation: null,
      });
      return;
    }

    selectionModeRef.current = 'auto';
    setState({
      locationStatus: 'detecting',
      fallbackReason: null,
      activeLocation: null,
    });
    setAttemptTick((tick) => tick + 1);
  }, []);

  return {
    ...state,
    selectManualLocation,
    retryGpsDetection,
  };
}
