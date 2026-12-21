/**
 * Explicitly labelled DEMO placeholder dataset.
 * No live OpenAQ v3 or backend APIs are connected yet.
 */

export const NAV_ITEMS = [
  {
    id: 'overview',
    label: 'Overview',
  },
  {
    id: 'your-air',
    label: 'Your Air',
  },
  {
    id: 'smog-olympics',
    label: 'Smog Olympics',
  },
  {
    id: 'air-quality-trends',
    label: 'Air Quality Trends',
  },
  {
    id: 'your-exposure',
    label: 'Your Exposure',
  },
  {
    id: 'learn',
    label: 'Learn',
  },
];

export const DEMO_SMOG_OLYMPICS = {
  standardNote: 'Ranked by PM2.5 (µg/m³) · US EPA PM2.5 AQI',
  updatedAt: '2026-12-14 · 22:00 IST',
  entries: [
    {
      rank: 1,
      city: 'Lahore, Pakistan',
      station: 'Gulberg Reference Mast',
      pm25: 142.6,
      aqi: 196,
      band: 'poor',
    },
    {
      rank: 2,
      city: 'New Delhi, India',
      station: 'Anand Vihar Station',
      pm25: 98.3,
      aqi: 173,
      band: 'poor',
    },
    {
      rank: 3,
      city: 'Dhaka, Bangladesh',
      station: 'Darus Salam Monitor',
      pm25: 61.5,
      aqi: 154,
      band: 'poor',
    },
    {
      rank: 4,
      city: 'Jakarta, Indonesia',
      station: 'Central Basin Sensor',
      pm25: 34.2,
      aqi: 98,
      band: 'moderate',
    },
    {
      rank: 5,
      city: 'Zurich, Switzerland',
      station: 'Kaserne Urban Station',
      pm25: 11.8,
      aqi: 49,
      band: 'good',
    },
  ],
};

export const DEMO_EXPOSURE = {
  homepageIntro:
    'Estimate your personal PM2.5 inhaled mass based on local concentration, breathing rate, and time spent outdoors.',
  formula: 'D = C × V̇E × t',
  activityLabel: 'Light walking outdoors (Demo preset)',
  concentrationC: 18.4,
  ventilationVE: 0.015,
  durationT: 45,
  // 18.4 * 0.015 * 45 = 12.42 µg
  inhaledMassD: 12.42,
  scientificNote:
    'Estimates particulate mass inhaled into the airways during the stated interval. This is not deposited or retained lung mass and is not a medical prediction.',
};

export const DEMO_LEARN_TOPICS = [
  {
    title: 'Inhaled Mass Formula (D = C × V̇E × t)',
    body: 'Inhaled particulate mass (D, in µg) equals ambient PM2.5 concentration (C, in µg/m³) multiplied by minute ventilation (V̇E, in m³/min) and exposure duration (t, in minutes). It estimates mass drawn into the airways—not deposited or retained lung mass.',
  },
  {
    title: 'Monitoring Stations & Freshness',
    body: 'Every air-quality measurement must name its monitoring station, record timestamp, and clearly mark stale or unavailable data rather than presenting outdated readings as current.',
  },
  {
    title: 'AQI Standard Transparency',
    body: 'AQI scales vary across countries. AeroDose always identifies the calculation standard alongside any AQI figure (for example, US EPA PM2.5 AQI).',
  },
];
