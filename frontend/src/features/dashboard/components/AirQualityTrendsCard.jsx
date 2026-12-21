import { Card } from '../../../components/common/Card';
import './DashboardCards.css';

const PERIOD_OPTIONS = [
  { id: '24h', label: '24H', description: 'Hourly readings · last 24 hours' },
  { id: '7d', label: '7D', description: 'Hourly readings · last 7 days' },
  { id: '30d', label: '30D', description: 'Daily averages · last 30 days' },
];

const WHO_24H_DAILY_GUIDELINE = 15;

function formatAxisLabel(utcIso, period) {
  const date = new Date(utcIso);
  if (Number.isNaN(date.getTime())) {
    return '';
  }
  if (period === '24h') {
    return new Intl.DateTimeFormat('en-US', {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(date);
  }
  return new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
  }).format(date);
}

function formatTooltipTimestamp(point, period) {
  const raw = point.period_start_local || point.period_start_utc;
  const date = new Date(raw);
  if (Number.isNaN(date.getTime())) {
    return point.period_start_utc;
  }
  if (period === '30d') {
    return new Intl.DateTimeFormat('en-US', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    }).format(date);
  }
  return new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    timeZoneName: 'short',
  }).format(date);
}

function buildChartGeometry(trendsData, period) {
  const chartWidth = 460;
  const chartHeight = 175;
  const padX = 34;
  const padTop = 16;
  const padBottom = 28;
  const plotW = chartWidth - padX * 2;
  const plotH = chartHeight - padTop - padBottom;

  const points = trendsData.points || [];
  const windowStartMs = Date.parse(trendsData.window_start_utc);
  const windowEndMs = Date.parse(trendsData.window_end_utc);
  const spanMs = Math.max(1, windowEndMs - windowStartMs);

  const values = points.map((p) => p.value);
  const maxObserved = values.length > 0 ? Math.max(...values) : 20;
  const referenceMax =
    period === '30d' ? Math.max(maxObserved, WHO_24H_DAILY_GUIDELINE) : maxObserved;
  // Round ceiling to a multiple of 10 so midpoint (0.5 * yCeiling) is always an exact integer.
  const yCeiling = Math.max(10, Math.ceil((referenceMax + 2) / 10) * 10);

  const expectedStepMs =
    trendsData.granularity === 'daily' ? 24 * 60 * 60 * 1000 : 60 * 60 * 1000;
  const gapThresholdMs = expectedStepMs * 1.5;

  const plottedPoints = points
    .map((point) => {
      const ts = Date.parse(point.period_start_utc);
      if (Number.isNaN(ts)) {
        return null;
      }
      const ratioX = Math.min(1, Math.max(0, (ts - windowStartMs) / spanMs));
      const x = padX + ratioX * plotW;
      const y = padTop + plotH - (Math.min(yCeiling, Math.max(0, point.value)) / yCeiling) * plotH;
      return {
        ...point,
        ts,
        x,
        y,
      };
    })
    .filter(Boolean);

  // Split into disconnected segments whenever an interval is missing so gaps are never interpolated.
  const segments = [];
  let currentSegment = [];

  for (const pt of plottedPoints) {
    if (
      currentSegment.length > 0 &&
      pt.ts - currentSegment[currentSegment.length - 1].ts > gapThresholdMs
    ) {
      segments.push(currentSegment);
      currentSegment = [];
    }
    currentSegment.push(pt);
  }
  if (currentSegment.length > 0) {
    segments.push(currentSegment);
  }

  const xTicks = [0, 0.333, 0.667, 1].map((ratio) => {
    const tickMs = windowStartMs + spanMs * ratio;
    const label = formatAxisLabel(new Date(tickMs).toISOString(), period);
    return {
      x: padX + plotW * ratio,
      label,
    };
  });

  return {
    chartWidth,
    chartHeight,
    padX,
    padTop,
    plotW,
    plotH,
    yCeiling,
    plottedPoints,
    segments,
    xTicks,
  };
}

export function AirQualityTrendsCard({
  locationSession,
  airState,
  trendsState,
  period,
  onChangePeriod,
  detailed = false,
  onOpenTrends,
}) {
  const { locationStatus, activeLocation } = locationSession;
  const activeStation = airState.data?.station ?? null;
  const activeSensorId =
    airState.data?.measurement?.sensor_id ?? activeStation?.pm25_sensor_id ?? null;

  const periodOption = PERIOD_OPTIONS.find((opt) => opt.id === period) || PERIOD_OPTIONS[0];

  const subtitle = activeStation
    ? `Station: ${activeStation.name} (#${activeStation.id})`
    : activeLocation
      ? activeLocation.label
      : 'Historical PM2.5 measurements';

  const toolbar = (
    <div className="trends-toolbar">
      <span className="trends-granularity">{periodOption.description}</span>
      <div className="trends-period-group" role="group" aria-label="Historical time window">
        {PERIOD_OPTIONS.map((option) => {
          const isActive = option.id === period;
          return (
            <button
              key={option.id}
              type="button"
              className={`trends-period-btn ${isActive ? 'trends-period-btn--active' : ''}`}
              onClick={() => onChangePeriod(option.id)}
              aria-pressed={isActive}
            >
              {option.label}
            </button>
          );
        })}
      </div>
    </div>
  );

  const actionLabel = !detailed ? 'View Trends' : undefined;
  const onAction = !detailed ? onOpenTrends : undefined;

  if (locationStatus === 'detecting') {
    return (
      <Card title="Air Quality Trends" subtitle={subtitle} actionLabel={actionLabel} onAction={onAction}>
        {toolbar}
        <div className="your-air-state-box" role="status">
          <p className="your-air-state-box__text">
            Waiting for location detection to identify a nearby PM2.5 sensor...
          </p>
        </div>
      </Card>
    );
  }

  if (locationStatus === 'fallback' || !activeLocation) {
    return (
      <Card title="Air Quality Trends" subtitle={subtitle} actionLabel={actionLabel} onAction={onAction}>
        {toolbar}
        <div className="your-air-state-box" role="status">
          <p className="your-air-state-box__text">
            Select or detect a location to view historical PM2.5 trends from its nearest station.
          </p>
        </div>
      </Card>
    );
  }

  if (airState.loading) {
    return (
      <Card title="Air Quality Trends" subtitle={subtitle} actionLabel={actionLabel} onAction={onAction}>
        {toolbar}
        <div className="your-air-state-box" role="status" aria-live="polite">
          <div className="your-air-loading-line your-air-loading-line--lg" aria-hidden="true" />
          <div className="your-air-loading-line your-air-loading-line--md" aria-hidden="true" />
          <p className="your-air-state-box__text">
            Identifying nearby OpenAQ PM2.5 station for {activeLocation.label}...
          </p>
        </div>
      </Card>
    );
  }

  if (airState.error) {
    return (
      <Card title="Air Quality Trends" subtitle={subtitle} actionLabel={actionLabel} onAction={onAction}>
        {toolbar}
        <div className="your-air-state-box your-air-state-box--error" role="alert">
          <p className="your-air-state-box__title">Station lookup failed</p>
          <p className="your-air-state-box__text">
            Unable to load historical trends because the local station lookup failed: {airState.error}
          </p>
        </div>
      </Card>
    );
  }

  if (!activeSensorId) {
    return (
      <Card title="Air Quality Trends" subtitle={subtitle} actionLabel={actionLabel} onAction={onAction}>
        {toolbar}
        <div className="your-air-state-box" role="status">
          <p className="your-air-state-box__title">Historical trends unavailable</p>
          <p className="your-air-state-box__text">
            No nearby OpenAQ PM2.5 sensor was found for {activeLocation.label}.
          </p>
        </div>
      </Card>
    );
  }

  if (trendsState.loading) {
    return (
      <Card title="Air Quality Trends" subtitle={subtitle} actionLabel={actionLabel} onAction={onAction}>
        {toolbar}
        <div className="your-air-state-box" role="status" aria-live="polite">
          <div className="your-air-loading-line your-air-loading-line--lg" aria-hidden="true" />
          <div className="your-air-loading-line your-air-loading-line--md" aria-hidden="true" />
          <p className="your-air-state-box__text">
            Loading {periodOption.label} historical PM2.5 data from sensor #{activeSensorId}...
          </p>
        </div>
      </Card>
    );
  }

  if (trendsState.error) {
    return (
      <Card title="Air Quality Trends" subtitle={subtitle} actionLabel={actionLabel} onAction={onAction}>
        {toolbar}
        <div className="your-air-state-box your-air-state-box--error" role="alert">
          <p className="your-air-state-box__title">Unable to load historical trends</p>
          <p className="your-air-state-box__text">{trendsState.error}</p>
          <button type="button" className="your-air-retry-btn" onClick={trendsState.reload}>
            Retry
          </button>
        </div>
      </Card>
    );
  }

  const trendsData = trendsState.data;
  if (!trendsData || trendsData.status === 'unavailable' || trendsData.points.length === 0) {
    return (
      <Card title="Air Quality Trends" subtitle={subtitle} actionLabel={actionLabel} onAction={onAction}>
        {toolbar}
        <div className="your-air-state-box" role="status">
          <p className="your-air-state-box__title">No historical measurements available</p>
          <p className="your-air-state-box__text">
            {trendsData?.message ||
              `OpenAQ returned no ${periodOption.description.toLowerCase()} for sensor #${activeSensorId}.`}
          </p>
          <button type="button" className="your-air-retry-btn" onClick={trendsState.reload}>
            Retry
          </button>
        </div>
      </Card>
    );
  }

  const {
    chartWidth,
    chartHeight,
    padX,
    padTop,
    plotH,
    yCeiling,
    plottedPoints,
    segments,
    xTicks,
  } = buildChartGeometry(trendsData, period);

  const values = plottedPoints.map((p) => p.value);
  const minVal = Math.min(...values);
  const maxVal = Math.max(...values);
  const meanVal = values.reduce((acc, v) => acc + v, 0) / values.length;
  const granularityLabel = trendsData.granularity === 'daily' ? 'daily averages' : 'hourly readings';
  const showGuideline = period === '30d' && trendsData.granularity === 'daily';
  const guidelineY = padTop + plotH - (WHO_24H_DAILY_GUIDELINE / yCeiling) * plotH;

  return (
    <Card
      title="Air Quality Trends"
      subtitle={subtitle}
      actionLabel={actionLabel}
      onAction={onAction}
      footer={
        detailed ? (
          <>
            <span>
              Source: OpenAQ v3 · Sensor #{trendsData.sensor_id} ({granularityLabel})
            </span>
            <span>
              Coverage: {trendsData.observed_points}/{trendsData.expected_points} intervals (
              {trendsData.coverage_percent}%)
            </span>
          </>
        ) : undefined
      }
    >
      {toolbar}

      {detailed && (
        <div className="trends-stats">
          <div className="trends-stat">
            <p className="trends-stat__label">Observed Min</p>
            <p className="trends-stat__value tabular-nums">
              {minVal.toFixed(1)} {trendsData.unit}
            </p>
          </div>
          <div className="trends-stat">
            <p className="trends-stat__label">Observed Peak</p>
            <p className="trends-stat__value tabular-nums">
              {maxVal.toFixed(1)} {trendsData.unit}
            </p>
          </div>
          <div className="trends-stat">
            <p className="trends-stat__label">Mean ({granularityLabel})</p>
            <p className="trends-stat__value tabular-nums">
              {meanVal.toFixed(1)} {trendsData.unit}
            </p>
          </div>
          <div className="trends-stat">
            <p className="trends-stat__label">Data Coverage</p>
            <p className="trends-stat__value tabular-nums">
              {trendsData.observed_points}/{trendsData.expected_points} ({trendsData.coverage_percent}
              %)
            </p>
          </div>
        </div>
      )}

      {trendsData.is_incomplete && (
        <p className="trends-coverage-note" role="status">
          Incomplete coverage: {trendsData.observed_points} of {trendsData.expected_points}{' '}
          {granularityLabel} reported ({trendsData.coverage_percent}%). Gaps in the line indicate
          missing intervals—no values are interpolated.
        </p>
      )}

      <div className="trends-chart-wrap">
        <svg
          viewBox={`0 0 ${chartWidth} ${chartHeight}`}
          className="trends-chart-svg"
          role="img"
          aria-label={`OpenAQ ${periodOption.description} PM2.5 trend chart for ${subtitle}`}
        >
          {[0, 0.5, 1].map((ratio) => {
            const y = padTop + plotH * (1 - ratio);
            const tickVal = Math.round(yCeiling * ratio);
            return (
              <g key={ratio}>
                <line
                  x1={padX}
                  y1={y}
                  x2={chartWidth - padX}
                  y2={y}
                  stroke="#e5e1d7"
                  strokeWidth="1"
                />
                <text x={padX - 6} y={y + 3.5} textAnchor="end" fontSize="10" fill="#6b7871">
                  {tickVal}
                </text>
              </g>
            );
          })}

          {showGuideline && (
            <g>
              <line
                x1={padX}
                y1={guidelineY}
                x2={chartWidth - padX}
                y2={guidelineY}
                stroke="#b4690e"
                strokeWidth="1.3"
                strokeDasharray="4 4"
              />
              <text
                x={chartWidth - padX}
                y={Math.max(padTop + 10, guidelineY - 4)}
                textAnchor="end"
                fontSize="9.5"
                fontWeight="600"
                fill="#b4690e"
              >
                WHO 15 µg/m³
              </text>
            </g>
          )}

          {segments.map((segment, segIdx) => {
            if (segment.length < 2) {
              return null;
            }
            const pointsAttr = segment.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' ');
            return (
              <polyline
                key={`seg-${segIdx}-${segment[0].period_start_utc}`}
                fill="none"
                stroke="#24684d"
                strokeWidth="2.2"
                strokeLinejoin="round"
                strokeLinecap="round"
                points={pointsAttr}
              />
            );
          })}

          {segments.map((segment) =>
            segment.map((c) => {
              const showMarker = period !== '7d' || segment.length === 1;
              const radius = period === '7d' ? 2.6 : 3.2;
              return (
                <circle
                  key={c.period_start_utc}
                  cx={c.x}
                  cy={c.y}
                  r={showMarker ? radius : 1.6}
                  fill={showMarker ? '#ffffff' : '#24684d'}
                  stroke="#24684d"
                  strokeWidth={showMarker ? 1.8 : 0}
                >
                  <title>
                    {`${formatTooltipTimestamp(c, period)}: ${c.value.toFixed(1)} ${c.unit} (${granularityLabel})`}
                  </title>
                </circle>
              );
            }),
          )}

          {xTicks.map((tick, idx) => (
            <text
              key={`tick-${idx}`}
              x={tick.x}
              y={chartHeight - 7}
              textAnchor={idx === 0 ? 'start' : idx === xTicks.length - 1 ? 'end' : 'middle'}
              fontSize="10"
              fill="#6b7871"
            >
              {tick.label}
            </text>
          ))}
        </svg>

        <div className="trends-legend">
          <span className="trends-legend__item">
            <span className="trends-legend__swatch" />
            PM2.5 ({trendsData.unit}, {granularityLabel})
          </span>
          {showGuideline && (
            <span className="trends-legend__item">
              <span className="trends-legend__swatch trends-legend__swatch--ref" />
              WHO 24h daily-average guideline ({WHO_24H_DAILY_GUIDELINE} {trendsData.unit})
            </span>
          )}
        </div>
      </div>
    </Card>
  );
}
