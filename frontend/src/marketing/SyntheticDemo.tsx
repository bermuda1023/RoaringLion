import { useEffect, useId, useRef, useState } from 'react';
import {
  ADJUSTED_LOADS,
  DEFAULT_ATTACHMENT,
  DEFAULT_LIMIT,
  PERILS,
  curvePoints,
  formatMillions,
  layerReadout,
  quoteLayer,
  severityFactor,
  type PerilId,
  type RiskView,
} from './syntheticBook';

interface SyntheticDemoProps {
  onClose: () => void;
}

function axisX(period: number, left: number, width: number): number {
  const start = Math.log(10);
  const end = Math.log(500);
  return left + ((Math.log(period) - start) / (end - start)) * width;
}

export function SyntheticDemo({ onClose }: SyntheticDemoProps) {
  const titleId = useId();
  const perilLabelId = useId();
  const viewLabelId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const [perilId, setPerilId] = useState<PerilId>('WS');
  const [view, setView] = useState<RiskView>('UNADJUSTED');
  const [attachment, setAttachment] = useState(DEFAULT_ATTACHMENT);
  const [limit, setLimit] = useState(DEFAULT_LIMIT);

  const spec = PERILS.find((peril) => peril.id === perilId) ?? PERILS[0];
  const quote = quoteLayer(spec, attachment, limit, view);
  const readout = layerReadout(quote);
  const points = curvePoints(spec, attachment, limit, view);
  const factorText = severityFactor('ADJUSTED').toFixed(3);

  useEffect(() => {
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    dialogRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key !== 'Tab') return;
      const root = dialogRef.current;
      if (!root) return;
      const focusable = [...root.querySelectorAll<HTMLElement>('button, input, [href]')]
        .filter((node) => !node.hasAttribute('disabled'));
      if (focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && active === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener('keydown', onKey);
    };
  }, [onClose]);

  const plotLeft = 250;
  const plotWidth = 560;
  const plotTop = 28;
  const plotHeight = 250;
  const peak = Math.max(quote.limit, ...points.map((point) => point.loss), 1);
  const yOfLoss = (loss: number) => plotTop + plotHeight - (loss / peak) * plotHeight;
  const line = points
    .map((point, index) => {
      const x = axisX(point.period, plotLeft, plotWidth);
      const y = yOfLoss(point.loss);
      return `${index === 0 ? 'M' : 'L'} ${x.toFixed(1)} ${y.toFixed(1)}`;
    })
    .join(' ');
  const area = `${line} L ${axisX(500, plotLeft, plotWidth).toFixed(1)} ${(plotTop + plotHeight).toFixed(1)} L ${axisX(10, plotLeft, plotWidth).toFixed(1)} ${(plotTop + plotHeight).toFixed(1)} Z`;

  const towerTop = 28;
  const towerHeight = 250;
  const towerBottom = towerTop + towerHeight;
  const axisMax = Math.max(quote.attachment + quote.limit + quote.limit * 0.22, 1);
  const yOfGround = (value: number) => {
    const clamped = Math.min(Math.max(0, value), axisMax);
    return towerBottom - (clamped / axisMax) * towerHeight;
  };
  const retentionTop = yOfGround(quote.attachment);
  const limitTop = yOfGround(quote.attachment + quote.limit);

  return (
    <div className="demo-backdrop" onMouseDown={onClose}>
      <div
        className="demo-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        ref={dialogRef}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="demo-top">
          <h2 id={titleId}>Try a synthetic layer</h2>
          <button type="button" className="kh-close" onClick={onClose}>
            Close
          </button>
        </div>
        <p>
          A fictional coastal programme. Figures are the expected payment on the largest event in a year.
          This is not a vendor model, not a quote, and nothing is saved.
        </p>
        <div className="control-row">
          <div className="control">
            <div className="control-label" id={perilLabelId}>
              Peril
            </div>
            <div className="seg" role="radiogroup" aria-labelledby={perilLabelId}>
              {PERILS.map((peril) => (
                <label key={peril.id}>
                  <input
                    type="radio"
                    name="synthetic-peril"
                    value={peril.id}
                    checked={perilId === peril.id}
                    onChange={() => setPerilId(peril.id)}
                  />
                  {peril.label}
                </label>
              ))}
            </div>
          </div>
          <div className="control">
            <div className="control-label" id={viewLabelId}>
              View of risk
            </div>
            <div className="seg" role="radiogroup" aria-labelledby={viewLabelId}>
              {(['UNADJUSTED', 'ADJUSTED'] as const).map((option) => (
                <label key={option}>
                  <input
                    type="radio"
                    name="synthetic-view"
                    value={option}
                    checked={view === option}
                    onChange={() => setView(option)}
                  />
                  {option === 'UNADJUSTED' ? 'Unadjusted' : 'Adjusted'}
                </label>
              ))}
            </div>
          </div>
        </div>
        {view === 'ADJUSTED' ? (
          <p>
            Adjusted multiplies ground-up loss by growth {ADJUSTED_LOADS.growth.toFixed(2)}, insurance-to-value{' '}
            {ADJUSTED_LOADS.itv.toFixed(2)}, and loss-adjustment expense {ADJUSTED_LOADS.lae.toFixed(2)} before the
            layer responds. The severity factor is {factorText}.
          </p>
        ) : null}
        <svg className="instrument-svg" viewBox="0 0 860 320" aria-hidden="true">
          <rect x="64" y={retentionTop} width="78" height={Math.max(0, towerBottom - retentionTop)} fill="#14383c" />
          <rect x="64" y={limitTop} width="78" height={Math.max(0, retentionTop - limitTop)} fill="#1eb5a6" />
          <rect x="64" y={towerTop} width="78" height={towerHeight} fill="none" stroke="#2f6f68" strokeWidth="1.5" />
          <line
            x1="52"
            x2="154"
            y1={yOfGround(quote.groundUpAt100)}
            y2={yOfGround(quote.groundUpAt100)}
            stroke="#e7f7f4"
            strokeWidth="1.6"
          />
          <line
            x1="52"
            x2="154"
            y1={yOfGround(quote.groundUpAt250)}
            y2={yOfGround(quote.groundUpAt250)}
            stroke="#7ef0e4"
            strokeWidth="1.4"
            strokeDasharray="4 4"
          />
          <path d={area} fill="rgba(30, 181, 166, 0.2)" />
          <path d={line} fill="none" stroke="#7ef0e4" strokeWidth="2.6" strokeLinejoin="round" strokeLinecap="round" />
          <line x1={plotLeft} x2={plotLeft + plotWidth} y1={plotTop + plotHeight} y2={plotTop + plotHeight} stroke="#245e58" />
        </svg>
        <div className="slider-row">
          <label className="slider">
            <span id="attachment-label">Attachment</span>
            <input
              type="range"
              min={0}
              max={400}
              step={5}
              value={attachment}
              aria-labelledby="attachment-label"
              onChange={(event) => setAttachment(Number(event.target.value))}
            />
            <span aria-hidden="true">{formatMillions(attachment)} million</span>
          </label>
          <label className="slider">
            <span id="limit-label">Limit</span>
            <input
              type="range"
              min={20}
              max={400}
              step={5}
              value={limit}
              aria-labelledby="limit-label"
              onChange={(event) => setLimit(Number(event.target.value))}
            />
            <span aria-hidden="true">{formatMillions(limit)} million</span>
          </label>
        </div>
        <p className="readout" aria-live="polite">
          {readout}
        </p>
      </div>
    </div>
  );
}
