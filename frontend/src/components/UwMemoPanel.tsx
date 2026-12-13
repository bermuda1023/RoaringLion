import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { fetchJson } from '../api/client';
import { noteRefreshStatus, refreshProgrammeNotes } from '../ai/deskApi';

export interface UwMemoSections {
  executiveSummary: string;
  exposureTivMovement: string;
  lossExperienceBurn: string;
  structurePricingEp: string;
  keyTermsConcerns: string;
  recommendationLineSizing: string;
}

export interface UwMemoRecord {
  programmeId: string;
  sections: UwMemoSections;
  provider: string;
  sourcesUsed: string[];
  updatedBy: string;
  updatedAt: string;
}

const EMPTY_SECTIONS: UwMemoSections = {
  executiveSummary: '',
  exposureTivMovement: '',
  lossExperienceBurn: '',
  structurePricingEp: '',
  keyTermsConcerns: '',
  recommendationLineSizing: '',
};

const SECTION_META: readonly { key: keyof UwMemoSections; title: string; placeholder: string; rows: number }[] = [
  {
    key: 'executiveSummary',
    title: '1. Executive Summary',
    placeholder: 'Headline deal terms, limit, deposit, ROL, RARC, modelled ELR, and platform line positioning…',
    rows: 3,
  },
  {
    key: 'exposureTivMovement',
    title: '2. Exposure & TIV Movement',
    placeholder: 'YoY TIV growth, regional concentration shifts, geocoding/data quality, and prior-year comparisons…',
    rows: 3,
  },
  {
    key: 'lossExperienceBurn',
    title: '3. Loss Experience & Burn',
    placeholder: 'Historical claims, PCS-mapped events, trended burning cost, and fitted Pareto/GPD benchmarks…',
    rows: 3,
  },
  {
    key: 'structurePricingEp',
    title: '4. Structure, Pricing & EP Movement',
    placeholder: 'Layer-by-layer attachment/limit, ROL, ELR, rate adequacy, and OEP/AEP EP curve movements…',
    rows: 4,
  },
  {
    key: 'keyTermsConcerns',
    title: '5. Key Terms, Exclusions & Concerns',
    placeholder: 'Slip wording, hours clause, reinstatements, unlinked layers, or underwriting red flags…',
    rows: 3,
  },
  {
    key: 'recommendationLineSizing',
    title: '6. Recommendation & Line Sizing',
    placeholder: 'Recommended written / est. signed / signed line and marginal portfolio tail hurdle rationale…',
    rows: 3,
  },
];

export function UwMemoPanel({ programmeId }: { programmeId: string }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<UwMemoSections>(EMPTY_SECTIONS);
  const [dirty, setDirty] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState<{ completed: number; total: number } | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const dirtyKeys = useRef<Set<keyof UwMemoSections>>(new Set());
  const refreshRun = useRef(0);

  const memoQ = useQuery({
    queryKey: ['uwMemo', programmeId],
    queryFn: () => fetchJson<UwMemoRecord>(`/api/programmes/${encodeURIComponent(programmeId)}/uw-memo`),
    staleTime: 15_000,
  });

  useEffect(() => {
    dirtyKeys.current = new Set();
    refreshRun.current += 1;
    setRefreshing(null);
    setRefreshError(null);
  }, [programmeId]);

  useEffect(() => () => {
    refreshRun.current += 1;
  }, []);

  useEffect(() => {
    const sections = memoQ.data?.sections;
    setDraft((current) => {
      const next = { ...EMPTY_SECTIONS, ...(sections ?? {}) };
      for (const key of dirtyKeys.current) next[key] = current[key];
      return next;
    });
    if (dirtyKeys.current.size === 0) setDirty(false);
    setStatusMsg(null);
  }, [programmeId, memoQ.data]);

  const saveMut = useMutation({
    mutationFn: () =>
      fetchJson<UwMemoRecord>(`/api/programmes/${encodeURIComponent(programmeId)}/uw-memo`, {
        method: 'PUT',
        body: JSON.stringify({ sections: draft, updatedBy: 'Underwriter' }),
      }),
    onSuccess: (res) => {
      dirtyKeys.current = new Set();
      qc.setQueryData(['uwMemo', programmeId], res);
      setDirty(false);
      setStatusMsg('Underwriting memo saved to database.');
    },
  });

  const onRefresh = () => {
    const run = ++refreshRun.current;
    setRefreshError(null);
    setRefreshing({ completed: 0, total: 0 });
    void (async () => {
      try {
        let status = await refreshProgrammeNotes(programmeId);
        if (refreshRun.current !== run) return;
        setRefreshing({ completed: status.completed, total: status.total });
        while (status.state === 'RUNNING') {
          await new Promise((resolve) => setTimeout(resolve, 250));
          if (refreshRun.current !== run) return;
          status = await noteRefreshStatus(programmeId);
          if (refreshRun.current !== run) return;
          setRefreshing({ completed: status.completed, total: status.total });
        }
        setRefreshing(null);
        setRefreshError(status.providerError ? status.providerError : null);
        void qc.invalidateQueries({ queryKey: ['uwMemo', programmeId] });
      } catch (err) {
        if (refreshRun.current !== run) return;
        setRefreshing(null);
        setRefreshError(err instanceof Error ? err.message : String(err));
      }
    })();
  };

  const memo = memoQ.data;

  return (
    <div className="panel" data-testid="uw-memo-panel" style={{ marginBottom: 12 }}>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: 10,
          flexWrap: 'wrap',
          marginBottom: 10,
        }}
      >
        <div>
          <div className="panel-title" style={{ marginBottom: 2 }}>
            AI Underwriting Committee Memo
          </div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            The platform fills each topic from the programme files. A topic stays empty when the files have nothing for it. An edit you save is kept.
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn"
            data-testid="refresh-notes"
            disabled={refreshing !== null}
            onClick={onRefresh}
          >
            {refreshing
              ? refreshing.total > 0
                ? `Refreshing… ${refreshing.completed}/${refreshing.total}`
                : 'Refreshing…'
              : 'Refresh notes'}
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => saveMut.mutate()}
            disabled={!dirty || saveMut.isPending}
          >
            {saveMut.isPending ? 'Saving…' : dirty ? 'Save Memo' : 'Saved'}
          </button>
        </div>
      </div>

      {memo && (memo.sourcesUsed?.length > 0 || memo.updatedAt) && (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10, fontSize: 11 }}>
          <span className="badge">{memo.provider}</span>
          {memo.sourcesUsed.map((s) => (
            <span key={s} className="badge" style={{ background: 'var(--surface-2)', color: 'var(--text-muted)' }}>
              {s}
            </span>
          ))}
          {memo.updatedAt && (
            <span style={{ marginLeft: 'auto', color: 'var(--text-faint)' }}>
              Updated {new Date(memo.updatedAt).toLocaleString()} · {memo.updatedBy}
            </span>
          )}
        </div>
      )}

      {refreshError && (
        <div className="error-banner" data-testid="uw-memo-refresh-error" style={{ marginBottom: 10 }}>
          {refreshError}
        </div>
      )}
      {statusMsg && <div className="success-banner" style={{ marginBottom: 10 }}>{statusMsg}</div>}
      {(saveMut.isError) && (
        <div className="error-banner" style={{ marginBottom: 10 }}>
          {String((saveMut.error as Error).message)}
        </div>
      )}

      <div className="grid-2" style={{ gap: 10 }}>
        {SECTION_META.map((sec) => (
          <label key={sec.key} style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11 }}>
            <span style={{ fontWeight: 600, color: 'var(--accent-soft)' }}>{sec.title}</span>
            <textarea
              rows={sec.rows}
              aria-label={sec.title}
              data-testid={`uw-memo-${sec.key}`}
              value={draft[sec.key]}
              placeholder={sec.placeholder}
              onChange={(e) => {
                const v = e.target.value;
                dirtyKeys.current.add(sec.key);
                setDraft((prev) => ({ ...prev, [sec.key]: v }));
                setDirty(true);
                setStatusMsg(null);
              }}
              style={{ width: '100%', fontSize: 12, lineHeight: 1.45 }}
            />
          </label>
        ))}
      </div>
    </div>
  );
}
