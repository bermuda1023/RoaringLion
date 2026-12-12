import {
  PERILS,
  curvePoints,
  storyHedgeRecovery,
  type RiskView,
} from './syntheticBook';

function ramp(value: number, start: number, end: number): number {
  if (value <= start) return 0;
  if (value >= end) return 1;
  const t = (value - start) / (end - start);
  return t * t * (3 - 2 * t);
}

function spiralPath(cx: number, cy: number): string {
  let path = `M ${cx.toFixed(1)} ${cy.toFixed(1)}`;
  for (let step = 1; step <= 48; step += 1) {
    const angle = step * 0.42;
    const radius = 3 + step * 2.55;
    const x = cx + Math.cos(angle) * radius;
    const y = cy + Math.sin(angle) * radius * 0.7;
    path += ` L ${x.toFixed(1)} ${y.toFixed(1)}`;
  }
  return path;
}

const CELLS: ReadonlyArray<readonly [number, number, number, number]> = [
  [648, 138, 44, 28],
  [706, 156, 50, 26],
  [768, 196, 42, 30],
  [674, 198, 46, 26],
  [734, 236, 54, 28],
  [656, 252, 38, 26],
  [712, 286, 48, 26],
  [778, 268, 40, 32],
];

export function CatastropheStage({
  t,
  label,
  anchor = 'middle',
}: {
  t: number;
  label: string;
  anchor?: 'middle' | 'end';
}) {
  const progress = Math.min(1, Math.max(0, t));
  const cx = 210 + progress * 250;
  const cy = 300 - progress * 36;
  const cellOpacity = 0.12 + 0.8 * ramp(progress, 0.22, 0.5);
  const ribbon = ramp(progress, 0.48, 0.68);
  const tails = ramp(progress, 0.7, 0.94);
  const stormOpacity = 1 - 0.4 * tails;

  return (
    <svg
      className="stage-svg"
      viewBox="0 0 960 540"
      preserveAspectRatio={anchor === 'end' ? 'xMidYMax meet' : 'xMidYMid meet'}
      role="img"
      aria-label={label}
    >
      <g fill="none" stroke="#1eb5a6" strokeWidth="1.25">
        {[0, 1, 2, 3, 4, 5].map((band) => (
          <path
            key={band}
            strokeOpacity={0.14 + band * 0.035}
            d={`M0 ${78 + band * 48} C 160 ${62 + band * 50}, 280 ${96 + band * 42}, 420 ${80 + band * 46} S 700 ${58 + band * 52}, 960 ${86 + band * 44}`}
          />
        ))}
      </g>
      <path
        fill="#10383c"
        d="M600 28C710 52 668 142 770 198C852 244 812 312 878 382C928 436 836 524 708 512C604 500 528 430 552 332C574 242 486 168 534 86C556 42 548 16 600 28Z"
      />
      <path
        d="M120 340C210 300 280 286 360 250C450 210 520 196 640 168"
        fill="none"
        stroke="#7ef0e4"
        strokeWidth="2.25"
        strokeLinecap="round"
        strokeDasharray="560"
        strokeDashoffset={560 * (1 - Math.min(1, progress / 0.58))}
        opacity={0.35 + 0.65 * Math.min(1, progress / 0.4)}
      />
      <g opacity={stormOpacity}>
        <path d={spiralPath(cx, cy)} fill="none" stroke="#e7f7f4" strokeWidth="1.7" strokeLinecap="round" />
        <circle cx={cx} cy={cy} r="3.2" fill="#e7f7f4" />
      </g>
      <g opacity={cellOpacity}>
        {CELLS.map(([x, y, w, h]) => (
          <rect key={`${x}-${y}`} x={x} y={y} width={w} height={h} rx="5" fill="#1eb5a6" />
        ))}
      </g>
      <g opacity={ribbon}>
        <rect x="72" y="468" width="816" height="40" rx="20" fill="#0c2c30" />
        <rect x="84" y="476" width="210" height="24" rx="12" fill="#16383c" />
        <rect x="300" y="476" width="340" height="24" rx="12" fill="#1eb5a6" />
        <rect x="648" y="476" width="224" height="24" rx="12" fill="#0e2428" stroke="#2f6f68" />
      </g>
      <g opacity={tails} fill="none" strokeLinecap="round">
        <path d="M78 430C170 424 250 400 330 368C410 336 470 292 548 236" stroke="#d5f3ee" strokeWidth="2.4" />
        <path d="M78 430C176 426 268 418 352 404C430 390 490 372 548 348" stroke="#7ef0e4" strokeWidth="2.6" />
      </g>
    </svg>
  );
}

function chartGeometry(
  values: number[],
  width: number,
  height: number,
  pad: number,
  peak: number,
): string {
  const top = Math.max(peak, 1);
  return values
    .map((value, index) => {
      const x = pad + (index / Math.max(values.length - 1, 1)) * (width - pad * 2);
      const y = height - pad - (value / top) * (height - pad * 2);
      return `${index === 0 ? 'M' : 'L'} ${x.toFixed(1)} ${y.toFixed(1)}`;
    })
    .join(' ');
}

export function ViewCurves() {
  const wind = PERILS[0];
  const periods = [10, 25, 50, 100, 250, 500];
  const unadjusted = periods.map((period) => {
    const factor = 1;
    return factor * wind.scale * (Math.pow(period, 1 / wind.shape) - 1);
  });
  const adjusted = unadjusted.map((value) => value * 1.08 * 1.05 * 1.04);
  const width = 640;
  const height = 300;
  const pad = 18;
  const peak = Math.max(...adjusted, 1);
  const yOf = (value: number) => height - pad - (value / peak) * (height - pad * 2);
  const windowTop = yOf(200);
  const windowBottom = yOf(40);

  return (
    <svg className="diagram-svg" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Unadjusted and adjusted synthetic windstorm severity. Ink is unadjusted and teal is adjusted. The band is a layer window from 40 to 200 million.">
      <rect x="0" y={Math.min(windowTop, windowBottom)} width={width} height={Math.abs(windowBottom - windowTop)} fill="rgba(30, 181, 166, 0.18)" />
      <path d={chartGeometry(unadjusted, width, height, pad, peak)} fill="none" stroke="#071418" strokeWidth="2.6" strokeLinecap="round" />
      <path d={chartGeometry(adjusted, width, height, pad, peak)} fill="none" stroke="#0f6e66" strokeWidth="2.6" strokeLinecap="round" />
    </svg>
  );
}

export function HedgeTails() {
  const wind = PERILS[0];
  const gross = curvePoints(wind, 40, 160, 'UNADJUSTED' satisfies RiskView).map((point) => point.loss);
  const net = gross.map((loss) => Math.max(0, loss - storyHedgeRecovery(loss)));
  const width = 640;
  const height = 300;
  const pad = 18;
  const peak = Math.max(...gross, 1);

  return (
    <svg className="diagram-svg" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Synthetic windstorm layer loss. The upper line is gross. The lower line is after a 70 percent recovery above 80 million, capped at 90.">
      <path d={chartGeometry(gross, width, height, pad, peak)} fill="none" stroke="#d7f4ef" strokeWidth="2.5" strokeLinecap="round" />
      <path d={chartGeometry(net, width, height, pad, peak)} fill="none" stroke="#7ef0e4" strokeWidth="2.7" strokeLinecap="round" />
    </svg>
  );
}
