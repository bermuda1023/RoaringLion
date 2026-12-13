import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { acceptDraft, listDrafts, noteRefreshStatus, refreshProgrammeNotes, updateDraft } from '../ai/deskApi';
import { SECTION_BY_KEY, type SectionKey } from '../ai/sections';
import type { NoteDraft } from '../ai/types';

export function NoteDraftReview({ programmeId }: { programmeId: string }) {
  const qc = useQueryClient();
  const draftsQ = useQuery({
    queryKey: ['ai-drafts', programmeId],
    queryFn: () => listDrafts(programmeId),
  });
  const [text, setText] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState<{ completed: number; total: number } | null>(null);
  const applied = useRef<Record<string, string>>({});
  const refreshRun = useRef(0);

  useEffect(() => {
    const drafts = draftsQ.data ?? [];
    setText((current) => {
      const next: Record<string, string> = {};
      for (const draft of drafts) {
        const baseline = applied.current[draft.draftId];
        const local = current[draft.draftId];
        const unsaved =
          baseline !== undefined && local !== undefined && local !== baseline && local !== draft.body;
        if (unsaved) {
          next[draft.draftId] = local;
        } else {
          next[draft.draftId] = draft.body;
          applied.current[draft.draftId] = draft.body;
        }
      }
      return next;
    });
  }, [draftsQ.data]);

  const acceptMut = useMutation({
    mutationFn: async (draft: NoteDraft) => {
      const edited = (text[draft.draftId] ?? draft.body).trim();
      if (!edited) throw new Error('Draft text is empty.');
      if (edited !== draft.body) await updateDraft(draft.draftId, edited);
      return acceptDraft(draft.draftId, 'Underwriter');
    },
    onSuccess: () => {
      setError(null);
      void qc.invalidateQueries({ queryKey: ['ai-drafts', programmeId] });
      void qc.invalidateQueries({ queryKey: ['contractDossier', programmeId] });
    },
    onError: (err) => setError(err instanceof Error ? err.message : String(err)),
  });

  useEffect(() => () => {
    refreshRun.current += 1;
  }, []);

  const onRefresh = () => {
    const run = ++refreshRun.current;
    setError(null);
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
        setError(status.providerError ? status.providerError : null);
        void qc.invalidateQueries({ queryKey: ['ai-drafts', programmeId] });
      } catch (err) {
        if (refreshRun.current !== run) return;
        setRefreshing(null);
        setError(err instanceof Error ? err.message : String(err));
      }
    })();
  };

  const saveMut = useMutation({
    mutationFn: async (draft: NoteDraft) => updateDraft(draft.draftId, (text[draft.draftId] ?? draft.body).trim()),
    onSuccess: () => {
      setError(null);
      void qc.invalidateQueries({ queryKey: ['ai-drafts', programmeId] });
    },
    onError: (err) => setError(err instanceof Error ? err.message : String(err)),
  });

  const drafts = draftsQ.data ?? [];

  return (
    <div className="panel" data-testid="note-draft-review">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 6 }}>
        <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>Section drafts</div>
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
      </div>
      <p style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 0 }}>
        A section refreshes when a file is added or you choose Refresh notes. An edit you saved is kept. Accept appends this exact text as a note.
      </p>
      {error ? <div className="error-banner" style={{ marginBottom: 8 }}>{error}</div> : null}
      {draftsQ.isError ? (
        <div className="error-banner">{String((draftsQ.error as Error).message)}</div>
      ) : drafts.length === 0 ? (
        <div style={{ color: 'var(--text-faint)', fontSize: 12 }}>No section draft is waiting.</div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {drafts.map((draft) => {
            const section = SECTION_BY_KEY[draft.section as SectionKey];
            const label = section?.label ?? draft.section;
            return (
              <div key={draft.draftId} data-testid={`note-draft-${draft.section}`}>
                <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>{label}</div>
                {draft.sourcedFallback ? (
                  <p role="status" data-testid={`note-fallback-${draft.section}`}>
                    Data-only draft. A provider did not write this text.
                  </p>
                ) : (
                  <p className="ask-muted" data-testid={`note-provider-${draft.section}`}>
                    {draft.provider}
                    {draft.model ? ` · ${draft.model}` : ''}
                  </p>
                )}
                {draft.sources.length > 0 ? (
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
                    {draft.sources.map((source) => (
                      <span key={source.id} className="badge" title={source.detail ?? source.id}>
                        {source.label}
                      </span>
                    ))}
                  </div>
                ) : null}
                <textarea
                  aria-label={`${label} draft`}
                  rows={5}
                  value={text[draft.draftId] ?? draft.body}
                  onChange={(event) => {
                    const value = event.target.value;
                    setText((current) => ({ ...current, [draft.draftId]: value }));
                    setError(null);
                  }}
                  style={{ width: '100%', fontSize: 12, lineHeight: 1.45 }}
                />
                <div style={{ display: 'flex', gap: 8, marginTop: 6 }}>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    disabled={saveMut.isPending}
                    onClick={() => saveMut.mutate(draft)}
                  >
                    Save draft
                  </button>
                  <button
                    type="button"
                    className="btn"
                    disabled={acceptMut.isPending}
                    onClick={() => acceptMut.mutate(draft)}
                  >
                    Accept
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
