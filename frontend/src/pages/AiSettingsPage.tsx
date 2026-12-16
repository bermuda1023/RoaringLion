import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { getAiSettings, saveProviderSettings, saveSectionInstructions, saveSectionModes } from '../ai/deskApi';
import { SECTIONS, instructionsAfterEdit, type SectionKey, type SectionMode } from '../ai/sections';
import type { AiSettings } from '../ai/types';
import '../styles/ask-kraken.css';

const OTHER_DEFAULT_MODELS = new Set(['gpt-4o', 'claude-sonnet-4-20250514', 'gemini-2.5-flash', 'llama3.1:70b']);

const MODE_OPTIONS: { value: SectionMode; label: string }[] = [
  { value: 'OFF', label: 'Off' },
  { value: 'ON_NEW_FILES', label: 'When new files arrive' },
];

export function AiSettingsPage({ onBack, embedded = false }: { onBack: () => void; embedded?: boolean }) {
  const qc = useQueryClient();
  const settingsQ = useQuery({ queryKey: ['ai-settings'], queryFn: getAiSettings });
  const settings = settingsQ.data ?? null;
  const [provider, setProvider] = useState<AiSettings['provider']>('AUTO');
  const [model, setModel] = useState('');
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [instructions, setInstructions] = useState<Partial<Record<SectionKey, string>>>({});
  const [dirty, setDirty] = useState<Partial<Record<SectionKey, boolean>>>({});
  const dirtyRef = useRef(dirty);
  dirtyRef.current = dirty;
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    if (!settings) return;
    setProvider(settings.provider);
    setModel(settings.model);
    setBaseUrl(settings.baseUrl);
    setInstructions((current) => {
      const next = { ...settings.sectionInstructions };
      for (const section of SECTIONS) {
        if (dirtyRef.current[section.key]) next[section.key] = current[section.key] ?? '';
      }
      return next;
    });
  }, [settings]);

  const onSaveProvider = async () => {
    if (!settings) return;
    setBusy('provider');
    setError(null);
    try {
      await saveProviderSettings(settings, {
        provider,
        model,
        baseUrl,
        automationMode: settings.automationMode,
        apiKey,
      });
      setApiKey('');
      void qc.invalidateQueries({ queryKey: ['ai-settings'] });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const onClearKey = async () => {
    if (!settings) return;
    setBusy('provider');
    setError(null);
    try {
      await saveProviderSettings(settings, {
        provider,
        model,
        baseUrl,
        automationMode: settings.automationMode,
        apiKey: '',
        clearApiKey: true,
      });
      setApiKey('');
      void qc.invalidateQueries({ queryKey: ['ai-settings'] });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const onMode = async (section: SectionKey, nextMode: SectionMode) => {
    if (!settings) return;
    setError(null);
    try {
      await saveSectionModes(settings, { ...settings.sectionModes, [section]: nextMode });
      void qc.invalidateQueries({ queryKey: ['ai-settings'] });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const onSaveInstruction = async (section: SectionKey) => {
    if (!settings) return;
    const text = instructions[section] ?? '';
    if (text.trim().length > 2000) {
      setError('An instruction can be at most 2000 characters.');
      return;
    }
    setBusy(section);
    setError(null);
    try {
      await saveSectionInstructions(settings, instructionsAfterEdit(settings.sectionInstructions, section, text));
      setDirty((current) => ({ ...current, [section]: false }));
      void qc.invalidateQueries({ queryKey: ['ai-settings'] });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const onImport = async (section: SectionKey, file: File | undefined) => {
    if (!file) return;
    const text = typeof file.text === 'function' ? await file.text() : await new Response(file).text();
    setDirty((current) => ({ ...current, [section]: true }));
    setInstructions((current) => ({ ...current, [section]: text }));
    if (text.trim().length > 2000) setError('That Markdown file is longer than 2000 characters. Shorten it before saving.');
    else setError(null);
  };

  return (
    <div className="ai-settings" data-testid="ai-settings-page">
      {embedded ? null : (
        <div className="ask-actions">
          <button type="button" className="btn btn-ghost" onClick={onBack}>
            Back
          </button>
        </div>
      )}
      {embedded ? null : <h2>AI settings</h2>}
      <p className="ask-muted">
        Each section is Off, or it refreshes when a new submission file arrives for that programme. The draft stays as it is until then, including across page loads. The instruction is the skill-style text for that section. The executive summary may use the submission and the public web. Another section uses the web only when its instruction says so.
      </p>
      <p className="ask-muted">Provider choices stay separate from section modes. A blank API key keeps the saved key.</p>
      {settingsQ.isError ? <div className="error-banner">{String((settingsQ.error as Error).message)}</div> : null}
      {error ? <div className="error-banner">{error}</div> : null}
      {settings ? (
        <>
          <section className="ai-section" aria-label="Provider">
            <h3>Provider</h3>
            <label className="ask-field">
              Provider
              <select
                aria-label="Provider"
                value={provider}
                onChange={(event) => {
                  const next = event.target.value as AiSettings['provider'];
                  setProvider(next);
                  if (next === 'GROK' && (model.trim() === '' || OTHER_DEFAULT_MODELS.has(model.trim()))) setModel('grok-4');
                }}
              >
                <option value="AUTO">Auto-detect</option>
                <option value="GEMINI">Google Gemini</option>
                <option value="ANTHROPIC">Anthropic Claude</option>
                <option value="OPENAI">OpenAI</option>
                <option value="GROK">xAI Grok</option>
                <option value="OPENAI_COMPATIBLE">OpenAI-compatible (Ollama or vLLM)</option>
              </select>
            </label>
            {provider === 'GROK' ? (
              <p className="ask-muted">xAI Grok uses chat completions at https://api.x.ai/v1. The default model is grok-4. Paste your own API key.</p>
            ) : null}
            <label className="ask-field">
              Model
              <input
                aria-label="Model"
                value={model}
                placeholder={provider === 'GROK' ? 'grok-4' : ''}
                onChange={(event) => setModel(event.target.value)}
              />
            </label>
            {provider === 'OPENAI_COMPATIBLE' ? (
              <label className="ask-field">
                Endpoint base URL
                <input aria-label="Endpoint base URL" value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} />
              </label>
            ) : null}
            <label className="ask-field">
              API key {settings.maskedApiKey ? `(${settings.maskedApiKey})` : ''}
              <input
                aria-label="API key"
                type="password"
                value={apiKey}
                placeholder={settings.hasApiKey ? 'Leave blank to keep the saved key' : 'Paste provider API key'}
                onChange={(event) => setApiKey(event.target.value)}
              />
            </label>
            <div className="ask-actions">
              <button type="button" className="btn" disabled={busy === 'provider'} onClick={() => void onSaveProvider()}>
                Save AI settings
              </button>
              <button
                type="button"
                className="btn btn-ghost"
                disabled={busy === 'provider' || !settings.hasApiKey}
                onClick={() => void onClearKey()}
              >
                Clear key
              </button>
            </div>
            <p className="ask-muted">Saving the provider does not change section modes or instructions.</p>
          </section>
          <div className="ai-settings-grid">
            {SECTIONS.map((section) => {
              const mode = settings.sectionModes[section.key] ?? 'OFF';
              return (
                <section key={section.key} className="ai-section" aria-label={section.label} data-testid={`ai-section-${section.key}`}>
                  <h3>{section.label}</h3>
                  <p className="ask-muted">{section.savesAs}</p>
                  <div className="ask-seg" role="radiogroup" aria-label={`${section.label} mode`}>
                    {MODE_OPTIONS.map((item) => (
                      <button
                        key={item.value}
                        type="button"
                        role="radio"
                        aria-checked={mode === item.value}
                        onClick={() => void onMode(section.key, item.value)}
                      >
                        {item.label}
                      </button>
                    ))}
                  </div>
                  <label className="ask-field">
                    Instruction
                    <textarea
                      aria-label={`${section.label} instruction`}
                      rows={2}
                      value={instructions[section.key] ?? ''}
                      onChange={(event) => {
                        const value = event.target.value;
                        setDirty((current) => ({ ...current, [section.key]: true }));
                        setInstructions((current) => ({ ...current, [section.key]: value }));
                      }}
                    />
                  </label>
                  <div className="ask-actions">
                    <label className="btn btn-ghost">
                      Import Markdown
                      <input
                        aria-label={`Import Markdown for ${section.label}`}
                        type="file"
                        accept=".md,.markdown,.txt,text/markdown"
                        hidden
                        onChange={(event) => void onImport(section.key, event.target.files?.[0])}
                      />
                    </label>
                    <button
                      type="button"
                      className="btn btn-ghost"
                      disabled={busy === section.key}
                      onClick={() => void onSaveInstruction(section.key)}
                    >
                      Save instruction
                    </button>
                  </div>
                </section>
              );
            })}
          </div>
        </>
      ) : (
        <p>Loading AI settings.</p>
      )}
    </div>
  );
}
