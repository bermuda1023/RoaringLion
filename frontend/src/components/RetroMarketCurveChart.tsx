import * as echarts from 'echarts';
import { useEffect, useRef } from 'react';
import { chartRelationship, clampDraggedPoint, type RetroCurvePoint } from '../utils/retroMarketCurve';

export function RetroMarketCurveChart({
  title,
  points,
  onChange,
}: {
  title: string;
  points: RetroCurvePoint[];
  onChange: (next: RetroCurvePoint[]) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const pointsRef = useRef(points);
  pointsRef.current = points;
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  useEffect(() => {
    const node = host.current;
    if (!node) return;
    const chart = echarts.init(node);
    chartRef.current = chart;

    const draw = (pts: RetroCurvePoint[]) => {
      const view = chartRelationship(pts);
      chart.setOption({
        animation: false,
        grid: { left: 52, right: 16, top: 16, bottom: 40 },
        tooltip: { trigger: 'item' },
        xAxis: {
          type: 'value',
          name: 'Loss on line %',
          nameLocation: 'middle',
          nameGap: 26,
          min: view.axis.lolMin,
          max: view.axis.lolMax,
        },
        yAxis: {
          type: 'value',
          name: 'Rate on line %',
          nameGap: 36,
          min: view.axis.rolMin,
          max: view.axis.rolMax,
        },
        series: [
          {
            type: 'line',
            clip: true,
            data: view.line.map((p) => [p.lolPct, p.rolPct]),
            showSymbol: false,
            silent: true,
            lineStyle: { width: 2, color: '#3d7ea6' },
          },
        ],
      });
      chart.setOption({
        graphic: view.line.map((p, index) => {
          const pixel = chart.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [p.lolPct, p.rolPct]);
          return {
            type: 'circle',
            id: `retro-pt-${index}`,
            position: pixel,
            shape: { r: 7 },
            style: { fill: '#3d7ea6', stroke: '#fff', lineWidth: 1 },
            draggable: true,
            z: 100,
            ondragend: function (this: { position?: number[]; x?: number; y?: number }) {
              const x = this.position?.[0] ?? this.x ?? 0;
              const y = this.position?.[1] ?? this.y ?? 0;
              const value = chart.convertFromPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [x, y]) as number[];
              if (!value || value.length < 2 || !Number.isFinite(value[0]) || !Number.isFinite(value[1])) return;
              const ordered = chartRelationship(pointsRef.current).line;
              onChangeRef.current(clampDraggedPoint(ordered, index, value[0], value[1]));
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
  }, [points]);

  return (
    <div>
      <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 4 }}>{title}</div>
      <div ref={host} style={{ height: 220 }} role="img" aria-label={title} />
      <div className="deal-sub">Drag a point. Vertical is the rate on line the market wants at that loss on line.</div>
    </div>
  );
}
