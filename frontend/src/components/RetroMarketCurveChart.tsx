import * as echarts from 'echarts';
import { useEffect, useRef } from 'react';
import {
  CATASTROPHE_XL_AXIS,
  CATASTROPHE_XL_X_INTERVAL,
  CATASTROPHE_XL_Y_INTERVAL,
  chartRelationship,
  clampCatastropheKnot,
  clampDraggedPoint,
  clampPixelToPlot,
  formatMarketPct,
  handleAnchor,
  type InwardsRetroPoint,
  type PlotRect,
  type RetroCurvePoint,
} from '../utils/retroMarketCurve';

function finitePair(value: unknown): value is [number, number] {
  return Array.isArray(value) && value.length >= 2 && Number.isFinite(value[0]) && Number.isFinite(value[1]);
}

function plotRect(chart: echarts.ECharts, lolMin: number, lolMax: number, rolMin: number, rolMax: number): PlotRect | null {
  const sw = chart.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [lolMin, rolMin]);
  const ne = chart.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [lolMax, rolMax]);
  if (!finitePair(sw) || !finitePair(ne)) return null;
  return {
    left: Math.min(sw[0], ne[0]),
    right: Math.max(sw[0], ne[0]),
    top: Math.min(sw[1], ne[1]),
    bottom: Math.max(sw[1], ne[1]),
  };
}

function escapeTip(value: string): string {
  return value.replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch] ?? ch));
}

function scatterTip(row: InwardsRetroPoint): string {
  return [
    escapeTip(row.programmeName),
    escapeTip(row.layerName),
    escapeTip(row.status),
    `Unadjusted LOL ${formatMarketPct(row.unadjustedLolPct)}`,
    `Quoted/Bound ROL ${formatMarketPct(row.quotedRolPct)}`,
  ].join('<br/>');
}

export function RetroMarketCurveChart({
  title,
  points,
  scatter = [],
  onChange,
}: {
  title: string;
  points: RetroCurvePoint[];
  scatter?: InwardsRetroPoint[];
  onChange: (next: RetroCurvePoint[]) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const pointsRef = useRef(points);
  pointsRef.current = points;
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;
  const scatterRef = useRef(scatter);
  scatterRef.current = scatter;
  const locked = title === 'Catastrophe XL';

  useEffect(() => {
    const node = host.current;
    if (!node) return;
    const chart = echarts.init(node);
    chartRef.current = chart;

    const draw = (pts: RetroCurvePoint[]) => {
      const view = chartRelationship(pts);
      const axis = locked ? CATASTROPHE_XL_AXIS : view.axis;
      const deals = scatterRef.current;
      chart.setOption({
        animation: false,
        grid: { left: 52, right: 16, top: 16, bottom: 40 },
        tooltip: { trigger: 'item' },
        xAxis: {
          type: 'value',
          name: 'Loss on line %',
          nameLocation: 'middle',
          nameGap: 26,
          min: axis.lolMin,
          max: axis.lolMax,
          interval: locked ? CATASTROPHE_XL_X_INTERVAL : undefined,
          axisLabel: locked ? { formatter: (value: number) => String(Math.round(value)) } : undefined,
        },
        yAxis: {
          type: 'value',
          name: 'Rate on line %',
          nameGap: 36,
          min: axis.rolMin,
          max: axis.rolMax,
          interval: locked ? CATASTROPHE_XL_Y_INTERVAL : undefined,
          axisLabel: locked ? { formatter: (value: number) => String(Math.round(value)) } : undefined,
        },
        series: [
          {
            type: 'line',
            name: title,
            clip: true,
            data: view.line.map((p) => [p.lolPct, p.rolPct]),
            showSymbol: false,
            silent: true,
            lineStyle: { width: 2, color: '#3d7ea6' },
          },
          {
            type: 'scatter',
            name: 'Inwards retro',
            clip: true,
            data: deals.map((row) => ({
              value: [row.unadjustedLolPct, row.quotedRolPct],
              programmeName: row.programmeName,
              layerName: row.layerName,
              status: row.status,
              unadjustedLolPct: row.unadjustedLolPct,
              quotedRolPct: row.quotedRolPct,
            })),
            symbol: 'diamond',
            symbolSize: 11,
            itemStyle: { color: '#c4782a', borderColor: '#fff', borderWidth: 1 },
            tooltip: {
              formatter: (raw: unknown) => {
                const data = (raw as { data?: InwardsRetroPoint }).data;
                return data && data.programmeName ? scatterTip(data) : '';
              },
            },
            z: 4,
          },
        ],
      });
      const plot = plotRect(chart, axis.lolMin, axis.lolMax, axis.rolMin, axis.rolMax);
      chart.setOption({
        graphic: view.line.map((_point, index) => {
          const anchor = handleAnchor(view.line, index, axis);
          const raw = chart.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [anchor.lolPct, anchor.rolPct]);
          const pixel = plot && finitePair(raw) ? clampPixelToPlot(raw, plot, 0) : finitePair(raw) ? raw : [0, 0];
          return {
            type: 'circle',
            id: `retro-pt-${index}`,
            position: pixel,
            shape: { r: 7 },
            style: { fill: '#3d7ea6', stroke: '#fff', lineWidth: 1 },
            draggable: true,
            z: 100,
            ondragend: function (this: { position?: number[]; x?: number; y?: number }) {
              const x = this.position?.[0] ?? this.x ?? pixel[0];
              const y = this.position?.[1] ?? this.y ?? pixel[1];
              if (Math.hypot(x - pixel[0], y - pixel[1]) < 3) return;
              const value = chart.convertFromPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [x, y]) as number[];
              if (!finitePair(value)) return;
              const ordered = chartRelationship(pointsRef.current).line;
              const next = locked
                ? clampCatastropheKnot(ordered, index, value[0], value[1])
                : clampDraggedPoint(ordered, index, value[0], value[1]);
              onChangeRef.current(next);
            },
          };
        }),
      });
    };

    draw(pointsRef.current);
    const onResize = () => {
      chart.resize();
      draw(pointsRef.current);
    };
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.dispose();
      chartRef.current = null;
    };
  }, [points, scatter, locked, title]);

  return (
    <div>
      <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 4 }}>{title}</div>
      <div ref={host} style={{ height: 220 }} role="img" aria-label={title} />
      <div className="deal-sub">Drag a point. Vertical is the rate on line the market wants at that loss on line.</div>
    </div>
  );
}
