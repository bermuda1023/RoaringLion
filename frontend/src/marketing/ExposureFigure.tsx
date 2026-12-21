import { EXPOSURE_FIGURE } from './exposureFigureData';

const COUNTY_FILL = ['#eef3f7', '#dce6ee', '#c5d4e0', '#a9bfd0', '#8aa6bb'] as const;

export function ExposureFigure() {
  const fig = EXPOSURE_FIGURE;
  const [eyeX, eyeY] = fig.eyeCenter;
  const [gulfX, gulfY] = fig.gulfLabel;
  const [atlanticX, atlanticY] = fig.atlanticLabel;

  return (
    <figure className="fig fig-map" aria-label="Hurricane wind field making landfall on Florida counties, with exposure aggregated by county">
      <svg className="fig-svg" viewBox={`0 0 ${fig.width} ${fig.height}`} aria-hidden="true">
        <defs>
          <clipPath id="exposure-map-clip">
            <rect width={fig.width} height={fig.height} />
          </clipPath>
        </defs>
        <g clipPath="url(#exposure-map-clip)">
          <rect width={fig.width} height={fig.height} fill={fig.ocean} />
          <g fill="none" stroke="rgba(12, 35, 64, 0.11)" strokeWidth="0.7">
            {fig.graticule.map((d) => (
              <path key={d.slice(0, 24)} d={d} />
            ))}
          </g>
          {fig.counties.map((county) => (
            <path key={`fill-${county.id}`} d={county.d} fill={COUNTY_FILL[county.bin]} />
          ))}
          <path d={fig.wind34} fill="rgba(12, 35, 64, 0.07)" stroke="#0c2340" strokeWidth="1.05" />
          <path d={fig.wind50} fill="rgba(29, 78, 137, 0.11)" stroke="#1d4e89" strokeWidth="1.15" />
          <path d={fig.wind64} fill="rgba(29, 78, 137, 0.16)" stroke="#1d4e89" strokeWidth="1.3" />
          {fig.counties.map((county) => (
            <path
              key={`line-${county.id}`}
              d={county.d}
              fill={county.footprint ? 'rgba(12, 35, 64, 0.10)' : 'none'}
              stroke={county.footprint ? '#0c2340' : 'rgba(12, 35, 64, 0.40)'}
              strokeWidth={county.footprint ? 1.05 : 0.65}
            />
          ))}
          <path d={fig.track} fill="none" stroke="#0c2340" strokeWidth="1.55" strokeDasharray="5 4" strokeLinecap="round" />
          {fig.trackPoints.map(([x, y]) => (
            <circle key={`${x}-${y}`} cx={x} cy={y} r="2.35" fill="#0c2340" />
          ))}
          <path d={fig.eyewall} fill="rgba(12, 35, 64, 0.10)" stroke="#0c2340" strokeWidth="1.2" />
          <circle cx={eyeX} cy={eyeY} r="4.1" fill="#f7fafc" stroke="#0c2340" strokeWidth="1.15" />
          <circle cx={eyeX} cy={eyeY} r="1.55" fill="#0c2340" />
          <text x={gulfX} y={gulfY} textAnchor="middle">
            Gulf of Mexico
          </text>
          <text x={atlanticX} y={atlanticY} textAnchor="middle">
            Atlantic Ocean
          </text>
        </g>
      </svg>
      <div className="fig-meta">
        <span className="swatch swatch-wind">Wind field</span>
        <span className="swatch swatch-county">County aggregate</span>
        <span className="swatch swatch-footprint">Footprint</span>
      </div>
    </figure>
  );
}
