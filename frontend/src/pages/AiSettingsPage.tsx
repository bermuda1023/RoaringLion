import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { getAiSettings, saveProviderSettings, saveSectionInstructions, saveSectionModes } from '../ai/deskApi';
import { SECTIONS, instructionsAfterEdit, type SectionKey, type SectionMode } from '../ai/sections';
import type { AiSettings } from '../ai/types';
import '../styles/ask-kraken.css';

const OTHER_DEFAULT_MODELS = new Set(['gpt-4o', 'claude-sonnet-4-20250514', 'gemini-2.5-flash', 'llama3.1:70b']);
const MODAL_DEFAULT_MODEL = 'deepseek-ai/DeepSeek-V4.1-Flash-1017';

// Model IDs from Modal's Model Library and supported-models docs.
// The platform extracts PDF, Excel, Word, email, and image text before the call.
// Vision models also receive page images. Modal does not accept raw PDF bytes.
const MODAL_MODELS: { id: string; label: string }[] = [
  { id: MODAL_DEFAULT_MODEL, label: 'DeepSeek V4.1 Flash 1017 (recommended)' },
  { id: 'deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast', label: 'DeepSeek V4.1 Flash 1017 Fast' },
  { id: 'deepseek-ai/DeepSeek-V4.1-Flash', label: 'DeepSeek V4.1 Flash' },
  { id: 'deepseek-ai/DeepSeek-V4.1-Flash-1017-EU', label: 'DeepSeek V4.1 Flash 1017 EU' },
  { id: 'zai-org/GLM-5.3-Flash', label: 'GLM 5.3 Flash' },
  { id: 'zai-org/GLM-5.4', label: 'GLM 5.4' },
  { id: 'moonshotai/Kimi-K3', label: 'Kimi K3' },
  { id: 'Qwen/Qwen3.8-Max-VL-Thinking', label: 'Qwen3.8-Max VL' },
  { id: 'Qwen/Qwen3.8-Flash-Next', label: 'Qwen3.8 Flash Next' },
  { id: 'Qwen/Qwen3.8-2.4T-A95B', label: 'Qwen3.8-Max (text only)' },
];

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

  const destinationChanged =
    Boolean(settings) &&
    (provider !== settings?.provider || baseUrl.trim() !== (settings?.baseUrl ?? '').trim());

  const onSaveProvider = async () => {
    if (!settings) return;
    if (settings.hasApiKey && destinationChanged && apiKey.trim() === '') {
      setError('Enter the API key again when the provider or endpoint changes.');
      return;
    }
    setBusy('provider');
    setError(null);
    try {
      const saved = await saveProviderSettings(settings, {
        provider,
        model,
        baseUrl,
        automationMode: settings.automationMode,
        apiKey,
      });
      setApiKey('');
      // Show the reply now, so a refused endpoint is visible the moment the save returns.
      qc.setQueryData(['ai-settings'], saved);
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
      <p className="ask-muted">Provider choices stay separate from section modes. A blank API key keeps the saved key. Changing the provider or endpoint requires the key again.</p>
      {settingsQ.isError ? <div className="error-banner">{String((settingsQ.error as Error).message)}</div> : null}
      {error ? <div className="error-banner">{error}</div> : null}
      {settings?.unavailableReason ? (
        <div className="error-banner" role="alert" data-testid="ai-unavailable-reason">
          {settings.aiDisabled
            ? settings.unavailableReason
            : `No AI calls are being made with these settings. ${settings.unavailableReason} Answers use stored data only until this is fixed.`}
        </div>
      ) : null}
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
                  const current = model.trim();
                  const foreign =
                    current === '' ||
                    OTHER_DEFAULT_MODELS.has(current) ||
                    (next === 'GROK' && current === MODAL_DEFAULT_MODEL) ||
                    (next === 'MODAL' && current === 'grok-4');
                  if (next === 'GROK' && foreign) setModel('grok-4');
                  if (next === 'MODAL' && foreign) setModel(MODAL_DEFAULT_MODEL);
                }}
              >
                <option value="AUTO">Auto-detect</option>
                <option value="GEMINI">Google Gemini</option>
                <option value="ANTHROPIC">Anthropic Claude</option>
                <option value="OPENAI">OpenAI</option>
                <option value="GROK">xAI Grok</option>
                <option value="MODAL">Modal</option>
                <option value="OPENAI_COMPATIBLE">OpenAI-compatible (company gateway or self-hosted)</option>
              </select>
            </label>
            {provider === 'GROK' ? (
              <p className="ask-muted">xAI Grok uses chat completions at https://api.x.ai/v1. The default model is grok-4. Paste your own API key.</p>
            ) : null}
            {provider === 'MODAL' ? (
              <p className="ask-muted">
                Modal Model APIs use OpenAI-compatible chat completions. Paste the Model API URL from the Modal dashboard. It looks like https://your-name.us-west.modal.direct/v1. A self-hosted vLLM or SGLang URL on Modal goes in the same field. The API key is the proxy token id and secret joined with a period. The platform still reads PDFs, spreadsheets, Word files, images, and email, then sends the extracted text. Vision models also receive page images. Modal does not accept a raw PDF.
              </p>
            ) : null}
            {provider === 'MODAL' ? (
              <label className="ask-field">
                Suggested model
                <select
                  aria-label="Suggested model"
                  value={MODAL_MODELS.some((item) => item.id === model) ? model : ''}
                  onChange={(event) => {
                    if (event.target.value) setModel(event.target.value);
                  }}
                >
                  <option value="">Custom model ID</option>
                  {MODAL_MODELS.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.label}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
            <label className="ask-field">
              Model
              <input
                aria-label="Model"
                value={model}
                placeholder={provider === 'GROK' ? 'grok-4' : provider === 'MODAL' ? MODAL_DEFAULT_MODEL : ''}
                onChange={(event) => setModel(event.target.value)}
              />
            </label>
            {provider === 'MODAL' ? (
              <label className="ask-field">
                Model API URL
                <input
                  aria-label="Model API URL"
                  value={baseUrl}
                  placeholder="https://<name>.<region>.modal.direct/v1"
                  onChange={(event) => setBaseUrl(event.target.value)}
                />
              </label>
            ) : null}
            {provider === 'OPENAI_COMPATIBLE' ? (
              <label className="ask-field">
                Endpoint base URL
                <input
                  aria-label="Endpoint base URL"
                  value={baseUrl}
                  placeholder="https://llm-gateway.company.example/v1"
                  onChange={(event) => setBaseUrl(event.target.value)}
                />
              </label>
            ) : null}
            {provider === 'OPENAI_COMPATIBLE' ? (
              <p className="ask-muted">
                The address must start with https:// and its host must be approved by an administrator for this deployment (KRAKEN_AI_ALLOWED_HOSTS). Until it is approved, no AI calls are made.
              </p>
            ) : null}
            <label className="ask-field">
              API key {settings.maskedApiKey ? `(${settings.maskedApiKey})` : ''}
              <input
                aria-label="API key"
                type="password"
                value={apiKey}
                placeholder={
                  settings.hasApiKey && destinationChanged
                    ? 'Enter the key again for the new destination'
                    : settings.hasApiKey
                      ? 'Leave blank to keep the saved key'
                      : provider === 'MODAL'
                        ? 'wk-id.ws-secret'
                        : 'Paste provider API key'
                }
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
