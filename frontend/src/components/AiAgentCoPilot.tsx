import { useEffect, useState } from 'react';
import { fetchJson, postJson, putJson } from '../api/client';

export type AgentRole =
  | 'SUBMISSIONS_INTAKE'
  | 'CAT_MODEL_QC'
  | 'BURN_CURVE_ADVISOR'
  | 'STRUCTURING_COPILOT'
  | 'DEAL_DOSSIER_ANALYST'
  | 'PORTFOLIO_PLAN_ANALYST';

type AiProviderType = 'AUTO' | 'OPENAI' | 'ANTHROPIC' | 'GEMINI' | 'OPENAI_COMPATIBLE';
type AutomationMode = 'COPILOT' | 'AUTO_PIPELINE';

interface AiSettingsOut {
  provider: AiProviderType;
  model: string;
  baseUrl: string;
  hasApiKey: boolean;
  maskedApiKey: string;
  automationMode: AutomationMode;
  activeResolvedProvider: string;
}

interface AgentActionItem {
  title: string;
  detail: string;
  priority: 'HIGH' | 'MEDIUM' | 'INFO';
}

interface AiAgentRunResponse {
  agentRole: AgentRole;
  programmeId?: string | null;
  headline: string;
  summary: string;
  riskFlags: string[];
  recommendations: AgentActionItem[];
  providerUsed: string;
  modelUsed: string;
  manifestId?: string | null;
  generatedAt: string;
}

const ROLE_LABELS: Record<AgentRole, string> = {
  SUBMISSIONS_INTAKE: 'Intake & Slip Triage Agent',
  CAT_MODEL_QC: 'EDM / CEDE & Cat Modeling QC Agent',
  BURN_CURVE_ADVISOR: 'Experience, Trending & Tail-Fit Agent',
  STRUCTURING_COPILOT: 'Structuring & Curve-Shaper Co-Pilot',
  DEAL_DOSSIER_ANALYST: 'Deal Sign-Off & Underwriting Analyst',
  PORTFOLIO_PLAN_ANALYST: 'Portfolio & Business Plan Drift Analyst',
};

const PROVIDER_DISPLAY: Record<string, string> = {
  GEMINI: 'Google Gemini',
  ANTHROPIC: 'Anthropic Claude',
  OPENAI: 'OpenAI',
  OPENAI_COMPATIBLE: 'Custom / Local LLM',
  DATA_SYNTHESIS: 'Actuarial Synthesis',
};

export function AiAgentBar({
  agentRole,
  programmeId,
  planId,
}: {
  agentRole: AgentRole;
  programmeId?: string | null;
  planId?: string | null;
}) {
  const [userPrompt, setUserPrompt] = useState('');
  const [result, setResult] = useState<AiAgentRunResponse | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settings, setSettings] = useState<AiSettingsOut | null>(null);
  const [runBusy, setRunBusy] = useState(false);
  const [saveBusy, setSaveBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [draftProv, setDraftProv] = useState<AiProviderType>('AUTO');
  const [draftModel, setDraftModel] = useState('');
  const [draftBaseUrl, setDraftBaseUrl] = useState('');
  const [draftKey, setDraftKey] = useState('');
  const [draftAutoMode, setDraftAutoMode] = useState<AutomationMode>('COPILOT');

  useEffect(() => {
    setResult(null);
    setErrorMsg(null);
  }, [agentRole, programmeId]);

  useEffect(() => {
    if (!settingsOpen) return;
    let active = true;
    void fetchJson<AiSettingsOut>('/api/ai/settings')
      .then((s) => {
        if (!active) return;
        setSettings(s);
        setDraftProv(s.provider);
        setDraftModel(s.model);
        setDraftBaseUrl(s.baseUrl);
        setDraftAutoMode(s.automationMode);
        setDraftKey('');
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [settingsOpen]);

  const handleRunAgent = async () => {
    setRunBusy(true);
    setErrorMsg(null);
    try {
      const res = await postJson<AiAgentRunResponse>('/api/ai/agent-run', {
        agentRole,
        programmeId: programmeId || null,
        planId: planId || null,
        userPrompt: userPrompt.trim(),
      });
      setResult(res);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setRunBusy(false);
    }
  };

  const handleSaveSettings = async () => {
    setSaveBusy(true);
    setErrorMsg(null);
    try {
      const res = await putJson<AiSettingsOut>('/api/ai/settings', {
        provider: draftProv,
        model: draftModel,
        baseUrl: draftBaseUrl,
        apiKey: draftKey.trim() === '' ? null : draftKey.trim(),
        automationMode: draftAutoMode,
      });
      setSettings(res);
      setSettingsOpen(false);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSaveBusy(false);
    }
  };

  const resolvedCode = result?.providerUsed ?? settings?.activeResolvedProvider ?? '';
  const resolvedLabel = resolvedCode ? (PROVIDER_DISPLAY[resolvedCode] ?? resolvedCode) : 'LLM-Agnostic';

  return (
    <div
      className="card"
      data-testid={`ai-agent-bar-${agentRole.toLowerCase()}`}
      style={{
        marginBottom: 12,
        padding: '10px 12px',
        borderLeft: '3px solid var(--accent)',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <strong style={{ fontSize: 12 }}>{ROLE_LABELS[agentRole]}</strong>
          <span
            className="badge"
            title="LLM-agnostic provider currently active for embedded agents (configure any OpenAI, Claude, Gemini, or local Ollama/vLLM model in AI Settings)."
          >
            {resolvedLabel}
          </span>
          {settings?.automationMode === 'AUTO_PIPELINE' && (
            <span className="badge" style={{ background: 'var(--positive-bg)', color: 'var(--positive)' }}>
              Auto-Pipeline ON
            </span>
          )}
        </div>

        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
          <input
            aria-label={`Ask ${ROLE_LABELS[agentRole]}`}
            value={userPrompt}
            onChange={(e) => setUserPrompt(e.target.value)}
            placeholder="Optional question for agent…"
            style={{ width: 210, fontSize: 11, height: 27 }}
          />
          <button
            type="button"
            className="btn"
            style={{ fontSize: 11, padding: '4px 10px' }}
            disabled={runBusy}
            onClick={() => void handleRunAgent()}
          >
            {runBusy ? 'Analyzing…' : result ? 'Refresh AI Agent' : 'Run AI Agent'}
          </button>
          {result && (
            <button
              type="button"
              className="btn btn-ghost"
              style={{ fontSize: 11, padding: '3px 8px' }}
              onClick={() => setResult(null)}
            >
              Hide
            </button>
          )}
          <button
            type="button"
            className="btn btn-ghost"
            style={{ fontSize: 11, padding: '3px 8px', color: 'var(--text-muted)' }}
            onClick={() => setSettingsOpen((v) => !v)}
            title="Configure LLM provider (OpenAI, Claude, Gemini, Local Ollama/vLLM) and Co-Pilot vs Auto-Pipeline mode"
          >
            AI Settings
          </button>
        </div>
      </div>

      {settingsOpen && (
        <div
          data-testid="ai-settings-drawer"
          style={{
            marginTop: 10,
            padding: 10,
            borderRadius: 6,
            background: 'var(--surface-2)',
            border: '1px solid var(--border-strong)',
          }}
        >
          <div style={{ fontWeight: 600, fontSize: 11.5, marginBottom: 8 }}>
            LLM-Agnostic Provider &amp; Automation Settings (Saved to Database)
          </div>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 8 }}>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
              LLM Provider
              <select value={draftProv} onChange={(e) => setDraftProv(e.target.value as AiProviderType)} style={{ width: 175 }}>
                <option value="AUTO">Auto-Detect (Env / Fallback)</option>
                <option value="GEMINI">Google Gemini</option>
                <option value="ANTHROPIC">Anthropic Claude</option>
                <option value="OPENAI">OpenAI</option>
                <option value="OPENAI_COMPATIBLE">OpenAI-Compatible (Ollama / vLLM)</option>
              </select>
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
              Model Name (optional)
              <input
                value={draftModel}
                onChange={(e) => setDraftModel(e.target.value)}
                placeholder="e.g. gemini-2.5-pro / claude-sonnet-4-20250514 / gpt-4o"
                style={{ width: 220 }}
              />
            </label>
            {draftProv === 'OPENAI_COMPATIBLE' && (
              <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
                Endpoint Base URL
                <input
                  value={draftBaseUrl}
                  onChange={(e) => setDraftBaseUrl(e.target.value)}
                  placeholder="http://localhost:11434/v1"
                  style={{ width: 195 }}
                />
              </label>
            )}
            <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
              API Key {settings?.maskedApiKey ? `(${settings.maskedApiKey})` : ''}
              <input
                type="password"
                value={draftKey}
                onChange={(e) => setDraftKey(e.target.value)}
                placeholder={settings?.hasApiKey ? 'Leave blank to keep saved key' : 'Paste provider API key'}
                style={{ width: 190 }}
              />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 3, fontSize: 11, color: 'var(--text-muted)' }}>
              Automation Mode
              <select value={draftAutoMode} onChange={(e) => setDraftAutoMode(e.target.value as AutomationMode)} style={{ width: 165 }}>
                <option value="COPILOT">Co-Pilot (On-Demand)</option>
                <option value="AUTO_PIPELINE">Auto-Pipeline (Auto-Run)</option>
              </select>
            </label>
            <button
              type="button"
              className="btn"
              disabled={saveBusy}
              onClick={() => void handleSaveSettings()}
            >
              {saveBusy ? 'Saving…' : 'Save AI Settings'}
            </button>
          </div>
        </div>
      )}

      {errorMsg && (
        <div className="error-banner" style={{ marginTop: 8 }}>
          {errorMsg}
        </div>
      )}

      {result && (
        <div
          style={{
            marginTop: 10,
            paddingTop: 8,
            borderTop: '1px solid var(--border)',
            fontSize: 12,
          }}
        >
          <div style={{ fontWeight: 650, marginBottom: 4, color: 'var(--text-strong)' }}>{result.headline}</div>
          <div style={{ color: 'var(--text)', lineHeight: 1.5, marginBottom: 8 }}>{result.summary}</div>

          {result.riskFlags.length > 0 && (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
              {result.riskFlags.map((fl, i) => (
                <span
                  key={i}
                  className="badge"
                  style={{ background: 'var(--warning-bg)', color: 'var(--warning)', fontSize: 11 }}
                >
                  ⚠ {fl}
                </span>
              ))}
            </div>
          )}

          {result.recommendations.length > 0 && (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(230px, 1fr))', gap: 8 }}>
              {result.recommendations.map((rec, i) => (
                <div
                  key={i}
                  style={{
                    padding: '6px 9px',
                    borderRadius: 6,
                    background: 'var(--surface-2)',
                    border: '1px solid var(--border)',
                    fontSize: 11.5,
                  }}
                >
                  <div style={{ fontWeight: 600, marginBottom: 2 }}>
                    <span
                      style={{
                        color: rec.priority === 'HIGH' ? 'var(--accent)' : 'var(--text-muted)',
                        marginRight: 5,
                      }}
                    >
                      [{rec.priority}]
                    </span>
                    {rec.title}
                  </div>
                  <div style={{ color: 'var(--text-muted)', fontSize: 11 }}>{rec.detail}</div>
                </div>
              ))}
            </div>
          )}

          <div style={{ fontSize: 10.5, color: 'var(--text-muted)', marginTop: 6 }}>
            Provider: <code>{result.providerUsed}</code> ({result.modelUsed})
            {result.manifestId ? <> · Audit Breadcrumb: <code>{result.manifestId}</code></> : null}
          </div>
        </div>
      )}
    </div>
  );
}
