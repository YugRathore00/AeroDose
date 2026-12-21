import { useState } from 'react';
import { Card } from '../../components/common/Card';
import { DemoBadge } from '../../components/common/DemoBadge';
import { ArrowRightIcon, InfoIcon } from '../../components/icons/Icons';
import { DEMO_LEARN_TOPICS } from '../../data/demoData';
import { useAirQualityTrends } from '../../hooks/useAirQualityTrends';
import { useSmogOlympics } from '../../hooks/useSmogOlympics';
import { AirQualityTrendsCard } from './components/AirQualityTrendsCard';
import { InhaledExposureCard } from './components/InhaledExposureCard';
import { LocalAirQualityCard } from './components/LocalAirQualityCard';
import { ModelledAirQualityCard } from './components/ModelledAirQualityCard';
import { SmogOlympicsCard } from './components/SmogOlympicsCard';
import './OverviewDashboard.css';

export function OverviewDashboard({
  activeNavId,
  onSelectNav,
  locationSession,
  airState,
  modelledState,
  onFocusSearch,
}) {
  const [trendPeriod, setTrendPeriod] = useState('24h');

  const activeStation = airState.data?.station ?? null;
  const activeSensorId =
    airState.data?.measurement?.sensor_id ?? activeStation?.pm25_sensor_id ?? null;
  const trendsState = useAirQualityTrends(activeSensorId, trendPeriod);
  const leaderboardState = useSmogOlympics();

  return (
    <div className="dashboard-content">
      <div className="demo-strip" role="note" aria-label="Telemetry status notice">
        <div className="demo-strip__left">
          <DemoBadge label="Partial Live" />
          <span>
            Your Air, Air Quality Trends, and Smog Olympics use live OpenAQ v3 telemetry via
            FastAPI; regional modelled context uses Copernicus CAMS Global separately; Your Exposure
            still uses a demo placeholder.
          </span>
        </div>
        <span className="demo-strip__right">&copy; OpenStreetMap contributors</span>
      </div>

      {activeNavId === 'overview' && (
        <div className="overview-stack">
          <LocalAirQualityCard
            locationSession={locationSession}
            airState={airState}
            onOpenDetails={() => onSelectNav('your-air')}
            onFocusSearch={onFocusSearch}
          />

          <ModelledAirQualityCard
            locationSession={locationSession}
            modelledState={modelledState}
            onOpenDetails={() => onSelectNav('your-air')}
          />

          <div className="overview-row">
            <SmogOlympicsCard
              leaderboardState={leaderboardState}
              onOpenLeaderboard={() => onSelectNav('smog-olympics')}
            />
            <AirQualityTrendsCard
              locationSession={locationSession}
              airState={airState}
              trendsState={trendsState}
              period={trendPeriod}
              onChangePeriod={setTrendPeriod}
              onOpenTrends={() => onSelectNav('air-quality-trends')}
            />
          </div>

          <div className="overview-row">
            <InhaledExposureCard onOpenCalculator={() => onSelectNav('your-exposure')} />

            <Card variant="advisory">
              <div className="advisory-head">
                <InfoIcon size={18} />
                <span>Measurement &amp; Exposure Notes</span>
              </div>
              <p className="compact-card-copy">
                Understand how PM2.5 stations report timestamps, how AQI standards differ, and how
                inhaled exposure differs from lung deposition.
              </p>
              <button
                type="button"
                className="advisory-link-btn"
                onClick={() => onSelectNav('learn')}
              >
                <span>Learn More</span>
                <ArrowRightIcon size={14} />
              </button>
            </Card>
          </div>
        </div>
      )}

      {activeNavId === 'your-air' && (
        <div className="focused-view">
          <div className="focused-view__bar">
            <button
              type="button"
              className="focused-view__back"
              onClick={() => onSelectNav('overview')}
            >
              ← Back to Overview
            </button>
          </div>
          <LocalAirQualityCard
            locationSession={locationSession}
            airState={airState}
            detailed
            onFocusSearch={onFocusSearch}
          />
          <ModelledAirQualityCard
            locationSession={locationSession}
            modelledState={modelledState}
            detailed
          />
        </div>
      )}

      {activeNavId === 'air-quality-trends' && (
        <div className="focused-view">
          <div className="focused-view__bar">
            <button
              type="button"
              className="focused-view__back"
              onClick={() => onSelectNav('overview')}
            >
              ← Back to Overview
            </button>
          </div>
          <AirQualityTrendsCard
            locationSession={locationSession}
            airState={airState}
            trendsState={trendsState}
            period={trendPeriod}
            onChangePeriod={setTrendPeriod}
            detailed
          />
        </div>
      )}

      {activeNavId === 'smog-olympics' && (
        <div className="focused-view">
          <div className="focused-view__bar">
            <button
              type="button"
              className="focused-view__back"
              onClick={() => onSelectNav('overview')}
            >
              ← Back to Overview
            </button>
          </div>
          <SmogOlympicsCard leaderboardState={leaderboardState} detailed />
        </div>
      )}

      {activeNavId === 'your-exposure' && (
        <div className="focused-view">
          <div className="focused-view__bar">
            <button
              type="button"
              className="focused-view__back"
              onClick={() => onSelectNav('overview')}
            >
              ← Back to Overview
            </button>
          </div>
          <InhaledExposureCard detailed />
        </div>
      )}

      {activeNavId === 'learn' && (
        <div className="focused-view">
          <div className="focused-view__bar">
            <button
              type="button"
              className="focused-view__back"
              onClick={() => onSelectNav('overview')}
            >
              ← Back to Overview
            </button>
          </div>
          <div className="learn-grid">
            {DEMO_LEARN_TOPICS.map((topic) => (
              <Card key={topic.title} title={topic.title}>
                <p className="learn-copy">{topic.body}</p>
              </Card>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
