import { Card } from '../../../components/common/Card';
import { InfoIcon, StationIcon } from '../../../components/icons/Icons';
import './DashboardCards.css';

const DEFAULT_SUBTITLE = 'Monitored Cities — Global Snapshot';
const DEFAULT_SCOPE_NOTE =
  'Curated sample of monitored cities with OpenAQ v3 regulatory PM2.5 stations — not a representative global ranking of all cities.';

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
    return 'No refresh recorded';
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

function formatPm25(value) {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    return '--';
  }
  return value.toFixed(1);
}

function getBarBand(pm25Value) {
  if (typeof pm25Value !== 'number' || !Number.isFinite(pm25Value)) {
    return 'moderate';
  }
  if (pm25Value <= 15) {
    return 'good';
  }
  if (pm25Value <= 35) {
    return 'moderate';
  }
  if (pm25Value <= 75) {
    return 'poor';
  }
  return 'hazardous';
}

function getCacheFreshnessPill(cacheFreshness) {
  if (cacheFreshness === 'current') {
    return { label: 'Cache: Current', tone: 'current' };
  }
  if (cacheFreshness === 'refresh_overdue') {
    return { label: 'Cache: Refresh overdue', tone: 'stale' };
  }
  return { label: 'Cache: Empty', tone: 'unavailable' };
}

function getMeasurementFreshnessPill(measurementFreshness) {
  if (measurementFreshness === 'current') {
    return { label: 'Measurements: Current', tone: 'current' };
  }
  if (measurementFreshness === 'stale') {
    return { label: 'Measurements: Stale / expired', tone: 'stale' };
  }
  if (measurementFreshness === 'unavailable') {
    return { label: 'Measurements: Unavailable', tone: 'unavailable' };
  }
  return { label: 'Measurements: None', tone: 'unavailable' };
}

function renderStationCoverage(contributingCount, selectedCount, detailed) {
  const contributing = typeof contributingCount === 'number' ? contributingCount : 0;
  const selected = typeof selectedCount === 'number' ? selectedCount : 0;
  if (selected > 0) {
    return detailed
      ? `${contributing} of ${selected} selected stations`
      : `${contributing}/${selected} stations`;
  }
  return `${contributing} station${contributing === 1 ? '' : 's'}`;
}

export function SmogOlympicsCard({ leaderboardState, detailed = false, onOpenLeaderboard }) {
  const { loading, data, error, reload } = leaderboardState || {
    loading: false,
    data: null,
    error: null,
    reload: undefined,
  };

  const metadata = data?.metadata ?? null;
  const subtitle = metadata?.title || DEFAULT_SUBTITLE;
  const scopeNote = metadata?.scope_note || DEFAULT_SCOPE_NOTE;
  const actionLabel = !detailed ? 'View All' : 'Refresh';
  const onAction = !detailed ? onOpenLeaderboard : reload;

  if (loading) {
    return (
      <Card
        title="Smog Olympics"
        subtitle={DEFAULT_SUBTITLE}
        actionLabel={!detailed ? 'View All' : undefined}
        onAction={!detailed ? onOpenLeaderboard : undefined}
      >
        <p className="smog-scope-note">{DEFAULT_SCOPE_NOTE}</p>
        <div className="your-air-state-box" role="status" aria-live="polite">
          <div className="your-air-loading-line your-air-loading-line--lg" aria-hidden="true" />
          <div className="your-air-loading-line your-air-loading-line--md" aria-hidden="true" />
          <p className="your-air-state-box__text">
            Loading cached Smog Olympics city PM2.5 leaderboard...
          </p>
        </div>
      </Card>
    );
  }

  if (error) {
    return (
      <Card title="Smog Olympics" subtitle={subtitle} actionLabel={actionLabel} onAction={onAction}>
        <p className="smog-scope-note">{scopeNote}</p>
        <div className="your-air-state-box your-air-state-box--error" role="alert">
          <p className="your-air-state-box__title">Unable to load Smog Olympics leaderboard</p>
          <p className="your-air-state-box__text">{error}</p>
          {reload && (
            <button type="button" className="your-air-retry-btn" onClick={reload}>
              Retry
            </button>
          )}
        </div>
      </Card>
    );
  }

  const rankedCities = Array.isArray(data?.ranked_cities) ? data.ranked_cities : [];
  const limitedCities = Array.isArray(data?.limited_cities) ? data.limited_cities : [];
  const unavailableCities = Array.isArray(data?.unavailable_cities) ? data.unavailable_cities : [];

  const isDatabaseEmpty =
    !metadata ||
    metadata.cache_freshness === 'empty' ||
    (metadata.monitored_city_count === 0 &&
      rankedCities.length === 0 &&
      limitedCities.length === 0 &&
      unavailableCities.length === 0);

  const cachePill = getCacheFreshnessPill(metadata?.cache_freshness);
  const measurementPill = getMeasurementFreshnessPill(metadata?.measurement_freshness);

  if (isDatabaseEmpty) {
    return (
      <Card title="Smog Olympics" subtitle={subtitle} actionLabel={actionLabel} onAction={onAction}>
        <p className="smog-scope-note">{scopeNote}</p>
        <div className="smog-status-strip" aria-label="Leaderboard data status">
          <div className="smog-status-strip__pills">
            <span className={`smog-status-pill smog-status-pill--${cachePill.tone}`}>
              {cachePill.label}
            </span>
            <span className={`smog-status-pill smog-status-pill--${measurementPill.tone}`}>
              {measurementPill.label}
            </span>
          </div>
          <span className="smog-status-strip__time">Last refresh: No refresh recorded</span>
        </div>

        <div className="your-air-state-box" role="status">
          <p className="your-air-state-box__title">Leaderboard cache is empty</p>
          <p className="your-air-state-box__text">
            No cached monitored-city PM2.5 snapshots are stored yet. Viewing this page does not
            trigger OpenAQ API requests directly.
          </p>
          {reload && (
            <button type="button" className="your-air-retry-btn" onClick={reload}>
              Check Cache Again
            </button>
          )}
        </div>
      </Card>
    );
  }

  const maxRankedPm25 = Math.max(
    ...rankedCities.map((entry) =>
      typeof entry.median_pm25 === 'number' && Number.isFinite(entry.median_pm25)
        ? entry.median_pm25
        : 0,
    ),
    1,
  );

  const hasStaleOrOverdueWarning =
    metadata.measurement_freshness === 'stale' ||
    metadata.measurement_freshness === 'unavailable' ||
    metadata.cache_freshness === 'refresh_overdue';

  const refreshAgeText =
    typeof metadata.refresh_age_minutes === 'number'
      ? ` (${formatAge(metadata.refresh_age_minutes)})`
      : '';

  return (
    <Card
      title="Smog Olympics"
      subtitle={subtitle}
      actionLabel={actionLabel}
      onAction={onAction}
      footer={
        detailed ? (
          <>
            <span>
              City medians require &ge;2 fresh regulatory PM2.5 stations within{' '}
              {metadata.stale_threshold_minutes} min
            </span>
            <span>
              Read-only SQLite snapshot · Refresh interval: {metadata.refresh_interval_minutes} min
            </span>
          </>
        ) : undefined
      }
    >
      <p className="smog-scope-note">
        <InfoIcon size={14} className="smog-scope-note__icon" />
        <span>{scopeNote}</span>
      </p>

      <div className="smog-status-strip" aria-label="Leaderboard data status">
        <div className="smog-status-strip__pills">
          <span className={`smog-status-pill smog-status-pill--${cachePill.tone}`}>
            {cachePill.label}
          </span>
          <span className={`smog-status-pill smog-status-pill--${measurementPill.tone}`}>
            {measurementPill.label}
          </span>
          {metadata.last_refresh_status === 'partial' && (
            <span className="smog-status-pill smog-status-pill--stale">Partial refresh</span>
          )}
        </div>

        <span
          className="smog-status-strip__time mono"
          title={metadata.last_refreshed_utc || undefined}
        >
          Refreshed: {formatTimestamp(metadata.last_refreshed_utc)}
          {refreshAgeText}
        </span>
      </div>

      {hasStaleOrOverdueWarning && (
        <div className="your-air-state-box your-air-state-box--stale" role="status">
          <p className="your-air-state-box__title">Freshness notice</p>
          <p className="your-air-state-box__text">
            {metadata.measurement_freshness === 'stale'
              ? `Cached station readings have exceeded the ${metadata.stale_threshold_minutes}-minute freshness window or failed validation and are excluded from numerical ranking.`
              : metadata.measurement_freshness === 'unavailable'
                ? 'No fresh regulatory PM2.5 measurements were available in the latest snapshot.'
                : `The cache snapshot is older than the ${metadata.refresh_interval_minutes}-minute refresh target, though any readings shown remain within the ${metadata.stale_threshold_minutes}-minute measurement window.`}
          </p>
        </div>
      )}

      <section className="smog-section" aria-labelledby="smog-ranked-heading">
        <div className="smog-section__header">
          <h3 id="smog-ranked-heading" className="smog-section__title">
            Ranked Cities
          </h3>
          <span className="smog-section__badge tabular-nums">
            HIGH confidence · {rankedCities.length} of {metadata.monitored_city_count} monitored
          </span>
        </div>

        {rankedCities.length === 0 ? (
          <div className="your-air-state-box" role="status">
            <p className="your-air-state-box__title">No HIGH-confidence cities available</p>
            <p className="your-air-state-box__text">
              At least 2 fresh regulatory PM2.5 stations within {metadata.stale_threshold_minutes}{' '}
              minutes are required for numerical ranking. Cities with 1 station or unavailable
              telemetry are listed separately below.
            </p>
          </div>
        ) : (
          <ol className="smog-list">
            {rankedCities.map((entry) => {
              const fillPct =
                typeof entry.median_pm25 === 'number' && Number.isFinite(entry.median_pm25)
                  ? Math.max(8, Math.round((entry.median_pm25 / maxRankedPm25) * 100))
                  : 0;
              const band = getBarBand(entry.median_pm25);

              return (
                <li key={`${entry.city}-${entry.country}`} className="smog-row">
                  <span className="smog-row__rank tabular-nums">{entry.rank}</span>

                  <div className="smog-row__info">
                    <p className="smog-row__city">
                      {entry.city}
                      {entry.country ? `, ${entry.country}` : ''}
                    </p>
                    <p className="smog-row__meta tabular-nums" title={entry.latest_measured_at_utc}>
                      <StationIcon size={12} />
                      <span>
                        {renderStationCoverage(
                          entry.contributing_station_count,
                          entry.selected_station_count,
                          detailed,
                        )}
                      </span>
                      <span aria-hidden="true">·</span>
                      <span>{formatAge(entry.age_minutes)}</span>
                      {detailed && entry.region ? (
                        <>
                          <span aria-hidden="true">·</span>
                          <span>{entry.region}</span>
                        </>
                      ) : null}
                    </p>
                  </div>

                  <div className="smog-row__bar-track" aria-hidden="true">
                    <div
                      className={`smog-row__bar-fill smog-row__bar-fill--${band}`}
                      style={{ width: `${fillPct}%` }}
                    />
                  </div>

                  <div className="smog-row__values">
                    <p className="smog-row__pm tabular-nums">
                      {formatPm25(entry.median_pm25)}{' '}
                      <span className="smog-row__unit">{entry.unit || 'µg/m³'}</span>
                    </p>
                    <p className="smog-row__confidence">HIGH</p>
                  </div>
                </li>
              );
            })}
          </ol>
        )}
      </section>

      {limitedCities.length > 0 && (
        <section
          className="smog-section smog-section--limited"
          aria-labelledby="smog-limited-heading"
        >
          <div className="smog-section__header">
            <h3 id="smog-limited-heading" className="smog-section__title">
              Limited Coverage
            </h3>
            <span className="smog-section__badge smog-section__badge--limited tabular-nums">
              Unranked · 1 contributing station ({limitedCities.length})
            </span>
          </div>
          <p className="smog-section__note">
            Reported separately from the main leaderboard because only one fresh regulatory
            station contributed a valid PM2.5 reading.
          </p>

          <ul className="smog-sublist">
            {limitedCities.map((entry) => (
              <li key={`${entry.city}-${entry.country}`} className="smog-subrow smog-subrow--limited">
                <span className="smog-subrow__tag">LIMITED</span>

                <div className="smog-row__info">
                  <p className="smog-row__city">
                    {entry.city}
                    {entry.country ? `, ${entry.country}` : ''}
                  </p>
                  <p className="smog-row__meta tabular-nums" title={entry.latest_measured_at_utc}>
                    <StationIcon size={12} />
                    <span>
                      {renderStationCoverage(
                        entry.contributing_station_count,
                        entry.selected_station_count,
                        detailed,
                      )}
                    </span>
                    <span aria-hidden="true">·</span>
                    <span>{formatAge(entry.age_minutes)}</span>
                  </p>
                  {detailed && entry.note && <p className="smog-subrow__reason">{entry.note}</p>}
                </div>

                <div className="smog-row__values">
                  <p className="smog-row__pm tabular-nums">
                    {formatPm25(entry.median_pm25)}{' '}
                    <span className="smog-row__unit">{entry.unit || 'µg/m³'}</span>
                  </p>
                  <p className="smog-row__confidence">Unranked</p>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      {unavailableCities.length > 0 && (
        <section
          className="smog-section smog-section--unavailable"
          aria-labelledby="smog-unavailable-heading"
        >
          <div className="smog-section__header">
            <h3 id="smog-unavailable-heading" className="smog-section__title">
              Unavailable Cities
            </h3>
            <span className="smog-section__badge smog-section__badge--unavailable tabular-nums">
              Excluded from ranking ({unavailableCities.length})
            </span>
          </div>

          <ul className="smog-sublist">
            {unavailableCities.map((entry) => (
              <li
                key={`${entry.city}-${entry.country}`}
                className="smog-subrow smog-subrow--unavailable"
              >
                <span className="smog-subrow__dash" aria-hidden="true">
                  --
                </span>

                <div className="smog-row__info">
                  <p className="smog-row__city">
                    {entry.city}
                    {entry.country ? `, ${entry.country}` : ''}
                  </p>
                  <p className="smog-subrow__reason">
                    {entry.reason || 'No fresh PM2.5 reading available.'}
                  </p>
                </div>

                <div className="smog-row__values">
                  <p className="smog-subrow__status">Unavailable</p>
                  <p className="smog-row__confidence tabular-nums">
                    {renderStationCoverage(0, entry.selected_station_count, false)}
                  </p>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}
    </Card>
  );
}
