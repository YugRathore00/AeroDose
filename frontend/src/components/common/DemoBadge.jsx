import './DemoBadge.css';

export function DemoBadge({ label = 'Demo Data' }) {
  return (
    <span className="demo-badge" title="Placeholder demonstration data — no live API connected">
      <span className="demo-badge__dot" aria-hidden="true" />
      {label}
    </span>
  );
}
