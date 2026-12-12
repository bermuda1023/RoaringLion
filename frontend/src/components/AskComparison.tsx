import { destinationForSource } from '../ai/sourceLinks';
import { formatQuantity, formatServerDeltaPct } from '../ai/formatComparison';
import type { AiSource, ComparisonMetric, RenewalComparison, StateChange } from '../ai/types';

function moneySide(metric: ComparisonMetric, side: 'current' | 'prior'): string {
  const value = side === 'current' ? metric.current : metric.prior;
  const currency = side === 'current' ? metric.currentCurrency : metric.priorCurrency;
  if (value == null) return 'Missing';
  const quantity = formatQuantity(value);
  if (metric.kind === 'MONEY') return currency ? `${quantity} ${currency}` : quantity;
  if (metric.unit === 'PCT' || metric.kind === 'RATE') return `${quantity}%`;
  return quantity;
}

function MetricRow({
  metric,
  onOpenSource,
}: {
  metric: ComparisonMetric;
  onOpenSource: (sourceId: string) => void;
}) {
  const destination = destinationForSource(metric.source);
  return (
    <div className="ask-metric">
      <div className="ask-metric-label">
        {destination ? (
          <button type="button" className="ask-source" onClick={() => onOpenSource(metric.source)}>
            {metric.label}
          </button>
        ) : (
          metric.label
        )}
      </div>
      <div className="ask-metric-values">
        <span>{moneySide(metric, 'current')}</span>
        <span>prior {moneySide(metric, 'prior')}</span>
        <span>change {metric.delta == null ? 'not available' : formatQuantity(metric.delta)}</span>
        <span>change {formatServerDeltaPct(metric.deltaPct)}</span>
      </div>
      {metric.unavailableReason ? <p className="ask-muted">{metric.unavailableReason}</p> : null}
    </div>
  );
}

function StateRow({
  row,
  onOpenSource,
}: {
  row: StateChange;
  onOpenSource: (sourceId: string) => void;
}) {
  const destination = destinationForSource(row.source);
  return (
    <div className="ask-metric">
      <div className="ask-metric-label">
        {destination ? (
          <button type="button" className="ask-source" onClick={() => onOpenSource(row.source)}>
            {row.state}
          </button>
        ) : (
          row.state
        )}
      </div>
      <div className="ask-metric-values">
        <span>{row.currentTivM == null ? 'Missing' : `${formatQuantity(row.currentTivM)} ${row.currentCurrency ?? ''}`.trim()}</span>
        <span>prior {row.priorTivM == null ? 'Missing' : `${formatQuantity(row.priorTivM)} ${row.priorCurrency ?? ''}`.trim()}</span>
        <span>change {row.deltaTivM == null ? 'not available' : formatQuantity(row.deltaTivM)}</span>
        <span>change {formatServerDeltaPct(row.deltaPct)}</span>
      </div>
      {row.unavailableReason ? <p className="ask-muted">{row.unavailableReason}</p> : null}
    </div>
  );
}

export function SourceList({
  sources,
  onOpenSource,
}: {
  sources: AiSource[];
  onOpenSource: (sourceId: string) => void;
}) {
  if (!sources.length) return null;
  return (
    <ul className="ask-sources">
      {sources.map((source) => {
        const destination = destinationForSource(source.id);
        return (
          <li key={source.id}>
            {destination ? (
              <button type="button" className="ask-source" onClick={() => onOpenSource(source.id)}>
                {source.label}
              </button>
            ) : (
              <span>{source.label}</span>
            )}
            {source.detail ? <span className="ask-muted"> {source.detail}</span> : null}
          </li>
        );
      })}
    </ul>
  );
}

export function AskComparison({
  comparison,
  onOpenSource,
}: {
  comparison: RenewalComparison | null | undefined;
  onOpenSource: (sourceId: string) => void;
}) {
  if (!comparison) return null;
  const metrics = comparison.metrics ?? [];
  const layers = comparison.layers ?? [];
  const states = comparison.stateChanges ?? [];
  const perils = comparison.perilExposure ?? [];
  const notComputed = comparison.notComputed ?? [];
  return (
    <div className="ask-comparison">
      <h3>Sourced comparison</h3>
      {comparison.unavailableReason ? <p>{comparison.unavailableReason}</p> : null}
      {comparison.currencyNote ? <p>{comparison.currencyNote}</p> : null}
      {comparison.priorProgrammeName ? (
        <p>
          Prior bound programme {comparison.priorProgrammeName}
          {comparison.priorTreatyYear ? ` ${comparison.priorTreatyYear}` : ''}
          {comparison.priorStatus ? ` (${comparison.priorStatus})` : ''}.
        </p>
      ) : null}
      {metrics.map((metric) => (
        <MetricRow key={metric.key} metric={metric} onOpenSource={onOpenSource} />
      ))}
      {comparison.anchorTotal ? <StateRow row={{ ...comparison.anchorTotal, state: 'Anchor TIV' }} onOpenSource={onOpenSource} /> : null}
      {states.map((row) => (
        <StateRow key={row.state} row={row} onOpenSource={onOpenSource} />
      ))}
      {perils.map((metric) => (
        <MetricRow key={metric.key} metric={metric} onOpenSource={onOpenSource} />
      ))}
      {layers.map((layer) => (
        <div key={layer.layerCode} className="ask-layer">
          <p>
            {layer.layerCode}
            {layer.match === 'CURRENT_ONLY' ? ' on this renewal only' : ''}
            {layer.match === 'PRIOR_ONLY' ? ' on the prior year only' : ''}
          </p>
          {layer.metrics.map((metric) => (
            <MetricRow key={`${layer.layerCode}-${metric.key}`} metric={metric} onOpenSource={onOpenSource} />
          ))}
        </div>
      ))}
      {notComputed.length > 0 ? (
        <ul className="ask-sources">
          {notComputed.map((item) => (
            <li key={item.key}>{item.reason}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
