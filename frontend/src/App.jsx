import { useCallback, useRef, useState } from 'react';
import { Header } from './components/Header/Header';
import { Sidebar } from './components/Sidebar/Sidebar';
import { NAV_ITEMS } from './data/demoData';
import { OverviewDashboard } from './features/dashboard/OverviewDashboard';
import { useLocalAirQuality } from './hooks/useLocalAirQuality';
import { useLocationSession } from './hooks/useLocationSession';
import { useModelledAirQuality } from './hooks/useModelledAirQuality';
import './App.css';

export function App() {
  const [activeNavId, setActiveNavId] = useState('overview');
  const [isMobileMenuOpen, setIsMobileMenuOpen] = useState(false);
  const searchInputRef = useRef(null);

  const locationSession = useLocationSession();
  const airState = useLocalAirQuality(locationSession.activeLocation);
  const modelledState = useModelledAirQuality(locationSession.activeLocation);

  const activeItem = NAV_ITEMS.find((item) => item.id === activeNavId) || NAV_ITEMS[0];

  const handleFocusSearch = useCallback(() => {
    searchInputRef.current?.focus();
  }, []);

  return (
    <div className="app-shell">
      <Sidebar
        navItems={NAV_ITEMS}
        activeNavId={activeNavId}
        onSelectNav={setActiveNavId}
        isOpen={isMobileMenuOpen}
        onClose={() => setIsMobileMenuOpen(false)}
      />

      <div className="app-shell__main">
        <Header
          title={activeItem.label}
          onOpenMenu={() => setIsMobileMenuOpen(true)}
          locationSession={locationSession}
          onSelectLocation={locationSession.selectManualLocation}
          onUseMyLocation={locationSession.retryGpsDetection}
          searchInputRef={searchInputRef}
        />

        <main className="app-shell__content">
          <OverviewDashboard
            activeNavId={activeNavId}
            onSelectNav={setActiveNavId}
            locationSession={locationSession}
            airState={airState}
            modelledState={modelledState}
            onFocusSearch={handleFocusSearch}
          />
        </main>
      </div>
    </div>
  );
}

export default App;
