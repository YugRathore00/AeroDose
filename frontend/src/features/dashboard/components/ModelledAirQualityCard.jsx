import { Card } from '../../../components/common/Card';
import './DashboardCards.css';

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

function formatOffsetMinutes(offsetMinutes) {
  if (typeof offsetMinutes !== 'number' || Number.isNaN(offsetMinutes)) {
    return null;
  }
  const absMins = Math.abs(Math.round(offsetMinutes));
  if (absMins < 60) {
    return `${absMins} min`;
  }
  const hours = Math.floor(absMins / 60);
  const mins = absMins % 60;
  return mins > 0 ? `${hours}h ${mins}m` : `${hours}h`;
}

function formatCoord(value, posLabel, negLabel) {
  if (typeof value !== 'number' || Number.isNaN(value)) {
    return '—';
  }
  const suffix = value >= 0 ? posLabel : negLabel;
  return `${Math.abs(value).toFixed(2)}°${suffix}`;
}

export function ModelledAirQualityCard({
  locationSession,
  modelledState,
  detailed = false,
  onOpenDetails,
}) {
  const { locationStatus, activeLocation } = locationSession;
  const { loading, data, error, reload } = modelledState;

  if (locationStatus === 'detecting' || locationStatus === 'fallback' || !activeLocation) {
    return null;
  }

  const cardSubtitle = `Copernicus CAMS Global · ~44 km regional grid estimate (not a ground station)`;
  const actionLabel = !detailed ? 'View Details' : 'Refresh';
  const onAction = !detailed ? onOpenDetails : reload;

  if (loading) {
    return (
      <Card title="Modelled Regional Air Quality" subtitle={cardSubtitle} className="modelled-card">
        <div className="your-air-state-box" role="status" aria-live="polite">
          <div className="your-air-loading-line your-air-loading-line--md" aria-hidden="true" />
          <p className="your-air-state-box__text">
            Loading modelled regional PM2.5 estimate near {activeLocation.label}...
          </p>
        </div>
      </Card>
    );
  }

  if (error) {
    return (
      <Card
        title="Modelled Regional Air Quality"
        subtitle={cardSubtitle}
        actionLabel={actionLabel}
        onAction={onAction}
        className="modelled-card"
      >
        <div className="your-air-state-box your-air-state-box--error" role="alert">
          <p className="your-air-state-box__title">Unable to load modelled regional estimate</p>
          <p className="your-air-state-box__text">{error}</p>
          <button type="button" className="your-air-retry-btn" onClick={reload}>
            Retry
          </button>
        </div>
      </Card>
    );
  }

  if (!data || data.status === 'unavailable' || !data.pm25) {
    return (
      <Card
        title="Modelled Regional Air Quality"
        subtitle={cardSubtitle}
        actionLabel={actionLabel}
        onAction={onAction}
        className="modelled-card"
        footer={
          detailed && data?.attribution?.text ? (
            <span>{data.attribution.text}</span>
          ) : undefined
        }
      >
        <div className="modelled-card__body">
          <div className="modelled-card__primary">
            <div className="your-air-focal__reading">
              <span className="modelled-card__value tabular-nums">--</span>
              <span className="your-air-focal__unit mono">µg/m³</span>
            </div>
            <p className="modelled-card__label">Modelled Estimate · CAMS Global</p>
          </div>

          <div className="your-air-focal__context">
            <span className="your-air-focal__aqi-pill your-air-focal__status-pill--unavailable">
              Modelled · Unavailable
            </span>
            <p className="your-air-focal__summary">
              {data?.message ||
                'No modelled CAMS Global PM2.5 estimate is currently available for this location.'}
            </p>
          </div>
        </div>
      </Card>
    );
  }

  const { status, pm25, grid_cell: gridCell, forecast, freshness, model_resolution: resolution, retrieved_at: retrievedAt, attribution, limitations, message } = data;
  const isStale = status === 'stale';
  const offsetText = formatOffsetMinutes(freshness?.valid_time_offset_minutes);
  const pillClass = isStale
    ? 'your-air-focal__status-pill--stale'
    : 'modelled-card__status-pill--current';
  const pillLabel = isStale ? 'Modelled · Stale' : 'Modelled · Current';

  return (
    <Card
      title="Modelled Regional Air Quality"
      subtitle={cardSubtitle}
      actionLabel={actionLabel}
      onAction={onAction}
      className="modelled-card"
      footer={
        <>
          <span>{attribution?.text || 'Contains modified Copernicus Atmosphere Monitoring Service information [2026].'}</span>
          {attribution?.licence && <span className="mono">{attribution.licence}</span>}
        </>
      }
    >
      <div className="modelled-card__body">
        <div className="modelled-card__primary">
          <div className="your-air-focal__reading">
            <span className="modelled-card__value tabular-nums">
              {pm25.value.toFixed(1)}
            </span>
            <span className="your-air-focal__unit mono">{pm25.unit}</span>
          </div>
          <p className="modelled-card__label">
            Modelled PM2.5 · {resolution || '0.4° (~44 km)'}
          </p>
        </div>

        <div className="your-air-focal__context">
          <span className={`your-air-focal__aqi-pill ${pillClass}`}>
            {pillLabel}
          </span>
          <p className="your-air-focal__summary">
            Regional atmospheric model estimate — not a ground-station measurement. Kept separate
            from OpenAQ readings.
          </p>
        </div>
      </div>

      {isStale && (
        <div className="your-air-state-box your-air-state-box--stale" role="status">
          <p className="your-air-state-box__title">Stale modelled forecast</p>
          <p className="your-air-state-box__text">
            {message || 'This modelled forecast is older than the current freshness window.'}
            {offsetText ? ` Forecast valid time is ${offsetText} behind the current time.` : ''}
          </p>
        </div>
      )}

      <div className="your-air-focal__meta">
        {forecast && (
          <span className="mono" title={forecast.valid_time_utc}>
            Valid: {formatTimestamp(forecast.valid_time_utc)}
          </span>
        )}
        {forecast && (
          <span className="tabular-nums">Lead time: +{forecast.lead_time_hours}h</span>
        )}
        {gridCell && (
          <span className="mono">
            Grid cell: {formatCoord(gridCell.latitude, 'N', 'S')},{' '}
            {formatCoord(gridCell.longitude, 'E', 'W')}
          </span>
        )}
      </div>

      {detailed && (
        <>
          <div className="air-detail-grid">
            <div className="air-detail-tile">
              <p className="air-detail-tile__label">Forecast Reference (UTC)</p>
              <p className="air-detail-tile__value mono">
                {forecast?.reference_time_utc || 'Unavailable'}
              </p>
            </div>
            <div className="air-detail-tile">
              <p className="air-detail-tile__label">Forecast Valid (UTC)</p>
              <p className="air-detail-tile__value mono">
                {forecast?.valid_time_utc || 'Unavailable'}
              </p>
            </div>
            <div className="air-detail-tile">
              <p className="air-detail-tile__label">Retrieved (UTC)</p>
              <p className="air-detail-tile__value mono">{retrievedAt || 'Unavailable'}</p>
            </div>
            <div className="air-detail-tile">
              <p className="air-detail-tile__label">Grid Resolution</p>
              <p className="air-detail-tile__value tabular-nums">
                {resolution || '0.4° (~44 km)'}
              </p>
            </div>
            <div className="air-detail-tile">
              <p className="air-detail-tile__label">Cell Center Distance</p>
              <p className="air-detail-tile__value tabular-nums">
                {typeof gridCell?.distance_to_cell_center_km === 'number'
                  ? `${gridCell.distance_to_cell_center_km.toFixed(1)} km from location`
                  : 'Unavailable'}
              </p>
            </div>
            <div className="air-detail-tile">
              <p className="air-detail-tile__label">Freshness Threshold</p>
              <p className="air-detail-tile__value tabular-nums">
                {isStale ? 'Stale' : 'Current'} (&le; {freshness?.stale_threshold_hours ?? 36}h cycle)
              </p>
            </div>
          </div>

          {Array.isArray(limitations) && limitations.length > 0 && (
            <div className="modelled-card__notes">
              <p className="modelled-card__notes-title">Model limitations</p>
              <ul className="modelled-card__notes-list">
                {limitations.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </Card>
  );
}
