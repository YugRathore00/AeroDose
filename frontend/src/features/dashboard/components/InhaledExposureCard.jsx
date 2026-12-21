import { Card } from '../../../components/common/Card';
import { ArrowRightIcon } from '../../../components/icons/Icons';
import { DEMO_EXPOSURE } from '../../../data/demoData';
import './DashboardCards.css';

export function InhaledExposureCard({ detailed = false, onOpenCalculator }) {
  const {
    homepageIntro,
    formula,
    activityLabel,
    concentrationC,
    ventilationVE,
    durationT,
    inhaledMassD,
    scientificNote,
  } = DEMO_EXPOSURE;

  if (!detailed) {
    return (
      <Card title="Your Exposure" subtitle="Personal PM2.5 inhaled-dose calculator">
        <p className="compact-card-copy">{homepageIntro}</p>
        <button type="button" className="primary-cta-btn" onClick={onOpenCalculator}>
          <span>Open Calculator</span>
          <ArrowRightIcon size={15} />
        </button>
      </Card>
    );
  }

  return (
    <Card
      title="Your Exposure"
      subtitle={activityLabel}
      footer={
        <>
          <span>Transparent mass-balance model</span>
          <span>Interactive inputs coming in next milestone</span>
        </>
      }
    >
      <div className="exposure-formula">
        <span className="exposure-formula__label">Inhaled-Mass Formula</span>
        <span className="exposure-formula__eq mono">{formula}</span>
      </div>

      <div className="exposure-inputs">
        <div className="exposure-param">
          <p className="exposure-param__symbol mono">C · PM2.5</p>
          <p className="exposure-param__value tabular-nums">{concentrationC.toFixed(1)} µg/m³</p>
          <p className="exposure-param__desc">Ambient concentration</p>
        </div>

        <div className="exposure-param">
          <p className="exposure-param__symbol mono">V̇E · Ventilation</p>
          <p className="exposure-param__value tabular-nums">{ventilationVE.toFixed(3)} m³/min</p>
          <p className="exposure-param__desc">Minute ventilation</p>
        </div>

        <div className="exposure-param">
          <p className="exposure-param__symbol mono">t · Duration</p>
          <p className="exposure-param__value tabular-nums">{durationT} min</p>
          <p className="exposure-param__desc">Exposure interval</p>
        </div>
      </div>

      <div className="exposure-result">
        <span className="exposure-result__label">Estimated Inhaled Mass (D)</span>
        <span className="exposure-result__value tabular-nums">{inhaledMassD.toFixed(2)} µg</span>
      </div>

      <p className="exposure-disclaimer">{scientificNote}</p>
    </Card>
  );
}
