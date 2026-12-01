/** ECharts colors for the unified Kraken / Exposure Eclipse light institutional desk. */

export const chartTheme = {
  text: '#475569',
  textStrong: '#0f172a',
  grid: '#e2e8f0',
  axis: '#cbd5e1',
  tooltipBg: '#ffffff',
  tooltipBorder: '#cbd5e1',
  brass: '#d97706',
  brassSoft: '#f59e0b',
  positive: '#16a34a',
  positiveSoft: '#4ade80',
  negative: '#dc2626',
  blue: '#173762',
  violet: '#7c3aed',
  teal: '#0d9488',
  slate: '#64748b',
  ink: '#f8fafc',
  cyan: '#0284c7',
} as const;

export const chartSeries = [
  chartTheme.blue,
  chartTheme.brass,
  chartTheme.positive,
  chartTheme.negative,
  chartTheme.violet,
  chartTheme.teal,
  chartTheme.cyan,
  chartTheme.slate,
] as const;

export const chartLegendText = {
  color: chartTheme.text,
  fontSize: 12,
  fontFamily: 'IBM Plex Sans, sans-serif',
};
