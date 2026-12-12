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

const TOP_INSET = 12;
const BOTTOM_INSET = 8;
const PERIODS = [10, 25, 50, 100, 250, 500] as const;

function axisNumber(value: number): string {
  const rounded = Math.round(value * 10) / 10;
  if (Number.isInteger(rounded)) return rounded.toLocaleString('en-US');
  return rounded.toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
}

function bottomPct(value: number, axisMax: number): number {
  const t = axisMax > 0 ? Math.min(Math.max(value, 0), axisMax) / axisMax : 0;
  return BOTTOM_INSET + t * (100 - TOP_INSET - BOTTOM_INSET);
}

function periodX(period: number): number {
  const start = Math.log(10);
  const end = Math.log(500);
  const t = (Math.log(period) - start) / (end - start);
  return 2 + t * 96;
}

interface TowerMark {
  id: string;
  label: string;
  pct: number;
  priority: number;
  kind: 'zero' | 'attachment' | 'exhaustion' | 'return';
}

function placeMarks(marks: TowerMark[]): TowerMark[] {
  const sorted = [...marks].sort((a, b) => a.pct - b.pct || b.priority - a.priority);
  const placed: TowerMark[] = [];
  const minGap = 10;
  for (const mark of sorted) {
    let pct = mark.pct;
    const prev = placed[placed.length - 1];
    if (prev && pct - prev.pct < minGap) {
      const nudged = Math.min(96, prev.pct + minGap);
      if (nudged - prev.pct >= minGap - 0.1 && nudged - mark.pct <= 6) {
        pct = nudged;
      } else if (mark.priority > prev.priority) {
        placed.pop();
      } else {
        continue;
      }
    }
    placed.push({ ...mark, pct });
  }
  return placed;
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

  const peak = Math.max(quote.limit, ...points.map((point) => point.loss), 1);
  const yOfLoss = (loss: number) => 100 - bottomPct(loss, peak);
  const line = points
    .map((point, index) => {
      const x = periodX(point.period);
      const y = yOfLoss(point.loss);
      return `${index === 0 ? 'M' : 'L'} ${x.toFixed(1)} ${y.toFixed(1)}`;
    })
    .join(' ');
  const baseline = 100 - bottomPct(0, peak);
  const area = `${line} L ${periodX(500).toFixed(1)} ${baseline.toFixed(1)} L ${periodX(10).toFixed(1)} ${baseline.toFixed(1)} Z`;
  const yTicks = [0, peak / 2, peak].map((value) => ({
    value,
    label: axisNumber(value),
    pct: bottomPct(value, peak),
  }));

  const axisMax = Math.max(quote.attachment + quote.limit + quote.limit * 0.22, 1);
  const exhaustion = quote.attachment + quote.limit;
  const yOfGround = (value: number) => 100 - bottomPct(value, axisMax);
  const retentionY = yOfGround(quote.attachment);
  const limitY = yOfGround(exhaustion);
  const baseY = yOfGround(0);
  const towerMarks: TowerMark[] = [
    {
      id: 'attachment',
      label: quote.attachment <= 0.5 ? 'Attachment 0' : `Attachment ${axisNumber(quote.attachment)}`,
      pct: bottomPct(quote.attachment, axisMax),
      priority: 3,
      kind: 'attachment',
    },
    {
      id: 'exhaustion',
      label: `Exhaustion ${axisNumber(exhaustion)}`,
      pct: bottomPct(exhaustion, axisMax),
      priority: 3,
      kind: 'exhaustion',
    },
  ];
  if (quote.attachment > 0.5) {
    towerMarks.push({
      id: 'zero',
      label: '0',
      pct: bottomPct(0, axisMax),
      priority: 1,
      kind: 'zero',
    });
  }
  const above: string[] = [];
  const returnMarks: Array<{ id: string; value: number; label: string }> = [
    { id: 'rp100', value: quote.groundUpAt100, label: '1-in-100' },
    { id: 'rp250', value: quote.groundUpAt250, label: '1-in-250' },
  ];
  for (const mark of returnMarks) {
    if (mark.value <= axisMax + 0.5) {
      towerMarks.push({
        id: mark.id,
        label: mark.label,
        pct: bottomPct(mark.value, axisMax),
        priority: 2,
        kind: 'return',
      });
    } else {
      above.push(mark.label);
    }
  }
  const placedMarks = placeMarks(towerMarks);
  const aboveNote =
    above.length === 0
      ? null
      : above.length === 1
        ? `${above[0]} ground-up loss is above this window.`
        : `${above[0]} and ${above[1]} ground-up loss are above this window.`;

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
        <div className="instrument">
          <div className="tower-panel">
            <p className="axis-name">Ground-up loss</p>
            <div className="tower-plot">
              <div className="scale-col">
                {placedMarks.map((mark) => (
                  <span key={mark.id} className={`scale-label mark-${mark.kind}`} style={{ bottom: `${mark.pct}%` }}>
                    {mark.label}
                  </span>
                ))}
              </div>
              <div className="plot-svg-wrap">
                <svg className="instrument-svg" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
                  <rect x="22" y={retentionY} width="56" height={Math.max(0, baseY - retentionY)} fill="#14383c" />
                  <rect x="22" y={limitY} width="56" height={Math.max(0, retentionY - limitY)} fill="#1eb5a6" />
                  <rect x="22" y={limitY} width="56" height={Math.max(0, baseY - limitY)} fill="none" className="even-stroke" stroke="#2f6f68" />
                  {towerMarks
                    .filter((mark) => mark.kind !== 'zero')
                    .map((mark) => (
                      <line
                        key={mark.id}
                        x1="4"
                        x2="90"
                        y1={100 - mark.pct}
                        y2={100 - mark.pct}
                        className="even-stroke"
                        stroke={mark.kind === 'return' ? '#f4fffd' : '#7ef0e4'}
                        strokeDasharray={mark.kind === 'return' ? '3 3' : undefined}
                      />
                    ))}
                </svg>
              </div>
            </div>
            <p className="axis-unit">USD millions</p>
            {aboveNote ? <p className="window-note">{aboveNote}</p> : null}
          </div>
          <div className="curve-panel">
            <p className="axis-name">Layer payment</p>
            <div className="curve-plot">
              <div className="y-scale">
                {yTicks.map((tick) => (
                  <span key={tick.label} className="y-tick" style={{ bottom: `${tick.pct}%` }}>
                    {tick.label}
                  </span>
                ))}
              </div>
              <div className="plot-svg-wrap">
                <svg className="instrument-svg" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
                  {yTicks.map((tick) => (
                    <line
                      key={tick.label}
                      x1="0"
                      x2="100"
                      y1={100 - tick.pct}
                      y2={100 - tick.pct}
                      className="even-stroke"
                      stroke="#245e58"
                    />
                  ))}
                  {PERIODS.map((period) => (
                    <line
                      key={period}
                      x1={periodX(period)}
                      x2={periodX(period)}
                      y1={baseline}
                      y2={baseline + 2.4}
                      className="even-stroke"
                      stroke="#7ef0e4"
                    />
                  ))}
                  <path d={area} fill="rgba(30, 181, 166, 0.22)" />
                  <path d={line} fill="none" className="even-stroke curve-line" stroke="#7ef0e4" strokeLinejoin="round" strokeLinecap="round" />
                </svg>
              </div>
              <div className="x-axis">
                {PERIODS.map((period) => {
                  const x = periodX(period);
                  const align = x < 14 ? 'start' : x > 72 ? 'end' : 'mid';
                  return (
                    <span
                      key={period}
                      className={`x-tick x-tick-${align}`}
                      style={{ left: `${x}%` }}
                      aria-label={`1-in-${period}`}
                    >
                      {period}
                    </span>
                  );
                })}
              </div>
            </div>
            <p className="axis-unit">Return period, 1 in N. USD millions.</p>
          </div>
        </div>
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
