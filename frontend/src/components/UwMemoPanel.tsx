import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { fetchJson } from '../api/client';
import { noteRefreshStatus, refreshProgrammeNotes } from '../ai/deskApi';
import {
  insertMarkdownTable,
  MemoMarkdown,
  prefixLines,
  refreshNotesLabel,
  wrapSelection,
  type TextEdit,
} from './memoMarkdown';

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

function MemoEditor({
  title,
  value,
  rows,
  saving,
  onChange,
  onSave,
  onCancel,
}: {
  title: string;
  value: string;
  rows: number;
  saving: boolean;
  onChange: (value: string) => void;
  onSave: () => void;
  onCancel: () => void;
}) {
  const areaRef = useRef<HTMLTextAreaElement>(null);
  const selection = useRef({ start: 0, end: 0 });

  useEffect(() => {
    const node = areaRef.current;
    if (!node) return;
    node.focus();
    const end = node.value.length;
    node.setSelectionRange(end, end);
  }, []);

  const remember = () => {
    const node = areaRef.current;
    if (!node) return;
    selection.current = { start: node.selectionStart ?? 0, end: node.selectionEnd ?? 0 };
  };

  const apply = (next: TextEdit) => {
    onChange(next.value);
    requestAnimationFrame(() => {
      const node = areaRef.current;
      if (!node) return;
      node.focus();
      node.setSelectionRange(next.selectionStart, next.selectionEnd);
    });
  };

  const format = (kind: 'bold' | 'italic' | 'heading' | 'bullet' | 'table') => {
    const { start, end } = selection.current;
    if (kind === 'bold') apply(wrapSelection(value, start, end, '**', '**'));
    else if (kind === 'italic') apply(wrapSelection(value, start, end, '*', '*'));
    else if (kind === 'heading') apply(prefixLines(value, start, end, '## '));
    else if (kind === 'bullet') apply(prefixLines(value, start, end, '- '));
    else apply(insertMarkdownTable(value, start, end));
  };

  return (
    <div className="uw-memo-editor-wrap">
      <div className="uw-memo-toolbar" role="toolbar" aria-label={`${title} formatting`}>
        {([
          ['bold', 'Bold'],
          ['italic', 'Italic'],
          ['heading', 'Heading'],
          ['bullet', 'Bullet list'],
          ['table', 'Insert table'],
        ] as const).map(([kind, label]) => (
          <button
            key={kind}
            type="button"
            className="btn btn-ghost"
            aria-label={label}
            onMouseDown={(event) => {
              event.preventDefault();
              remember();
            }}
            onClick={() => {
              remember();
              format(kind);
            }}
          >
            {label === 'Bold' ? <strong>B</strong> : label === 'Italic' ? <em>I</em> : label}
          </button>
        ))}
      </div>
      <textarea
        ref={areaRef}
        className="uw-memo-editor"
        rows={Math.max(rows, 8)}
        aria-label={`${title} markdown`}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        onSelect={remember}
        spellCheck
      />
      <div className="uw-memo-editor-actions">
        <button type="button" className="btn btn-ghost" onClick={onCancel}>
          Cancel
        </button>
        <button type="button" className="btn" onClick={onSave} disabled={saving} data-testid="uw-memo-save">
          {saving ? 'Saving…' : 'Save'}
        </button>
      </div>
    </div>
  );
}

export function UwMemoPanel({ programmeId }: { programmeId: string }) {
  const qc = useQueryClient();
  const [draft, setDraft] = useState<UwMemoSections>(EMPTY_SECTIONS);
  const [dirty, setDirty] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState<{ completed: number; total: number } | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [editingKey, setEditingKey] = useState<keyof UwMemoSections | null>(null);
  const dirtyKeys = useRef<Set<keyof UwMemoSections>>(new Set());
  const refreshRun = useRef(0);
  const draftRef = useRef(draft);
  const editBaseline = useRef<{ key: keyof UwMemoSections; value: string } | null>(null);
  const keepStatus = useRef(false);
  draftRef.current = draft;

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
    setEditingKey(null);
    editBaseline.current = null;
  }, [programmeId]);

  useEffect(() => () => {
    refreshRun.current += 1;
  }, []);

  useEffect(() => {
    const sections = memoQ.data?.sections;
    setDraft((current) => {
      const next = { ...EMPTY_SECTIONS, ...(sections ?? {}) };
      for (const key of dirtyKeys.current) next[key] = current[key];
      draftRef.current = next;
      return next;
    });
    if (dirtyKeys.current.size === 0) setDirty(false);
    if (keepStatus.current) keepStatus.current = false;
    else setStatusMsg(null);
  }, [programmeId, memoQ.data]);

  const saveMut = useMutation({
    mutationFn: (sections?: UwMemoSections) =>
      fetchJson<UwMemoRecord>(`/api/programmes/${encodeURIComponent(programmeId)}/uw-memo`, {
        method: 'PUT',
        body: JSON.stringify({ sections: sections ?? draftRef.current, updatedBy: 'Underwriter' }),
      }),
    onSuccess: (res) => {
      dirtyKeys.current = new Set();
      editBaseline.current = null;
      keepStatus.current = true;
      qc.setQueryData(['uwMemo', programmeId], res);
      setDirty(false);
      setEditingKey(null);
      setStatusMsg('Underwriting memo saved to database.');
    },
  });

  const writeSection = (key: keyof UwMemoSections, value: string) => {
    dirtyKeys.current.add(key);
    const next = { ...draftRef.current, [key]: value };
    draftRef.current = next;
    setDraft(next);
    setDirty(true);
    setStatusMsg(null);
  };

  const openEditor = (key: keyof UwMemoSections) => {
    editBaseline.current = { key, value: draftRef.current[key] };
    setEditingKey(key);
  };

  const cancelEditor = (key: keyof UwMemoSections) => {
    const baseline = editBaseline.current?.key === key ? editBaseline.current.value : draftRef.current[key];
    const server = memoQ.data?.sections?.[key] ?? '';
    if (baseline === server) dirtyKeys.current.delete(key);
    else dirtyKeys.current.add(key);
    const next = { ...draftRef.current, [key]: baseline };
    draftRef.current = next;
    setDraft(next);
    setDirty(dirtyKeys.current.size > 0);
    setEditingKey(null);
    editBaseline.current = null;
    setStatusMsg(null);
  };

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
  const refreshLabel = refreshing ? refreshNotesLabel(refreshing) : 'Refresh notes';

  return (
    <div className="panel uw-memo-panel" data-testid="uw-memo-panel" style={{ marginBottom: 12 }}>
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
            aria-live="polite"
            disabled={refreshing !== null}
            onClick={onRefresh}
          >
            {refreshing ? <span className="uw-memo-spinner" aria-hidden="true" /> : null}
            {refreshLabel}
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            onClick={() => saveMut.mutate(draftRef.current)}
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

      <div className="uw-memo-grid">
        {SECTION_META.map((sec) => {
          const text = draft[sec.key];
          const filled = text.trim().length > 0;
          const editing = editingKey === sec.key;
          return (
            <section key={sec.key} className="uw-memo-card" aria-label={sec.title} data-testid={`uw-memo-${sec.key}`}>
              <div className="uw-memo-card-head">
                <div className="uw-memo-card-title">{sec.title}</div>
                {filled && !editing ? (
                  <button
                    type="button"
                    className="btn btn-ghost uw-memo-icon-btn"
                    aria-label={`Edit ${sec.title}`}
                    onClick={() => openEditor(sec.key)}
                  >
                    Edit
                  </button>
                ) : null}
              </div>
              {editing ? (
                <MemoEditor
                  title={sec.title}
                  value={text}
                  rows={sec.rows}
                  saving={saveMut.isPending}
                  onChange={(value) => writeSection(sec.key, value)}
                  onSave={() => saveMut.mutate(draftRef.current)}
                  onCancel={() => cancelEditor(sec.key)}
                />
              ) : filled ? (
                <div
                  className="uw-memo-view"
                  data-testid={`uw-memo-view-${sec.key}`}
                  onClick={() => openEditor(sec.key)}
                >
                  <MemoMarkdown source={text} />
                </div>
              ) : (
                <div className="uw-memo-empty" data-testid={`uw-memo-empty-${sec.key}`}>
                  <p>{sec.placeholder}</p>
                  <button
                    type="button"
                    className="btn btn-ghost uw-memo-icon-btn"
                    aria-label={`Add ${sec.title}`}
                    onClick={() => openEditor(sec.key)}
                  >
                    Add
                  </button>
                </div>
              )}
            </section>
          );
        })}
      </div>
    </div>
  );
}
