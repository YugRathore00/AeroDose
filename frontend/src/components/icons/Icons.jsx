function IconBase({ children, size = 18, className = '' }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      aria-hidden="true"
    >
      {children}
    </svg>
  );
}

export function BrandMark({ size = 28 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 28 28" fill="none" aria-hidden="true">
      <circle cx="14" cy="14" r="12" fill="#1e563f" stroke="#53b482" strokeWidth="1.4" />
      <path
        d="M8.5 17.5C8.5 11.5 13 8 19.5 8C19.5 14.5 16 19 10 19"
        fill="#3ea66f"
        fillOpacity="0.35"
        stroke="#8ce0b3"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path d="M9 18.5c2.2-2.2 4.8-4.2 8-5.5" stroke="#d8f5e5" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

export function OverviewIcon(props) {
  return (
    <IconBase {...props}>
      <rect x="3" y="3" width="7" height="7" rx="1.5" />
      <rect x="14" y="3" width="7" height="7" rx="1.5" />
      <rect x="3" y="14" width="7" height="7" rx="1.5" />
      <rect x="14" y="14" width="7" height="7" rx="1.5" />
    </IconBase>
  );
}

export function AirIcon(props) {
  return (
    <IconBase {...props}>
      <path d="M3 8h11a3 3 0 1 0-3-3" />
      <path d="M3 13h15a3 3 0 1 1-3 3" />
      <path d="M3 18h8a2.5 2.5 0 1 1-2.5 2.5" />
    </IconBase>
  );
}

export function LeaderboardIcon(props) {
  return (
    <IconBase {...props}>
      <path d="M4 20V11h4v9" />
      <path d="M10 20V5h4v15" />
      <path d="M16 20v-7h4v7" />
      <path d="M2 20h20" />
    </IconBase>
  );
}

export function TrendsIcon(props) {
  return (
    <IconBase {...props}>
      <path d="M3 3v18h18" />
      <path d="m7 15 4-4 3 3 6-7" />
      <circle cx="20" cy="7" r="1.5" fill="currentColor" stroke="none" />
    </IconBase>
  );
}

export function ExposureIcon(props) {
  return (
    <IconBase {...props}>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5v4.5l3 2" />
    </IconBase>
  );
}

export function LearnIcon(props) {
  return (
    <IconBase {...props}>
      <path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v16H6.5A2.5 2.5 0 0 0 4 21.5z" />
      <path d="M4 5.5v16" />
      <path d="M8.5 7.5h7M8.5 11.5h5" />
    </IconBase>
  );
}

export function SearchIcon(props) {
  return (
    <IconBase {...props}>
      <circle cx="11" cy="11" r="7" />
      <path d="m20 20-3.5-3.5" />
    </IconBase>
  );
}

export function CalendarIcon(props) {
  return (
    <IconBase {...props}>
      <rect x="3" y="5" width="18" height="16" rx="2" />
      <path d="M16 3v4M8 3v4M3 10h18" />
    </IconBase>
  );
}

export function MenuIcon(props) {
  return (
    <IconBase {...props}>
      <path d="M4 7h16M4 12h16M4 17h16" />
    </IconBase>
  );
}

export function CloseIcon(props) {
  return (
    <IconBase {...props}>
      <path d="M6 6l12 12M18 6 6 18" />
    </IconBase>
  );
}

export function StationIcon(props) {
  return (
    <IconBase {...props}>
      <path d="M12 21v-8" />
      <circle cx="12" cy="10" r="2.2" />
      <path d="M7.5 14.5a6.5 6.5 0 0 1 0-9" />
      <path d="M16.5 5.5a6.5 6.5 0 0 1 0 9" />
      <path d="M8.5 21h7" />
    </IconBase>
  );
}

export function ArrowRightIcon(props) {
  return (
    <IconBase {...props}>
      <path d="M5 12h14" />
      <path d="m13 6 6 6-6 6" />
    </IconBase>
  );
}

export function InfoIcon(props) {
  return (
    <IconBase {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 16v-4" />
      <circle cx="12" cy="8" r="0.8" fill="currentColor" stroke="none" />
    </IconBase>
  );
}

export function MapPinIcon(props) {
  return (
    <IconBase {...props}>
      <path d="M12 21s-6.5-5.6-6.5-11a6.5 6.5 0 1 1 13 0c0 5.4-6.5 11-6.5 11z" />
      <circle cx="12" cy="10" r="2.2" />
    </IconBase>
  );
}

export function CrosshairIcon(props) {
  return (
    <IconBase {...props}>
      <circle cx="12" cy="12" r="7" />
      <circle cx="12" cy="12" r="2" />
      <path d="M12 2v3M12 19v3M2 12h3M19 12h3" />
    </IconBase>
  );
}

const NAV_ICON_MAP = {
  overview: OverviewIcon,
  'your-air': AirIcon,
  'smog-olympics': LeaderboardIcon,
  'air-quality-trends': TrendsIcon,
  'your-exposure': ExposureIcon,
  learn: LearnIcon,
};

export function NavIcon({ id, size = 18 }) {
  const Icon = NAV_ICON_MAP[id] || OverviewIcon;
  return <Icon size={size} />;
}
