import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../api/client';
import { rememberAuditName, rememberedAuditName } from '../audit/rememberedName';

export interface BindLayerPreview {
  nodeId: string;
  layerCode: string;
  label: string;
  status: string;
  canBind: boolean;
  reason: string | null;
  pricingNodeId: string | null;
  noLossData?: boolean;
  noLossDataWarning?: string | null;
}

export function BindLayersDialog({
  programmeId,
  title,
  expectedVersion,
  onClose,
  onBound,
}: {
  programmeId: string;
  title: string;
  expectedVersion?: number;
  onClose: () => void;
  onBound: () => void;
}) {
  const [rows, setRows] = useState<BindLayerPreview[] | null>(null);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [actorName, setActorName] = useState(rememberedAuditName);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const dialogRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .bindPreview(programmeId)
      .then((preview) => {
        if (cancelled) return;
        setRows(preview);
        const next: Record<string, boolean> = {};
        for (const row of preview) next[row.nodeId] = row.canBind;
        setSelected(next);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [programmeId]);

  useEffect(() => {
    const node = dialogRef.current;
    if (!node) return;
    const previouslyFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    node.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      previouslyFocused?.focus();
    };
  }, [onClose]);

  const chosen = useMemo(
    () => (rows ?? []).filter((row) => selected[row.nodeId]).map((row) => row.nodeId),
    [rows, selected],
  );
  const missingLoss = useMemo(
    () => (rows ?? []).filter((row) => selected[row.nodeId] && row.noLossData),
    [rows, selected],
  );

  const submit = async () => {
    setError(null);
    if (!actorName.trim()) {
      setError('Enter the name of the person binding these layers.');
      return;
    }
    if (chosen.length === 0) {
      setError('Choose at least one layer to bind.');
      return;
    }
    setPending(true);
    try {
      rememberAuditName(actorName);
      await api.bindProgramme(programmeId, {
        layerIds: chosen,
        actorName: actorName.trim(),
        expectedVersion,
      });
      onBound();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setPending(false);
    }
  };

  return createPortal(
    <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <div
        ref={dialogRef}
        className="modal-card"
        role="dialog"
        aria-modal="true"
        aria-label={`Bind layers on ${title}`}
        tabIndex={-1}
      >
        <h3 style={{ marginTop: 0 }}>Bind layers — {title}</h3>
        <p style={{ fontSize: 13, color: 'var(--text-muted)' }}>
          Choose the layers to bind. Selected layers bind together or not at all. A layer can be bound only when it is
          Authorized or Firm Order and a Pricing Output on this deal prices that same layer. The name is stored as entered
          and is not verified.
        </p>
        {rows == null && !error && <p>Loading layers…</p>}
        {rows && (
          <ul style={{ listStyle: 'none', padding: 0, margin: '0 0 12px' }}>
            {rows.map((row) => (
              <li key={row.nodeId} style={{ marginBottom: 8 }}>
                <label style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                  <input
                    type="checkbox"
                    checked={Boolean(selected[row.nodeId])}
                    disabled={!row.canBind}
                    onChange={(e) => setSelected((prev) => ({ ...prev, [row.nodeId]: e.target.checked }))}
                  />
                  <span>
                    <strong>
                      {row.layerCode || row.nodeId} · {row.label}
                    </strong>
                    <span style={{ display: 'block', fontSize: 12, color: 'var(--text-muted)' }}>
                      {row.status}
                      {row.reason ? ` — ${row.reason}` : ' — ready to bind'}
                    </span>
                    {row.noLossData && (
                      <span style={{ display: 'block', fontSize: 12, color: 'var(--warning)' }}>
                        {row.noLossDataWarning ||
                          'This layer has no loss data. Its expected loss is unknown and not zero.'}
                      </span>
                    )}
                  </span>
                </label>
              </li>
            ))}
          </ul>
        )}
        <label style={{ display: 'block', fontSize: 12, marginBottom: 12 }}>
          Bound by
          <input
            aria-label="Bound by"
            value={actorName}
            onChange={(e) => setActorName(e.target.value)}
            style={{ width: '100%', marginTop: 3 }}
          />
        </label>
        {missingLoss.length > 0 && (
          <p role="status" style={{ color: 'var(--warning)', fontSize: 13 }}>
            {missingLoss.length === 1
              ? `${missingLoss[0].layerCode || missingLoss[0].nodeId} has no loss data. Its expected loss is unknown and not zero. You can still bind it.`
              : `${missingLoss.map((row) => row.layerCode || row.nodeId).join(', ')} have no loss data. Their expected loss is unknown and not zero. You can still bind them.`}
          </p>
        )}
        {error && (
          <p role="alert" style={{ color: 'var(--negative)', fontSize: 13 }}>
            {error}
          </p>
        )}
        <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={pending}>
            Cancel
          </button>
          <button type="button" className="btn" onClick={() => void submit()} disabled={pending || rows == null}>
            {pending ? 'Binding…' : 'Bind selected layers'}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
