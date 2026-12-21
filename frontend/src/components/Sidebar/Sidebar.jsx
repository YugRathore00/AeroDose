import { BrandMark, CloseIcon, NavIcon } from '../icons/Icons';
import './Sidebar.css';

export function Sidebar({ navItems, activeNavId, onSelectNav, isOpen, onClose }) {
  return (
    <>
      <div
        className={`sidebar-backdrop ${isOpen ? 'sidebar-backdrop--open' : ''}`}
        onClick={onClose}
        aria-hidden="true"
      />

      <aside className={`sidebar ${isOpen ? 'sidebar--open' : ''}`} aria-label="Primary navigation">
        <div className="sidebar__brand-row">
          <div className="sidebar__brand">
            <BrandMark size={28} />
            <div className="sidebar__brand-text">
              <span className="sidebar__title">AeroDose</span>
              <span className="sidebar__tagline">Environmental Observatory</span>
            </div>
          </div>

          <button
            type="button"
            className="sidebar__close-btn"
            onClick={onClose}
            aria-label="Close navigation menu"
          >
            <CloseIcon size={18} />
          </button>
        </div>

        <nav className="sidebar__nav">
          <ul className="sidebar__list">
            {navItems.map((item) => {
              const isActive = item.id === activeNavId;

              return (
                <li key={item.id}>
                  <button
                    type="button"
                    className={`sidebar__link ${isActive ? 'sidebar__link--active' : ''}`}
                    onClick={() => {
                      onSelectNav(item.id);
                      onClose();
                    }}
                    aria-current={isActive ? 'page' : undefined}
                  >
                    <span className="sidebar__icon">
                      <NavIcon id={item.id} size={18} />
                    </span>
                    <span>{item.label}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        </nav>

        <div className="sidebar__footer">
          <p className="sidebar__footer-label">Temporary Foundation</p>
          <p className="sidebar__footer-note">
            Observatory layout preview. Final visual identity not yet selected.
          </p>
        </div>
      </aside>
    </>
  );
}
