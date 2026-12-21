import { Card } from '../../../components/common/Card';
import { StationIcon } from '../../../components/icons/Icons';
import './DashboardCards.css';

function formatDistance(distanceMeters) {
  if (typeof distanceMeters !== 'number' || Number.isNaN(distanceMeters)) {
    return 'Distance unavailable';
  }
  if (distanceMeters < 1000) {
    return `${Math.round(distanceMeters)} m from your location`;
  }
  return `${(distanceMeters / 1000).toFixed(2)} km from your location`;
}

function formatAge(ageMinutes) {
  if (typeof ageMinutes !== 'number' || Number.isNaN(ageMinutes)) {
    return 'Unknown age';
  }
  if (ageMinutes < 60) {
    return `${ageMinutes} min ago`;
  }
  const hours = Math.floor(ageMinutes / 60);
  const mins = ageMinutes % 60;
  return mins > 0 ? `${hours}h ${mins}m ago` : `${hours}h ago`;
}

function formatTimestamp(isoString) {
  if (!isoString) {
    return 'Timestamp unavailable';
  }
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) {
    return isoString;
  }
  return new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    timeZoneName: 'short',
  }).format(date);
}

function getFallbackDetails(reason) {
  if (reason === 'denied') {
    return {
      title: 'Location permission denied',
      text: 'Browser location access was denied. Search for your city in the top bar to view live PM2.5 readings from nearby stations.',
    };
  }
  if (reason === 'timeout') {
    return {
      title: 'Location detection timed out',
      text: 'Could not obtain GPS coordinates in time. You can search for your city manually or try GPS detection again.',
    };
  }
  return {
    title: 'Location unavailable',
    text: 'Geolocation is unavailable on this browser or device. Search for a city in the top bar to view nearby OpenAQ stations.',
  };
}

export function LocalAirQualityCard({
  locationSession,
  airState,
  detailed = false,
  onOpenDetails,
  onFocusSearch,
}) {
  const { locationStatus, fallbackReason, activeLocation, retryGpsDetection } = locationSession;
  const { loading, data, error, reload } = airState;

  if (locationStatus === 'detecting') {
    return (
      <Card title="Your Air" subtitle="Detecting your location...">
        <div className="your-air-state-box" role="status" aria-live="polite">
          <div className="your-air-loading-line your-air-loading-line--lg" aria-hidden="true" />
          <div className="your-air-loading-line your-air-loading-line--md" aria-hidden="true" />
          <p className="your-air-state-box__text">
            Requesting browser location permission to look up nearby OpenAQ PM2.5 monitoring
            stations.
          </p>
        </div>
      </Card>
    );
  }

  if (locationStatus === 'fallback' || !activeLocation) {
    const fallback = getFallbackDetails(fallbackReason);
    return (
      <Card title="Your Air" subtitle="Manual location selection needed">
        <div className="your-air-state-box" role="status">
          <p className="your-air-state-box__title">{fallback.title}</p>
          <p className="your-air-state-box__text">{fallback.text}</p>
          <div className="your-air-actions-row">
            <button type="button" className="primary-cta-btn" onClick={onFocusSearch}>
              Search City
            </button>
            <button type="button" className="your-air-retry-btn" onClick={retryGpsDetection}>
              Try GPS Again
            </button>
          </div>
        </div>
      </Card>
    );
  }

  const locationSourceLabel = activeLocation.source === 'gps' ? 'GPS coordinates' : 'Selected location';
  const cardSubtitle = `${activeLocation.label} · ${locationSourceLabel} (${activeLocation.coordinatesText})`;
  const actionLabel = !detailed ? 'View Details' : 'Refresh';
  const onAction = !detailed ? onOpenDetails : reload;

  if (loading) {
    return (
      <Card title="Your Air" subtitle={cardSubtitle}>
        <div className="your-air-state-box" role="status" aria-live="polite">
          <div className="your-air-loading-line your-air-loading-line--lg" aria-hidden="true" />
          <div className="your-air-loading-line your-air-loading-line--md" aria-hidden="true" />
          <p className="your-air-state-box__text">
            Loading live PM2.5 telemetry near {activeLocation.label}...
          </p>
        </div>
      </Card>
    );
  }

  if (error) {
    return (
      <Card title="Your Air" subtitle={cardSubtitle} actionLabel={actionLabel} onAction={onAction}>
        <div className="your-air-state-box your-air-state-box--error" role="alert">
          <p className="your-air-state-box__title">Unable to load live air quality</p>
          <p className="your-air-state-box__text">{error}</p>
          <button type="button" className="your-air-retry-btn" onClick={reload}>
            Retry
          </button>
        </div>
      </Card>
    );
  }

  if (!data || data.status === 'unavailable' || !data.measurement) {
    return (
      <Card title="Your Air" subtitle={cardSubtitle} actionLabel={actionLabel} onAction={onAction}>
        <div className="your-air-focal">
          <div className="your-air-focal__primary">
            <div className="your-air-focal__reading">
              <span className="your-air-focal__value tabular-nums">--</span>
              <span className="your-air-focal__unit mono">µg/m³</span>
            </div>
            <p className="your-air-focal__label">PM2.5 Concentration</p>
          </div>

          <div className="your-air-focal__context">
            <span className="your-air-focal__aqi-pill your-air-focal__status-pill--unavailable">
              Unavailable
            </span>
            <p className="your-air-focal__summary">
              {(data && data.message) ||
                'No nearby OpenAQ PM2.5 monitoring station has a recent reading.'}
            </p>
          </div>
        </div>

        {data?.station && (
          <div className="your-air-focal__meta">
            <span className="your-air-focal__station">
              <StationIcon size={15} />
              <span>
                Station: {data.station.name} (#{data.station.id})
              </span>
            </span>
            <span>{formatDistance(data.station.distance_meters)}</span>
          </div>
        )}
      </Card>
    );
  }

  const { status, stale_threshold_minutes: staleThreshold, message, station, measurement } = data;
  const isStale = status === 'stale';
  const statusPillClass = isStale
    ? 'your-air-focal__status-pill--stale'
    : 'your-air-focal__status-pill--current';
  const freshnessText = isStale
    ? `Stale · ${formatAge(measurement.age_minutes)}`
    : `Current · ${formatAge(measurement.age_minutes)}`;

  const displayTimestamp = formatTimestamp(
    measurement.measured_at_local || measurement.measured_at_utc,
  );

  return (
    <Card
      title="Your Air"
      subtitle={cardSubtitle}
      actionLabel={actionLabel}
      onAction={onAction}
      footer={
        detailed ? (
          <>
            <span>Location search &amp; place names: &copy; OpenStreetMap contributors</span>
            <span>Air-quality telemetry: OpenAQ v3</span>
          </>
        ) : undefined
      }
    >
      <div className="your-air-focal">
        <div className="your-air-focal__primary">
          <div className="your-air-focal__reading">
            <span className="your-air-focal__value tabular-nums">
              {measurement.value.toFixed(1)}
            </span>
            <span className="your-air-focal__unit mono">{measurement.unit}</span>
          </div>
          <p className="your-air-focal__label">Measured PM2.5 (OpenAQ v3)</p>
        </div>

        <div className="your-air-focal__context">
          <span className={`your-air-focal__aqi-pill tabular-nums ${statusPillClass}`}>
            {freshnessText}
          </span>
          <p className="your-air-focal__summary">
            {isStale && message
              ? message
              : `Latest station reading within AeroDose's ${staleThreshold}-minute freshness rule.`}
          </p>
        </div>
      </div>

      {isStale && (
        <div className="your-air-state-box your-air-state-box--stale" role="status">
          <p className="your-air-state-box__title">Stale measurement notice</p>
          <p className="your-air-state-box__text">
            {message ||
              `This measurement is older than ${staleThreshold} minutes and may not reflect current outdoor conditions.`}
          </p>
        </div>
      )}

      <div className="your-air-focal__meta">
        {station && (
          <span className="your-air-focal__station">
            <StationIcon size={15} />
            <span>
              Station: {station.name} (#{station.id})
            </span>
          </span>
        )}
        <span className="mono" title={measurement.measured_at_utc}>
          Measured: {displayTimestamp}
        </span>
        {station && <span>{formatDistance(station.distance_meters)}</span>}
      </div>

      {detailed && (
        <div className="air-detail-grid">
          <div className="air-detail-tile">
            <p className="air-detail-tile__label">UTC Timestamp</p>
            <p className="air-detail-tile__value mono">{measurement.measured_at_utc}</p>
          </div>
          <div className="air-detail-tile">
            <p className="air-detail-tile__label">Station Distance</p>
            <p className="air-detail-tile__value tabular-nums">
              {formatDistance(station?.distance_meters)}
            </p>
          </div>
          <div className="air-detail-tile">
            <p className="air-detail-tile__label">Freshness Rule</p>
            <p className="air-detail-tile__value tabular-nums">
              {status === 'current' ? 'Current' : 'Stale'} (&le; {staleThreshold} min)
            </p>
          </div>
        </div>
      )}
    </Card>
  );
}
