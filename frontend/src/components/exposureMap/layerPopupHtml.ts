/**
 * HTML for the hover popups of the storm layers (GTWO areas, model tracks,
 * strike probability). The values come from upstream weather feeds, so each
 * one is escaped before Mapbox `setHTML` renders the string.
 */

import { escapeHtml, safeCssColor } from '../../utils/escapeHtml';

export function gtwoPopupHtml(p: {
  label?: unknown;
  chancePct?: unknown;
  chanceBucket?: unknown;
  color?: unknown;
  description?: unknown;
}): string {
  return `<div style="font-size:11px;line-height:1.4;max-width:280px">
            <div style="display:flex;align-items:center;gap:6px;margin-bottom:2px">
              <span style="display:inline-block;width:10px;height:10px;border-radius:2px;background:${safeCssColor(p.color, '#94a3b8')}"></span>
              <strong>${escapeHtml(p.label ?? 'GTWO Area')}</strong>
            </div>
            <div><strong>${escapeHtml(p.chancePct ?? 0)}%</strong> (${escapeHtml(p.chanceBucket ?? 'none')}) · 7-day formation</div>
            ${p.description ? `<div style="color:#475569;font-size:10px;margin-top:2px">${escapeHtml(p.description)}</div>` : ''}
          </div>`;
}

export function modelTrackPopupHtml(
  p: { techId?: unknown; label?: unknown; maxHours?: unknown },
  familyColor: unknown,
): string {
  return `<div style="font-size:11px;line-height:1.4">
            <div style="display:flex;align-items:center;gap:6px">
              <span style="display:inline-block;width:12px;height:3px;background:${safeCssColor(familyColor, '#94a3b8')}"></span>
              <strong>${escapeHtml(p.label ?? p.techId)}</strong>
            </div>
            <div style="color:#64748b">Tech: <code>${escapeHtml(p.techId)}</code> · T+${escapeHtml(p.maxHours ?? 0)}h</div>
          </div>`;
}

export function strikeProbabilityPopupHtml(p: {
  name?: unknown;
  stateUsps?: unknown;
  strikeProbability?: unknown;
  memberCount?: unknown;
  ensembleTotal?: unknown;
  maxIntensityKt?: unknown;
}): string {
  const pct = (Number(p.strikeProbability ?? 0) * 100).toFixed(0);
  return `<div style="font-size:11px;line-height:1.4;min-width:190px">
            <div style="font-weight:700">${escapeHtml(p.name ?? '')}, ${escapeHtml(p.stateUsps ?? '')}</div>
            <div>P(strike): <strong>${pct}%</strong> · ${escapeHtml(p.memberCount ?? 0)}/${escapeHtml(p.ensembleTotal ?? 0)} members</div>
            <div style="color:#64748b">Peak intensity: ${escapeHtml(p.maxIntensityKt ?? 0)} kt</div>
          </div>`;
}
