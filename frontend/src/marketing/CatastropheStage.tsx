import { useId } from 'react';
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

const ARMS: ReadonlyArray<{ radius: number; start: number; sweep: number; width: number; color: string; opacity: number }> = [
  { radius: 70, start: 0.15, sweep: 2.5, width: 22, color: '#f4fffd', opacity: 0.96 },
  { radius: 112, start: 1.7, sweep: 2.45, width: 16, color: '#bffff4', opacity: 0.9 },
  { radius: 154, start: 3.35, sweep: 2.3, width: 12, color: '#7ef0e4', opacity: 0.78 },
  { radius: 148, start: 4.9, sweep: 2.05, width: 8, color: '#1eb5a6', opacity: 0.55 },
];

const SHORE_LIGHTS: ReadonlyArray<readonly [number, number]> = [
  [735, 120],
  [690, 200],
  [735, 280],
  [760, 360],
  [800, 440],
];

function bandArc(cx: number, cy: number, radius: number, start: number, sweep: number): string {
  const end = start + sweep;
  const x0 = cx + Math.cos(start) * radius;
  const y0 = cy + Math.sin(start) * radius * 0.76;
  const x1 = cx + Math.cos(end) * radius;
  const y1 = cy + Math.sin(end) * radius * 0.76;
  const large = sweep > Math.PI ? 1 : 0;
  return `M ${x0.toFixed(1)} ${y0.toFixed(1)} A ${radius.toFixed(1)} ${(radius * 0.76).toFixed(1)} 0 ${large} 1 ${x1.toFixed(1)} ${y1.toFixed(1)}`;
}

export function CatastropheStage({
  t,
  label,
  anchor = 'middle',
}: {
  t: number;
  label: string;
  anchor?: 'middle' | 'end';
}) {
  const canopyId = useId().replace(/:/g, '');
  const progress = Math.min(1, Math.max(0, t));
  const sx = 250 + progress * 150;
  const sy = 268 - progress * 16;
  const spin = progress * 0.4;
  const lights = 0.2 + 0.8 * ramp(progress, 0.22, 0.52);
  const ribbon = ramp(progress, 0.48, 0.68);
  const tails = ramp(progress, 0.7, 0.94);
  const trackFromX = 48;
  const trackFromY = 430;
  const track = `M ${trackFromX} ${trackFromY} Q ${((trackFromX + sx) / 2).toFixed(1)} ${(trackFromY - 70).toFixed(1)}, ${sx.toFixed(1)} ${sy.toFixed(1)}`;

  return (
    <svg
      className="stage-svg"
      viewBox="0 0 1100 500"
      preserveAspectRatio={anchor === 'end' ? 'xMidYMax meet' : 'xMidYMid meet'}
      role="img"
      aria-label={label}
    >
      <defs>
        <radialGradient id={canopyId} cx="50%" cy="50%" r="50%">
          <stop offset="0%" stopColor="#e7f7f4" stopOpacity="0.2" />
          <stop offset="42%" stopColor="#1eb5a6" stopOpacity="0.2" />
          <stop offset="100%" stopColor="#1eb5a6" stopOpacity="0" />
        </radialGradient>
      </defs>

      <g fill="none" stroke="#1a6d66" strokeWidth="2" strokeLinecap="round">
        <path d="M 0 150 C 220 128, 420 176, 640 142" opacity="0.45" />
        <path d="M 0 230 C 260 206, 480 258, 700 214" opacity="0.35" />
        <path d="M 0 320 C 240 298, 460 346, 680 308" opacity="0.28" />
      </g>

      <path
        fill="#12403c"
        d="M 760 36 C 790 70, 688 90, 720 128 C 760 176, 660 216, 710 258 C 760 300, 680 340, 740 378 C 790 410, 760 450, 820 476 C 920 500, 1040 470, 1060 390 C 1080 300, 1050 140, 980 70 C 930 28, 840 16, 760 36 Z"
      />
      <path
        d="M 760 36 C 790 70, 688 90, 720 128 C 760 176, 660 216, 710 258 C 760 300, 680 340, 740 378 C 790 410, 760 450, 820 476"
        fill="none"
        stroke="#d7fff8"
        strokeWidth="4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path fill="#0c3336" d="M 780 300 C 860 286, 940 330, 900 390 C 860 430, 790 400, 800 346 C 806 314, 740 308, 780 300 Z" />
      <rect x="500" y="248" width="230" height="11" rx="5.5" fill="#17685f" />
      <rect x="500" y="248" width="230" height="3.5" rx="1.5" fill="#e7fff9" />
      <rect x="455" y="318" width="190" height="9" rx="4.5" fill="#145e56" />
      <rect x="455" y="318" width="190" height="3" rx="1.5" fill="#d7fff8" />
      <path d="M 820 340 H 730" fill="none" stroke="#e7f7f4" strokeWidth="3" strokeLinecap="round" />
      <circle cx="724" cy="340" r="4.5" fill="#7ef0e4" />

      <g opacity={lights}>
        {SHORE_LIGHTS.map(([x, y]) => (
          <g key={`${x}-${y}`}>
            <circle cx={x} cy={y} r="7" fill="#7ef0e4" opacity="0.35" />
            <circle cx={x} cy={y} r="2.8" fill="#f4fffd" />
          </g>
        ))}
        <path d="M 860 392 H 1040" stroke="#0b2c2c" strokeWidth="6" />
        <rect x="878" y="352" width="30" height="40" fill="#e7f7f4" />
        <rect x="886" y="336" width="14" height="16" fill="#f4fffd" />
        <rect x="918" y="300" width="24" height="92" fill="#dff7f3" />
        <rect x="924" y="284" width="12" height="16" fill="#f4fffd" />
        <rect x="928" y="270" width="4" height="14" fill="#7ef0e4" />
        <rect x="952" y="334" width="36" height="58" fill="#e7f7f4" />
        <rect x="960" y="318" width="20" height="16" fill="#f4fffd" />
        <rect x="922" y="316" width="4" height="4" fill="#14988c" />
        <rect x="930" y="316" width="4" height="4" fill="#0b3434" />
        <rect x="922" y="328" width="4" height="4" fill="#0b3434" />
        <rect x="930" y="328" width="4" height="4" fill="#14988c" />
      </g>

      <path
        d={track}
        fill="none"
        stroke="#7ef0e4"
        strokeWidth="3"
        strokeLinecap="round"
        strokeDasharray="7 8"
      />
      <path
        d={`M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${(sx + 140).toFixed(1)} ${(sy - 20).toFixed(1)}, 700 210`}
        fill="none"
        stroke="#f4fffd"
        strokeWidth="2"
        strokeLinecap="round"
        strokeDasharray="2 9"
        opacity="0.7"
      />
      {[0.34, 0.62, 0.84].map((mark) => {
        const u = 1 - mark;
        const cpx = (trackFromX + sx) / 2;
        const cpy = trackFromY - 70;
        const x = u * u * trackFromX + 2 * u * mark * cpx + mark * mark * sx;
        const y = u * u * trackFromY + 2 * u * mark * cpy + mark * mark * sy;
        return <circle key={mark} cx={x} cy={y} r="4.5" fill="#f4fffd" />;
      })}

      <g>
        <ellipse cx={sx} cy={sy} rx="210" ry="150" fill={`url(#${canopyId})`} />
        {ARMS.map((arm) => (
          <path
            key={arm.radius}
            d={bandArc(sx, sy, arm.radius, arm.start + spin, arm.sweep)}
            fill="none"
            stroke={arm.color}
            strokeWidth={arm.width}
            strokeOpacity={arm.opacity}
            strokeLinecap="round"
          />
        ))}
        <circle cx={sx} cy={sy} r="46" fill="none" stroke="#f4fffd" strokeWidth="16" />
        <circle cx={sx} cy={sy} r="28" fill="#04181c" />
        <circle cx={sx} cy={sy} r="28" fill="none" stroke="#7ef0e4" strokeWidth="3" />
        <circle cx={sx} cy={sy} r="8" fill="#f4fffd" />
      </g>

      <g opacity={ribbon}>
        <rect x="28" y="360" width="36" height="48" rx="4" fill="#16383c" />
        <rect x="28" y="292" width="36" height="68" rx="4" fill="#1eb5a6" />
        <rect x="28" y="266" width="36" height="26" rx="4" fill="none" stroke="#7ef0e4" strokeWidth="2" />
      </g>
      <g opacity={tails} fill="none" strokeLinecap="round">
        <path d="M 84 430 C 150 422, 210 380, 260 320" stroke="#d5f3ee" strokeWidth="3" />
        <path d="M 84 430 C 160 426, 220 404, 270 372" stroke="#7ef0e4" strokeWidth="3.2" />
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
