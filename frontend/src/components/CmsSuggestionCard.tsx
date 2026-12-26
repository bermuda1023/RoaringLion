import type { DragEvent } from 'react';
import type { GraphTemplate } from '../types/contracts';
import { nodeAccent } from '../utils/nodeAccent';

/** Drag payload for a CMS layer suggestion. Click and drop both call `onPlace`. */
export const CMS_LAYER_DRAG_TYPE = 'application/x-roaringlion-cms-layer';

export function CmsSuggestionCard({
  template,
  onCanvas,
  onPlace,
}: {
  template: GraphTemplate;
  onCanvas: boolean;
  onPlace: (template: GraphTemplate) => void;
}) {
  const pricing = template.pricingBound ? undefined : template.pricingOutput;
  const isPriorLayer = String(template.templateId || '').startsWith('cms-prior-');
  const canDrag = Boolean(pricing) || isPriorLayer;
  const onDragStart = (event: DragEvent<HTMLDivElement>) => {
    if (!canDrag) {
      event.preventDefault();
      return;
    }
    event.dataTransfer.setData(CMS_LAYER_DRAG_TYPE, template.templateId);
    event.dataTransfer.setData('text/plain', template.templateId);
    event.dataTransfer.effectAllowed = 'copy';
  };

  return (
    <div
      className={`palette-item suggested${pricing ? ' has-tree' : ''}`}
      data-node-type={template.nodeType}
      role="button"
      tabIndex={0}
      draggable={canDrag}
      aria-disabled={template.pricingBound || undefined}
      aria-label={
        template.pricingBound
          ? `${template.label} pricing output is already bound`
          : pricing
            ? `Place ${template.label} with its pricing output`
            : `Place ${template.label}`
      }
      onClick={() => {
        if (!template.pricingBound) onPlace(template);
      }}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          onPlace(template);
        }
      }}
      onDragStart={onDragStart}
    >
      <span className="palette-head">
        <span className="palette-cat">{template.category}</span>
        {onCanvas && <span className="canvas-tag">On canvas</span>}
      </span>
      <span className="palette-label">{template.label}</span>
      {template.pricingBound && (
        <span className="suggestion-kind">Pricing output already bound</span>
      )}
      {pricing && (
        <span className="suggestion-tree" aria-hidden={false}>
          <span className="suggestion-node" style={{ borderLeftColor: nodeAccent(template.nodeType) }}>
            <span className="suggestion-kind">Layer</span>
            <span>{template.label}</span>
          </span>
          <span className="suggestion-stem" aria-hidden="true" />
          <span className="suggestion-node" style={{ borderLeftColor: nodeAccent('PRICING_OUTPUT') }}>
            <span className="suggestion-kind">Pricing Output</span>
            <span>{pricing.label || 'Pricing'}</span>
          </span>
        </span>
      )}
    </div>
  );
}
