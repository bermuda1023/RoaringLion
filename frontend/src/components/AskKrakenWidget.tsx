import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { askKraken } from '../ai/deskApi';
import { destinationForSource, type SourceDestination } from '../ai/sourceLinks';
import type { AskResponse } from '../ai/types';
import { SourceList } from './AskComparison';
import '../styles/ask-kraken.css';

const PROVIDER_LABEL: Record<string, string> = {
  GEMINI: 'Google Gemini',
  ANTHROPIC: 'Anthropic Claude',
  OPENAI: 'OpenAI',
  GROK: 'xAI Grok',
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

export function AskKrakenWidget({
  programme,
  pageKey,
  onOpenSource,
}: {
  programme: AskProgrammeContext | null;
  pageKey: string;
  onOpenSource: (destination: SourceDestination, programmeId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const cardRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    setOpen(false);
  }, [pageKey]);
  const [question, setQuestion] = useState('');
  const [askResult, setAskResult] = useState<AskResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const openSource = (sourceId: string) => {
    const destination = destinationForSource(sourceId);
    const programmeId = askResult?.programmeId || programme?.programmeId;
    if (destination && programmeId && programmeId !== 'unresolved') onOpenSource(destination, programmeId);
  };

  const onAsk = async () => {
    if (!question.trim() || busy) return;
    setBusy(true);
    setError(null);
    try {
      const result = await askKraken({
        question: question.trim(),
        contextProgrammeId: programme?.programmeId ?? null,
      });
      setAskResult(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  useLayoutEffect(() => {
    if (!open) {
      delete document.body.dataset.askOpen;
      document.documentElement.style.removeProperty('--ask-card-h');
      return;
    }
    document.body.dataset.askOpen = 'true';
    const node = cardRef.current;
    const write = () => {
      if (!node) return;
      document.documentElement.style.setProperty('--ask-card-h', `${node.offsetHeight}px`);
    };
    write();
    if (!node || typeof ResizeObserver === 'undefined') {
      return () => {
        delete document.body.dataset.askOpen;
        document.documentElement.style.removeProperty('--ask-card-h');
      };
    }
    const observer = new ResizeObserver(write);
    observer.observe(node);
    return () => {
      observer.disconnect();
      delete document.body.dataset.askOpen;
      document.documentElement.style.removeProperty('--ask-card-h');
    };
  }, [open, askResult, busy, error, question]);

  const dealLabel = programme
    ? [programme.cedentName, programme.programmeName].filter(Boolean).join(' — ')
    : '';

  return (
    <div className="ask-widget" data-testid="ask-kraken">
      {open ? (
        <div className="ask-popover" role="dialog" aria-label="Ask Kraken" data-testid="ask-popover" ref={cardRef}>
          <div className="ask-head">
            <h2>Ask Kraken</h2>
            <button type="button" className="btn btn-ghost" onClick={() => setOpen(false)} aria-label="Close Ask Kraken">
              Close
            </button>
          </div>
          <div className="ask-card-scroll" data-testid="ask-card-scroll">
            {dealLabel ? (
              <p className="ask-muted">This deal is {dealLabel}. You can also name any other programme.</p>
            ) : (
              <p className="ask-muted">Name a programme in the question, or open one and ask about this deal.</p>
            )}
            {error ? <div className="error-banner">{error}</div> : null}
            <label className="ask-field">
              Question
              <textarea
                aria-label="Question"
                rows={2}
                value={question}
                placeholder="What is our line size for Farmers last year?"
                onChange={(event) => setQuestion(event.target.value)}
              />
            </label>
            <div className="ask-actions">
              <button type="button" className="btn" disabled={!question.trim() || busy} onClick={() => void onAsk()}>
                {busy ? 'Asking…' : 'Ask'}
              </button>
            </div>
            {askResult ? (
              <div className="ask-card-answer">
                <h3>{askResult.headline}</h3>
                {askResult.sourcedFallback ? (
                  <p className="ask-fallback" data-testid="ask-fallback" role="status">
                    Data-only result. Figures are stored platform records.
                  </p>
                ) : (
                  <p className="ask-muted">
                    {PROVIDER_LABEL[askResult.providerUsed] ?? askResult.providerUsed} {askResult.modelUsed}
                  </p>
                )}
                <p className="ask-review" data-testid="ask-answer">
                  {askResult.answer}
                </p>
                <SourceList sources={askResult.sources} onOpenSource={openSource} />
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
      <button
        type="button"
        className="ask-launcher"
        aria-label="Ask Kraken"
        aria-expanded={open}
        title="Ask Kraken"
        onClick={() => setOpen((value) => !value)}
      >
        K
      </button>
    </div>
  );
}
