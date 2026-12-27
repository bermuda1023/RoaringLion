import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import { ProgrammeSearchChooser } from '../components/ProgrammeSearchChooser';
import { UwMemoPanel } from '../components/UwMemoPanel';
import type { ProgrammeDeal } from '../types/contracts';

interface ProgrammeNote {
  noteId: string;
  programmeId: string;
  cedentName: string;
  author: string;
  category: string;
  body: string;
  createdAt: string;
}

interface NotesDossierResponse {
  notes?: ProgrammeNote[];
}

export function UnderwritingNotes({
  programme,
  programmes,
  isLoading,
  focusNoteId,
  onSelectProgramme,
  onClearProgramme,
  onOpenStudio,
}: {
  programme: ProgrammeDeal | null;
  programmes: ProgrammeDeal[];
  isLoading?: boolean;
  focusNoteId?: string | null;
  onSelectProgramme: (id: string) => void;
  onClearProgramme: () => void;
  onOpenStudio?: (id: string) => void;
}) {
  const qc = useQueryClient();
  const [noteScope, setNoteScope] = useState<'programme' | 'cedent'>('programme');
  const [noteCategory, setNoteCategory] = useState('UNDERWRITING');
  const [noteAuthor, setNoteAuthor] = useState('');
  const [noteBody, setNoteBody] = useState('');

  const programmeId = programme?.programmeId ?? '';

  const dossierQ = useQuery({
    queryKey: ['contractDossier', programmeId],
    queryFn: () => fetchJson<NotesDossierResponse>(`/api/contracts/${encodeURIComponent(programmeId)}/dossier`),
    enabled: Boolean(programmeId),
  });

  const addNoteMut = useMutation({
    mutationFn: () =>
      postJson(`/api/contracts/${encodeURIComponent(programmeId)}/notes`, {
        author: noteAuthor,
        category: noteCategory,
        body: noteBody,
      }),
    onSuccess: () => {
      setNoteBody('');
      qc.invalidateQueries({ queryKey: ['contractDossier', programmeId] });
    },
  });

  const rawNotes = Array.isArray(dossierQ.data?.notes) ? dossierQ.data.notes : [];
  const visibleNotes = rawNotes.filter((n) => (noteScope === 'cedent' ? true : n.programmeId === programmeId));
  const visibleNoteKey = visibleNotes.map((n) => n.noteId).join('\0');

  useEffect(() => {
    if (!focusNoteId || !programmeId) return;
    // If the focused note belongs to another programme of the same cedent, expand scope automatically.
    const inProg = rawNotes.some((n) => n.noteId === focusNoteId && n.programmeId === programmeId);
    const inCedent = rawNotes.some((n) => n.noteId === focusNoteId);
    if (!inProg && inCedent && noteScope !== 'cedent') {
      setNoteScope('cedent');
      return;
    }
    const escaped =
      typeof CSS !== 'undefined' && typeof CSS.escape === 'function'
        ? CSS.escape(focusNoteId)
        : focusNoteId.replace(/["\\]/g, '\\$&');
    const node = document.querySelector(`[data-note-id="${escaped}"]`);
    if (node instanceof HTMLElement && typeof node.scrollIntoView === 'function') {
      node.scrollIntoView({ block: 'nearest' });
    }
  }, [focusNoteId, programmeId, noteScope, rawNotes, visibleNoteKey]);

  if (!programme) {
    return (
      <ProgrammeSearchChooser
        programmes={programmes}
        isLoading={isLoading}
        onSelect={onSelectProgramme}
      />
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }} data-testid="underwriting-notes-page">
      <div className="page-actions">
        <button type="button" className="btn btn-ghost" onClick={onClearProgramme}>
          Switch Programme
        </button>
        {onOpenStudio && (
          <button type="button" className="btn" onClick={() => onOpenStudio(programme.programmeId)}>
            Open in Structuring Studio
          </button>
        )}
      </div>

      <UwMemoPanel programmeId={programme.programmeId} />

      <div className="grid-2">
        <div className="panel">
          <div style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)', marginBottom: 8 }}>
            Add Underwriting / Pricing / Broker Note
          </div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
            <select
              aria-label="Note category"
              value={noteCategory}
              onChange={(e) => setNoteCategory(e.target.value)}
            >
              <option value="UNDERWRITING">UNDERWRITING</option>
              <option value="PRICING">PRICING</option>
              <option value="BROKER">BROKER</option>
              <option value="MODELING">MODELING</option>
              <option value="CLAIMS">CLAIMS</option>
            </select>
            <input
              value={noteAuthor}
              onChange={(e) => setNoteAuthor(e.target.value)}
              placeholder="Author"
              autoComplete="off"
              style={{ width: 140 }}
            />
          </div>
          <textarea
            rows={4}
            value={noteBody}
            onChange={(e) => setNoteBody(e.target.value)}
            placeholder="Record underwriting rationale, broker call notes, attachment/reinstatement negotiations, or model adjustments..."
            style={{ width: '100%', marginBottom: 8 }}
          />
          <button
            type="button"
            className="btn"
            onClick={() => addNoteMut.mutate()}
            disabled={!noteBody.trim() || addNoteMut.isPending}
          >
            {addNoteMut.isPending ? 'Posting…' : 'Post Timestamped Note'}
          </button>
        </div>

        <div className="panel">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
            <span style={{ fontWeight: 600, fontSize: 12, color: 'var(--accent-soft)' }}>Discussion Trail</span>
            <div style={{ display: 'flex', gap: 6 }}>
              <button
                type="button"
                className={`tab ${noteScope === 'programme' ? 'active' : ''}`}
                onClick={() => setNoteScope('programme')}
              >
                This Programme
              </button>
              <button
                type="button"
                className={`tab ${noteScope === 'cedent' ? 'active' : ''}`}
                onClick={() => setNoteScope('cedent')}
              >
                Same Cedent
              </button>
            </div>
          </div>
          {visibleNotes.length === 0 ? (
            <div style={{ color: 'var(--text-faint)', fontSize: 12 }}>No notes recorded yet.</div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {visibleNotes.map((n) => (
                <div
                  key={n.noteId}
                  data-note-id={n.noteId}
                  data-note-focus={n.noteId === focusNoteId ? 'true' : 'false'}
                  style={{
                    background: n.noteId === focusNoteId ? 'var(--accent-bg)' : 'var(--surface)',
                    border: `1px solid ${n.noteId === focusNoteId ? 'var(--accent)' : 'var(--border-strong)'}`,
                    borderRadius: 6,
                    padding: 10,
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, marginBottom: 4 }}>
                    <span>
                      <span className="badge" style={{ marginRight: 6 }}>
                        {n.category}
                      </span>
                      <strong>{n.author}</strong>
                    </span>
                    <span style={{ color: 'var(--text-faint)' }}>
                      {new Date(n.createdAt).toLocaleString()}
                    </span>
                  </div>
                  <div style={{ fontSize: 12, lineHeight: 1.45 }}>{n.body}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
