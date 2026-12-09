import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { fetchJson, postJson } from '../api/client';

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
    placeholder: 'Headline deal terms, limit, deposit, ROL, RARC, modelled ELR, and desk line positioning…',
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

  const memoQ = useQuery({
    queryKey: ['uwMemo', programmeId],
    queryFn: () => fetchJson<UwMemoRecord>(`/api/programmes/${encodeURIComponent(programmeId)}/uw-memo`),
    staleTime: 15_000,
  });

  useEffect(() => {
    if (memoQ.data?.sections) {
      setDraft({ ...EMPTY_SECTIONS, ...memoQ.data.sections });
      setDirty(false);
    } else {
      setDraft(EMPTY_SECTIONS);
      setDirty(false);
    }
    setStatusMsg(null);
  }, [programmeId, memoQ.data]);

  const draftAiMut = useMutation({
    mutationFn: () =>
      postJson<UwMemoRecord>(`/api/programmes/${encodeURIComponent(programmeId)}/uw-memo/draft-ai`, {}),
    onSuccess: (res) => {
      qc.setQueryData(['uwMemo', programmeId], res);
      setDraft({ ...EMPTY_SECTIONS, ...res.sections });
      setDirty(false);
      setStatusMsg(
        `AI Underwriting Memo generated (${res.provider}) from ${res.sourcesUsed.join(', ') || 'deal dossier'}.`,
      );
    },
  });

  const saveMut = useMutation({
    mutationFn: () =>
      fetchJson<UwMemoRecord>(`/api/programmes/${encodeURIComponent(programmeId)}/uw-memo`, {
        method: 'PUT',
        body: JSON.stringify({ sections: draft, updatedBy: 'Underwriter' }),
      }),
    onSuccess: (res) => {
      qc.setQueryData(['uwMemo', programmeId], res);
      setDirty(false);
      setStatusMsg('Underwriting memo saved to database.');
    },
  });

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
            Synthesizes deal documents, exposure/TIV movements, pricing &amp; EP curves, and burn history into editable sections.
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn"
            data-testid="generate-ai-uw-memo-btn"
            onClick={() => draftAiMut.mutate()}
            disabled={draftAiMut.isPending}
          >
            {draftAiMut.isPending ? 'Generating AI Memo…' : 'Generate / Refresh AI Memo'}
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

      {statusMsg && <div className="success-banner" style={{ marginBottom: 10 }}>{statusMsg}</div>}
      {(draftAiMut.isError || saveMut.isError) && (
        <div className="error-banner" style={{ marginBottom: 10 }}>
          {String(((draftAiMut.error ?? saveMut.error) as Error).message)}
        </div>
      )}

      <div className="grid-2" style={{ gap: 10 }}>
        {SECTION_META.map((sec) => (
          <label key={sec.key} style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11 }}>
            <span style={{ fontWeight: 600, color: 'var(--accent-soft)' }}>{sec.title}</span>
            <textarea
              rows={sec.rows}
              value={draft[sec.key]}
              placeholder={sec.placeholder}
              onChange={(e) => {
                const v = e.target.value;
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
