import { useMemo, useState } from 'react';
import { colorForValue, quantileStops } from '../utils/exposureColorRamp';
import { fmtMoneyB, fmtMoneyM, fmtNum } from '../utils/format';

export interface ExposureMapPoint {
  geographyId: string;
  name: string;
  country: string;
  region: string;
  lat: number;
  lon: number;
  tivM: number;
  locationCount?: number;
  shareOfPortfolioPct?: number;
  programmeCount?: number;
  perils?: string[];
  peril?: string;
  regionPeril?: string;
}

interface ExposureMapProps {
  points: ExposureMapPoint[];
  currency?: string;
  title?: string;
  height?: number;
  selectedGeoId?: string | null;
  onSelectGeo?: (point: ExposureMapPoint) => void;
}

type ViewportKey = 'WORLD' | 'US' | 'EU' | 'APAC';

const VIEWPORTS: Record<ViewportKey, { label: string; minLon: number; maxLon: number; minLat: number; maxLat: number }> = {
  WORLD: { label: 'Global', minLon: -140, maxLon: 165, minLat: -42, maxLat: 66 },
  US: { label: 'US & Caribbean', minLon: -127, maxLon: -66, minLat: 22, maxLat: 51 },
  EU: { label: 'Europe', minLon: -12, maxLon: 26, minLat: 42, maxLat: 62 },
  APAC: { label: 'Japan & ANZ', minLon: 112, maxLon: 162, minLat: -40, maxLat: 46 },
};

// Lightweight simplified landmass outlines (lon, lat) for crisp zero-dependency cartography
const LAND_POLYGONS: [number, number][][] = [
  // North America
  [
    [-125, 49], [-124, 42], [-120, 34], [-115, 32], [-105, 25], [-97, 26], [-90, 29],
    [-83, 29], [-81, 25], [-80, 27], [-81, 31], [-76, 35], [-74, 40], [-70, 42],
    [-67, 45], [-60, 47], [-66, 52], [-78, 54], [-95, 58], [-115, 60], [-135, 60], [-128, 52],
  ],
  // Europe
  [
    [-10, 37], [-9, 43], [-2, 43], [-5, 48], [2, 51], [6, 53], [10, 55], [14, 54],
    [22, 56], [28, 60], [20, 64], [10, 62], [5, 59], [8, 56], [4, 52], [-1, 50],
    [-5, 50], [-6, 55], [-2, 58], [2, 53], [0, 49], [-4, 44], [3, 42], [12, 44],
    [16, 40], [22, 38], [26, 42], [20, 47], [14, 47], [6, 46], [0, 42], [-6, 36],
  ],
  // Japan
  [
    [130, 31], [132, 33], [135, 34], [139, 35], [141, 38], [141, 41], [145, 44],
    [141, 45], [139, 40], [136, 37], [131, 34], [129, 32],
  ],
  // Australia
  [
    [114, -22], [122, -18], [131, -12], [136, -12], [142, -11], [146, -17],
    [153, -27], [151, -34], [146, -38], [138, -36], [129, -32], [115, -34], [113, -26],
  ],
];

function inferDefaultViewport(points: ExposureMapPoint[]): ViewportKey {
  if (!points.length) return 'WORLD';
  const countries = new Set(points.map((p) => p.country));
  if (countries.size === 1 && countries.has('US')) return 'US';
  if ([...countries].every((c) => ['DE', 'NL', 'GB', 'CH', 'FR'].includes(c))) return 'EU';
  if ([...countries].every((c) => ['JP', 'AU'].includes(c))) return 'APAC';
  return 'WORLD';
}

export function ExposureMap({
  points,
  currency = 'USD',
  title = 'Exposure Footprint Map',
  height = 290,
  selectedGeoId,
  onSelectGeo,
}: ExposureMapProps) {
  const autoVp = useMemo(() => inferDefaultViewport(points), [points]);
  const [viewportOverride, setViewportOverride] = useState<ViewportKey | null>(null);
  const [hovered, setHovered] = useState<ExposureMapPoint | null>(null);

  const activeVpKey = viewportOverride ?? autoVp;
  const vp = VIEWPORTS[activeVpKey];

  // Aggregate duplicate geographyIds (multi-peril on same county -> max across perils)
  const mergedPoints = useMemo(() => {
    const byId = new Map<string, ExposureMapPoint>();
    for (const p of points) {
      const prev = byId.get(p.geographyId);
      const perils = new Set<string>([...(prev?.perils ?? []), ...(p.perils ?? []), ...(p.peril ? [p.peril] : [])]);
      if (!prev || p.tivM > prev.tivM) {
        byId.set(p.geographyId, { ...p, perils: [...perils].sort() });
      } else {
        byId.set(p.geographyId, { ...prev, perils: [...perils].sort() });
      }
    }
    return [...byId.values()].sort((a, b) => b.tivM - a.tivM);
  }, [points]);

  const stops = useMemo(() => quantileStops(mergedPoints.map((p) => p.tivM)), [mergedPoints]);
  const maxTiv = useMemo(() => Math.max(...mergedPoints.map((p) => p.tivM), 1), [mergedPoints]);

  const W = 720;
  const H = 340;
  const project = (lon: number, lat: number): [number, number] => {
    const x = ((lon - vp.minLon) / (vp.maxLon - vp.minLon)) * W;
    const y = ((vp.maxLat - lat) / (vp.maxLat - vp.minLat)) * H;
    return [x, y];
  };

  const landPaths = useMemo(
    () =>
      LAND_POLYGONS.map((poly) =>
        poly
          .map(([lon, lat], idx) => {
            const [x, y] = project(lon, lat);
            return `${idx === 0 ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`;
          })
          .join(' ') + ' Z',
      ),
    [activeVpKey],
  );

  const activeTip = hovered ?? mergedPoints.find((p) => p.geographyId === selectedGeoId) ?? null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>
          {title} ({mergedPoints.length} {mergedPoints.length === 1 ? 'zone' : 'zones'})
        </span>
        <div style={{ display: 'flex', gap: 4 }}>
          {(Object.keys(VIEWPORTS) as ViewportKey[]).map((k) => (
            <button
              key={k}
              type="button"
              className={`btn btn-sm ${activeVpKey === k ? '' : 'btn-ghost'}`}
              style={{ padding: '3px 8px', fontSize: 11 }}
              onClick={() => setViewportOverride(k)}
            >
              {VIEWPORTS[k].label}
            </button>
          ))}
        </div>
      </div>

      <div
        style={{
          position: 'relative',
          borderRadius: 8,
          border: '1px solid var(--border)',
          background: 'linear-gradient(180deg, rgba(13, 24, 38, 0.92), rgba(10, 18, 29, 0.98))',
          overflow: 'hidden',
        }}
      >
        <svg
          viewBox={`0 0 ${W} ${H}`}
          style={{ width: '100%', height, display: 'block' }}
          role="img"
          aria-label={title}
        >
          {/* Subtle graticule */}
          {[0.2, 0.4, 0.6, 0.8].map((f) => (
            <g key={f} stroke="rgba(148, 163, 184, 0.1)" strokeWidth={1}>
              <line x1={0} y1={H * f} x2={W} y2={H * f} />
              <line x1={W * f} y1={0} x2={W * f} y2={H} />
            </g>
          ))}

          {/* Land silhouettes */}
          {landPaths.map((d, i) => (
            <path
              key={i}
              d={d}
              fill="rgba(36, 52, 71, 0.72)"
              stroke="rgba(148, 163, 184, 0.28)"
              strokeWidth={1}
            />
          ))}

          {/* Proportional TIV exposure circles */}
          {mergedPoints.map((pt) => {
            const [cx, cy] = project(pt.lon, pt.lat);
            if (cx < -20 || cx > W + 20 || cy < -20 || cy > H + 20) return null;
            const r = 6 + 15 * Math.sqrt(Math.max(pt.tivM, 0) / maxTiv);
            const fill = colorForValue(pt.tivM, stops);
            const isSelected = pt.geographyId === selectedGeoId || hovered?.geographyId === pt.geographyId;
            return (
              <g
                key={pt.geographyId}
                style={{ cursor: onSelectGeo ? 'pointer' : 'default' }}
                onMouseEnter={() => setHovered(pt)}
                onMouseLeave={() => setHovered(null)}
                onClick={() => onSelectGeo?.(pt)}
              >
                <circle
                  cx={cx}
                  cy={cy}
                  r={r + (isSelected ? 4 : 0)}
                  fill={fill}
                  fillOpacity={isSelected ? 0.3 : 0.18}
                />
                <circle
                  cx={cx}
                  cy={cy}
                  r={r}
                  fill={fill}
                  fillOpacity={0.82}
                  stroke={isSelected ? '#f8fafc' : 'rgba(15, 23, 42, 0.85)'}
                  strokeWidth={isSelected ? 2 : 1.2}
                />
                {r >= 12 && (
                  <text
                    x={cx}
                    y={cy + 3}
                    textAnchor="middle"
                    fontSize={9}
                    fontWeight={600}
                    fill="#0b1220"
                    pointerEvents="none"
                  >
                    {pt.name.split(',')[0].slice(0, 10)}
                  </text>
                )}
              </g>
            );
          })}
        </svg>

        {activeTip && (
          <div
            style={{
              position: 'absolute',
              left: 12,
              bottom: 10,
              background: 'rgba(15, 23, 42, 0.92)',
              border: '1px solid var(--border)',
              borderRadius: 6,
              padding: '6px 10px',
              fontSize: 11,
              color: 'var(--text)',
              pointerEvents: 'none',
            }}
          >
            <div style={{ fontWeight: 600, color: 'var(--text-strong)' }}>{activeTip.name}</div>
            <div>
              TIV:{' '}
              <strong>
                {activeTip.tivM >= 1000
                  ? fmtMoneyB(activeTip.tivM / 1000, 2)
                  : fmtMoneyM(activeTip.tivM, 1)}
              </strong>{' '}
              ({currency})
              {activeTip.locationCount ? ` · ${fmtNum(activeTip.locationCount, 0)} locs` : ''}
              {activeTip.shareOfPortfolioPct !== undefined ? ` · ${activeTip.shareOfPortfolioPct.toFixed(1)}% of book` : ''}
            </div>
            {activeTip.perils && activeTip.perils.length > 0 && (
              <div style={{ color: 'var(--text-muted)' }}>Perils: {activeTip.perils.join(', ')}</div>
            )}
          </div>
        )}
      </div>

      {/* Sequential TIV legend */}
      {stops.length > 0 && (
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 11, color: 'var(--text-muted)', flexWrap: 'wrap' }}>
          <span>TIV Scale ({currency}):</span>
          {stops.map((s, idx) => (
            <span key={idx} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span style={{ width: 10, height: 10, borderRadius: 99, background: s.color, display: 'inline-block' }} />
              {s.value >= 1000 ? fmtMoneyB(s.value / 1000, 1) : fmtMoneyM(s.value, 0)}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
