import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import {
  acceptDraft,
  askKraken,
  createDraft,
  dismissDraft,
  getAiSettings,
  getDraft,
  listDrafts,
  listGenerations,
  saveSectionInstructions,
  saveSectionModes,
} from '../ai/deskApi';
import {
  draftsToLoad,
  finishedGenerations,
  generationForSection,
  hasRunningGeneration,
  nextGenerationPollDelay,
} from '../ai/generations';
import {
  SUPERSEDED_NOTICE,
  acceptWouldSaveDisplayed,
  applyPending,
  isSupersededError,
  mergeSectionDrafts,
} from '../ai/reviewQueue';
import {
  SECTION_BY_KEY,
  SECTIONS,
  instructionsAfterEdit,
  type SectionKey,
  type SectionMode,
} from '../ai/sections';
import { destinationForSource, type SourceDestination } from '../ai/sourceLinks';
import type { AiGeneration, AskResponse, NoteDraft, NoteScope } from '../ai/types';
import { AskComparison, SourceList } from './AskComparison';
import '../styles/ask-kraken.css';

const PROVIDER_LABEL: Record<string, string> = {
  GEMINI: 'Google Gemini',
  ANTHROPIC: 'Anthropic Claude',
  OPENAI: 'OpenAI',
  OPENAI_COMPATIBLE: 'Custom or local model',
  DATA_SYNTHESIS: 'Data-only fallback',
  AUTO: 'Auto-detect',
};

export interface AskProgrammeContext {
  programmeId: string;
  cedentName: string;
  programmeName: string;
  renewalPeriod: string;
}

const MODE_OPTIONS: { value: SectionMode; label: string }[] = [
  { value: 'OFF', label: 'Off' },
  { value: 'MANUAL', label: 'Manual' },
  { value: 'DRAFT_ON_RENEWAL', label: 'Draft on renewal' },
];

function FallbackLabel({ sourced }: { sourced: boolean }) {
  if (!sourced) return null;
  return (
    <p className="ask-fallback" data-testid="ask-fallback" role="status">
      Data-only fallback. No provider response was available.
    </p>
  );
}

export function AskKrakenPanel({
  open,
  onOpenChange,
  onOpenSettings,
  programme,
  onOpenSource,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onOpenSettings: () => void;
  programme: AskProgrammeContext | null;
  onOpenSource: (destination: SourceDestination) => void;
}) {
  const qc = useQueryClient();
  const programmeId = programme?.programmeId ?? null;
  const [section, setSection] = useState<SectionKey>('EXECUTIVE_SUMMARY');
  const [scope, setScope] = useState<NoteScope>('programme');
  const [question, setQuestion] = useState('');
  const [instructionText, setInstructionText] = useState('');
  const [author, setAuthor] = useState('Underwriter');
  const [bySection, setBySection] = useState<Partial<Record<SectionKey, NoteDraft>>>({});
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [askResult, setAskResult] = useState<AskResponse | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [generations, setGenerations] = useState<AiGeneration[]>([]);
  const [pollExhausted, setPollExhausted] = useState(false);
  const [pollToken, setPollToken] = useState(0);
  const [savedNoteId, setSavedNoteId] = useState<string | null>(null);
  const [instructionDirty, setInstructionDirty] = useState(false);
  const bySectionRef = useRef(bySection);
  bySectionRef.current = bySection;
  const sectionRef = useRef(section);
  sectionRef.current = section;
  const retired = useRef(new Set<string>());
  const seenGenerations = useRef<AiGeneration[]>([]);

  const settingsQ = useQuery({
    queryKey: ['ai-settings'],
    queryFn: getAiSettings,
    enabled: open,
  });
  const draftsQ = useQuery({
    queryKey: ['ai-drafts', programmeId],
    queryFn: () => listDrafts(programmeId!),
    enabled: open && Boolean(programmeId),
  });

  useEffect(() => {
    if (!settingsQ.data || instructionDirty) return;
    setInstructionText(settingsQ.data.sectionInstructions[section] ?? '');
  }, [settingsQ.data, section, instructionDirty]);

  useEffect(() => {
    setBySection({});
    setNotice(null);
    setAskResult(null);
    setSavedNoteId(null);
    setGenerations([]);
    seenGenerations.current = [];
    retired.current.clear();
  }, [programmeId]);

  useEffect(() => {
    if (!draftsQ.data) return;
    const visible = draftsQ.data.filter((draft) => !retired.current.has(draft.draftId) && draft.status === 'PENDING_REVIEW');
    const merged = mergeSectionDrafts(bySectionRef.current, visible);
    const changed = SECTIONS.some(
      (item) =>
        merged.drafts[item.key]?.draftId !== bySectionRef.current[item.key]?.draftId ||
        merged.drafts[item.key]?.body !== bySectionRef.current[item.key]?.body,
    );
    if (changed) setBySection(merged.drafts);
    if (merged.replaced.includes(section)) setNotice(SUPERSEDED_NOTICE);
  }, [draftsQ.data, section]);

  useEffect(() => {
    if (!open || !programmeId) return;
    let cancelled = false;
    let attempt = 0;
    let timer = 0;
    seenGenerations.current = [];
    setPollExhausted(false);

    const tick = async () => {
      try {
        const rows = await listGenerations(programmeId);
        if (cancelled) return;
        const finished = finishedGenerations(seenGenerations.current, rows);
        seenGenerations.current = rows;
        setGenerations(rows);
        if (finished.length) {
          const loaded = (await Promise.all(draftsToLoad(finished).map((id) => getDraft(id).catch(() => null)))).filter(
            (draft): draft is NoteDraft => draft?.status === 'PENDING_REVIEW',
          );
          if (cancelled) return;
          if (loaded.length) {
            let replacedCurrent = false;
            const next = { ...bySectionRef.current };
            for (const draft of loaded) {
              const applied = applyPending(next[draft.section] ?? null, draft);
              if (applied.displayed) next[draft.section] = applied.displayed;
              if (applied.notice && draft.section === sectionRef.current) replacedCurrent = true;
            }
            setBySection(next);
            if (replacedCurrent) setNotice(SUPERSEDED_NOTICE);
            if (!next[sectionRef.current]) {
              const surfaced = loaded.find((draft) => next[draft.section]?.draftId === draft.draftId);
              if (surfaced) setSection(surfaced.section);
            }
          }
          qc.setQueryData<NoteDraft[]>(['ai-drafts', programmeId], (current) => {
            const incoming = loaded;
            const kept = (current ?? []).filter(
              (draft) => !incoming.some((next) => next.section === draft.section && next.draftId !== draft.draftId),
            );
            const ids = new Set(kept.map((draft) => draft.draftId));
            return [...incoming.filter((draft) => !ids.has(draft.draftId)), ...kept];
          });
          void qc.invalidateQueries({ queryKey: ['ai-drafts', programmeId] });
        }
        if (!hasRunningGeneration(rows)) return;
        const delay = nextGenerationPollDelay(attempt);
        attempt += 1;
        if (delay == null) {
          setPollExhausted(true);
          return;
        }
        timer = window.setTimeout(() => void tick(), delay);
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      }
    };

    void tick();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, programmeId, pollToken, qc]);

  const settings = settingsQ.data ?? null;
  const mode = settings?.sectionModes[section] ?? 'OFF';
  const displayed = bySection[section] ?? null;
  const generation = generationForSection(generations, section);
  const generating = generation?.state === 'RUNNING' && !displayed;
  const meta = SECTION_BY_KEY[section];

  const openSource = (sourceId: string) => {
    const destination = destinationForSource(sourceId);
    if (destination) onOpenSource(destination);
  };

  const refreshSuperseded = async (shown: NoteDraft) => {
    const pending = await listDrafts(programmeId!);
    const next = pending.find((draft) => draft.section === shown.section && draft.status === 'PENDING_REVIEW');
    if (next && next.draftId !== shown.draftId) {
      setBySection((prev) => ({ ...prev, [shown.section]: next }));
    }
    setNotice(SUPERSEDED_NOTICE);
    void qc.invalidateQueries({ queryKey: ['ai-drafts', programmeId] });
    setPollToken((value) => value + 1);
  };

  const onAsk = async () => {
    if (!programmeId || !question.trim()) return;
    setBusy('ask');
    setError(null);
    try {
      const result = await askKraken({ programmeId, section, scope, question: question.trim() });
      setAskResult(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const onPrepare = async () => {
    if (!programmeId || mode === 'OFF') return;
    setBusy('draft');
    setError(null);
    try {
      const created = await createDraft({ programmeId, section, scope, question: question.trim() });
      setBySection((prev) => ({ ...prev, [section]: created }));
      setNotice('This is a new draft. Accept saves only the text below.');
      setPollToken((value) => value + 1);
      void qc.invalidateQueries({ queryKey: ['ai-drafts', programmeId] });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const onAccept = async () => {
    if (!programmeId || !displayed || generating) return;
    setBusy('accept');
    setError(null);
    try {
      const fresh = await getDraft(displayed.draftId);
      if (!acceptWouldSaveDisplayed(fresh, displayed)) {
        await refreshSuperseded(displayed);
        return;
      }
      const saved = await acceptDraft(displayed.draftId, author.trim() || 'Underwriter');
      retired.current.add(displayed.draftId);
      setBySection((prev) => {
        const next = { ...prev };
        delete next[section];
        return next;
      });
      setNotice(null);
      setSavedNoteId(saved.acceptedNoteId ?? null);
      void qc.invalidateQueries({ queryKey: ['ai-drafts', programmeId] });
      void qc.invalidateQueries({ queryKey: ['contractDossier', programmeId] });
    } catch (err) {
      if (isSupersededError(err)) {
        await refreshSuperseded(displayed);
        return;
      }
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const onDismiss = async () => {
    if (!programmeId || !displayed) return;
    setBusy('dismiss');
    setError(null);
    try {
      const fresh = await getDraft(displayed.draftId);
      if (fresh.status === 'SUPERSEDED' || fresh.body !== displayed.body) {
        await refreshSuperseded(displayed);
        return;
      }
      await dismissDraft(displayed.draftId);
      retired.current.add(displayed.draftId);
      setBySection((prev) => {
        const next = { ...prev };
        delete next[section];
        return next;
      });
      setNotice(null);
      void qc.invalidateQueries({ queryKey: ['ai-drafts', programmeId] });
    } catch (err) {
      if (isSupersededError(err)) {
        await refreshSuperseded(displayed);
        return;
      }
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const onMode = async (nextMode: SectionMode) => {
    if (!settings) return;
    setError(null);
    try {
      await saveSectionModes(settings, { ...settings.sectionModes, [section]: nextMode });
      void qc.invalidateQueries({ queryKey: ['ai-settings'] });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const onSaveInstruction = async () => {
    if (!settings) return;
    if (instructionText.trim().length > 2000) {
      setError('An instruction can be at most 2000 characters.');
      return;
    }
    setBusy('instruction');
    setError(null);
    try {
      await saveSectionInstructions(settings, instructionsAfterEdit(settings.sectionInstructions, section, instructionText));
      void qc.invalidateQueries({ queryKey: ['ai-settings'] });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const onImport = async (file: File | undefined) => {
    if (!file) return;
    const text = await file.text();
    setInstructionDirty(true);
    setInstructionText(text);
    if (text.trim().length > 2000) setError('That Markdown file is longer than 2000 characters. Shorten it before saving.');
    else setError(null);
  };

  if (!open) {
    return (
      <aside className="ask-panel" data-testid="ask-kraken" aria-label="Ask Kraken">
        <button type="button" className="ask-rail" aria-expanded={false} onClick={() => onOpenChange(true)}>
          Ask Kraken
        </button>
      </aside>
    );
  }

  return (
    <aside className="ask-panel is-open" data-testid="ask-kraken" aria-label="Ask Kraken">
      <div className="ask-head">
        <h2>Ask Kraken</h2>
        <div className="ask-head-actions">
          <button type="button" className="btn btn-ghost" onClick={onOpenSettings}>
            Settings
          </button>
          <button type="button" className="ask-collapse" onClick={() => onOpenChange(false)} aria-label="Close Ask Kraken">
            Close
          </button>
        </div>
      </div>
      <div className="ask-body">
        {error ? <div className="error-banner">{error}</div> : null}
        <>
            {programme ? (
              <>
                {programme.cedentName ? <p className="ask-context-name">{programme.cedentName}</p> : null}
                {programme.programmeName ? <p>{programme.programmeName}</p> : null}
                {programme.renewalPeriod ? <p>Renewal {programme.renewalPeriod}</p> : null}
              </>
            ) : (
              <p>Choose a programme to ask or draft notes.</p>
            )}
            <label className="ask-field">
              Notes section
              <select
                aria-label="Notes section"
                value={section}
                onChange={(event) => {
                  setInstructionDirty(false);
                  setNotice(null);
                  setSection(event.target.value as SectionKey);
                }}
              >
                {SECTIONS.map((item) => (
                  <option key={item.key} value={item.key}>
                    {item.label}
                  </option>
                ))}
              </select>
            </label>
            <p className="ask-muted">{meta.savesAs} Other sections keep their own mode.</p>
            <div className="ask-seg" role="radiogroup" aria-label="Section mode">
              {MODE_OPTIONS.map((item) => (
                <button
                  key={item.value}
                  type="button"
                  role="radio"
                  aria-checked={mode === item.value}
                  onClick={() => void onMode(item.value)}
                >
                  {item.label}
                </button>
              ))}
            </div>
            <div className="ask-seg" role="radiogroup" aria-label="Notes in scope">
              <button type="button" role="radio" aria-checked={scope === 'programme'} onClick={() => setScope('programme')}>
                This programme
              </button>
              <button type="button" role="radio" aria-checked={scope === 'cedent'} onClick={() => setScope('cedent')}>
                This cedent
              </button>
            </div>
            <label className="ask-field">
              Instruction
              <textarea
                aria-label="Section instruction"
                rows={4}
                value={instructionText}
                onChange={(event) => {
                  setInstructionDirty(true);
                  setInstructionText(event.target.value);
                }}
              />
            </label>
            <div className="ask-actions">
              <label className="btn btn-ghost">
                Import Markdown
                <input
                  aria-label="Import Markdown"
                  type="file"
                  accept=".md,.markdown,.txt,text/markdown"
                  hidden
                  onChange={(event) => void onImport(event.target.files?.[0])}
                />
              </label>
              <button type="button" className="btn btn-ghost" disabled={busy === 'instruction'} onClick={() => void onSaveInstruction()}>
                Save instruction
              </button>
            </div>
            <label className="ask-field">
              Question
              <textarea aria-label="Question" rows={3} value={question} onChange={(event) => setQuestion(event.target.value)} />
            </label>
            <div className="ask-actions">
              <button type="button" className="btn" disabled={!programmeId || !question.trim() || busy === 'ask'} onClick={() => void onAsk()}>
                {busy === 'ask' ? 'Asking…' : 'Ask'}
              </button>
              <button type="button" className="btn btn-ghost" disabled={!programmeId || mode === 'OFF' || busy === 'draft'} onClick={() => void onPrepare()}>
                {busy === 'draft' ? 'Preparing…' : 'Prepare draft'}
              </button>
            </div>
            {mode === 'OFF' ? <p className="ask-muted">Drafts are off for this section. Ask still answers.</p> : null}
            {generating ? (
              <p className="ask-notice" role="status" data-testid="ask-generating">
                Generating this section. Accept is available once the text is ready.
              </p>
            ) : null}
            {generations
              .filter((row) => row.state === 'RUNNING' && row.section !== section)
              .map((row) => (
                <p key={row.generationId} className="ask-muted">
                  {SECTION_BY_KEY[row.section].label} is generating.
                </p>
              ))}
            {SECTIONS.filter((item) => item.key !== section && bySection[item.key]).map((item) => (
              <button key={item.key} type="button" className="ask-source" onClick={() => setSection(item.key)}>
                Review {item.label}
              </button>
            ))}
            {generation?.state === 'RUNNING' && displayed ? (
              <p className="ask-muted">A renewal generation is still running. The text below is unchanged.</p>
            ) : null}
            {pollExhausted ? (
              <button type="button" className="btn btn-ghost" onClick={() => setPollToken((value) => value + 1)}>
                Check again
              </button>
            ) : null}
            {notice ? (
              <p className="ask-notice" role="status" data-testid="ask-superseded">
                {notice}
              </p>
            ) : null}
            {askResult ? (
              <div>
                <h3>{askResult.headline}</h3>
                <FallbackLabel sourced={askResult.sourcedFallback} />
                {!askResult.sourcedFallback ? (
                  <p className="ask-muted">
                    {PROVIDER_LABEL[askResult.providerUsed] ?? askResult.providerUsed} {askResult.modelUsed}
                  </p>
                ) : null}
                <p className="ask-review" data-testid="ask-answer">
                  {askResult.answer}
                </p>
                <SourceList sources={askResult.sources} onOpenSource={openSource} />
                <AskComparison comparison={askResult.comparison} onOpenSource={openSource} />
              </div>
            ) : null}
            {displayed ? (
              <div>
                <h3>{displayed.headline}</h3>
                <FallbackLabel sourced={displayed.sourcedFallback} />
                {displayed.instruction ? <p>Instruction applied: {displayed.instruction}</p> : null}
                <p className="ask-muted">This is the note text. Accept saves it exactly.</p>
                <p className="ask-review" data-testid="ask-review-body">
                  {displayed.body}
                </p>
                <SourceList sources={displayed.sources} onOpenSource={openSource} />
                <AskComparison comparison={displayed.comparison} onOpenSource={openSource} />
                <label className="ask-field">
                  Author
                  <input aria-label="Author" value={author} onChange={(event) => setAuthor(event.target.value)} />
                </label>
                <div className="ask-actions">
                  <button type="button" className="btn" data-testid="ask-accept" disabled={Boolean(generating) || busy === 'accept'} onClick={() => void onAccept()}>
                    Accept note
                  </button>
                  <button type="button" className="btn btn-ghost" disabled={busy === 'dismiss'} onClick={() => void onDismiss()}>
                    Dismiss
                  </button>
                </div>
              </div>
            ) : null}
            {savedNoteId ? (
              <button type="button" className="ask-source" onClick={() => onOpenSource({ tab: 'cms', subView: 'notes', noteId: savedNoteId })}>
                Open the new note
              </button>
            ) : null}
        </>
      </div>
    </aside>
  );
}
