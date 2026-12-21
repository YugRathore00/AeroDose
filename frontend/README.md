# AeroDose Frontend

React + Vite (JavaScript) web interface for AeroDose. It connects to the FastAPI backend for live OpenAQ ground-station PM2.5 readings, historical trends, cached Smog Olympics snapshots, and Copernicus CAMS Global modelled regional estimates.

Manual location search uses Photon (OpenStreetMap-based geocoding) with `© OpenStreetMap contributors` attribution. All OpenAQ and CAMS requests go through the AeroDose backend—no API keys are stored in the frontend.

## Structure

- `public/` — Static public assets
- `src/components/` — Reusable UI components (`Sidebar`, `Header`, `LocationSearch`, `Card`, `Icons`)
- `src/data/` — Navigation configuration and demo placeholder data (used only by the preview `Your Exposure` card and `Learn` section)
- `src/features/dashboard/` — Dashboard layout and cards (`LocalAirQualityCard`, `ModelledAirQualityCard`, `AirQualityTrendsCard`, `SmogOlympicsCard`, `InhaledExposureCard`)
- `src/hooks/` — Data-fetching and location hooks (`useLocationSession`, `useLocalAirQuality`, `useModelledAirQuality`, `useAirQualityTrends`, `useSmogOlympics`)
- `src/services/` — Backend API client (`airQualityApi.js`) and Photon geocoding client (`geocodingApi.js`)
- `src/styles/` — CSS design tokens (`tokens.css`) and global base styles (`global.css`)

## Environment Configuration

The API client reads one optional Vite environment variable:

- `VITE_API_BASE_URL` — Base URL for the FastAPI backend (for example, `https://api.example.com`).
  - Leave unset (or empty) during local development: `vite.config.js` automatically proxies `/api` requests to `http://127.0.0.1:8000`.
  - Leave empty in the Docker Compose setup: Nginx proxies `/api` requests on the same origin.

## Setup & Commands

```powershell
cd frontend
npm ci
```

- `npm run dev` — Start the Vite development server (`http://localhost:5173`, proxies `/api` to `http://127.0.0.1:8000`)
- `npm run lint` — Run Oxlint
- `npm run build` — Build the production bundle into `dist/`
- `npm run preview` — Preview the production build locally
