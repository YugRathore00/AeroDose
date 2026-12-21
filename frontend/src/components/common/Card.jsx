import { ArrowRightIcon } from '../icons/Icons';
import './Card.css';

export function Card({
  title,
  subtitle,
  actionLabel,
  onAction,
  variant = 'default',
  footer,
  children,
  className = '',
}) {
  const variantClass = variant === 'advisory' ? 'obs-card--advisory' : '';

  return (
    <section className={`obs-card ${variantClass} ${className}`.trim()}>
      {(title || actionLabel) && (
        <header className="obs-card__header">
          <div className="obs-card__title-group">
            {title && <h2 className="obs-card__title">{title}</h2>}
            {subtitle && <p className="obs-card__subtitle">{subtitle}</p>}
          </div>

          {actionLabel && onAction && (
            <button type="button" className="obs-card__action" onClick={onAction}>
              <span>{actionLabel}</span>
              <ArrowRightIcon size={14} />
            </button>
          )}
        </header>
      )}

      <div className="obs-card__body">{children}</div>

      {footer && <footer className="obs-card__footer">{footer}</footer>}
    </section>
  );
}
