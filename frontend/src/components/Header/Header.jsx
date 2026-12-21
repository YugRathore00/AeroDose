import { useState } from 'react';
import { CalendarIcon, MapPinIcon, MenuIcon } from '../icons/Icons';
import { LocationSearch } from './LocationSearch';
import './Header.css';

function formatCurrentDate(date) {
  return new Intl.DateTimeFormat('en-US', {
    weekday: 'short',
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  }).format(date);
}

export function Header({
  title,
  onOpenMenu,
  locationSession,
  onSelectLocation,
  onUseMyLocation,
  searchInputRef,
}) {
  const [today] = useState(() => new Date());
  const isoDate = today.toISOString().slice(0, 10);

  let locationSummary = 'No location selected';
  if (locationSession.locationStatus === 'detecting') {
    locationSummary = 'Detecting location...';
  } else if (locationSession.activeLocation) {
    locationSummary = locationSession.activeLocation.label;
  }

  return (
    <header className="top-header">
      <div className="top-header__left">
        <button
          type="button"
          className="top-header__menu-btn"
          onClick={onOpenMenu}
          aria-label="Open navigation menu"
        >
          <MenuIcon size={20} />
        </button>

        <div className="top-header__heading-group">
          <h1 className="top-header__title">{title}</h1>
          <span className="top-header__location-pill" title={locationSummary}>
            <MapPinIcon size={13} />
            <span className="top-header__location-text">{locationSummary}</span>
          </span>
        </div>
      </div>

      <div className="top-header__right">
        <LocationSearch
          onSelectLocation={onSelectLocation}
          onUseMyLocation={onUseMyLocation}
          inputRef={searchInputRef}
        />

        <div className="top-header__date" title="Current local date">
          <CalendarIcon size={15} />
          <time dateTime={isoDate} className="tabular-nums">
            {formatCurrentDate(today)}
          </time>
        </div>
      </div>
    </header>
  );
}
