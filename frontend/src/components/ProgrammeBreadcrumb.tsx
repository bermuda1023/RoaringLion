export type WorkflowTab = 'submissions' | 'cms' | 'modelsops' | 'burn' | 'dag' | 'exposure';

interface ProgrammeBreadcrumbProps {
  current: WorkflowTab;
  programmeId?: string;
  cedentName?: string;
  programmeName?: string;
  status?: string;
  variant?: 'dark' | 'ee';
  onNavigate: (tab: WorkflowTab) => void;
}

const STEPS: { key: WorkflowTab; label: string }[] = [
  { key: 'submissions', label: 'Submissions' },
  { key: 'cms', label: 'Deal Dossier' },
  { key: 'modelsops', label: 'Cat Modeling' },
  { key: 'burn', label: 'Burn & Claims' },
  { key: 'dag', label: 'Structuring Studio' },
  { key: 'exposure', label: 'Exposure & Map' },
];

export function ProgrammeBreadcrumb({
  current,
  programmeId,
  cedentName,
  programmeName,
  status,
  variant = 'dark',
  onNavigate,
}: ProgrammeBreadcrumbProps) {
  const isEe = variant === 'ee';
  return (
    <nav
      aria-label="Programme workflow breadcrumb"
      className={`rl-breadcrumb ${isEe ? 'rl-breadcrumb-ee' : 'rl-breadcrumb-dark'}`}
      data-testid="programme-breadcrumb"
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 4, flexWrap: 'wrap' }}>
        {STEPS.map((step, idx) => (
          <span key={step.key} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <button
              type="button"
              className={`rl-breadcrumb-step ${current === step.key ? 'active' : ''}`}
              aria-current={current === step.key ? 'step' : undefined}
              onClick={() => onNavigate(step.key)}
            >
              {step.label}
            </button>
            {idx < STEPS.length - 1 && (
              <span
                aria-hidden
                style={{
                  color: isEe ? 'rgba(255,255,255,0.45)' : 'var(--text-faint)',
                  fontSize: 11,
                }}
              >
                ›
              </span>
            )}
          </span>
        ))}
      </div>

      {cedentName && !isEe && (
        <div
          style={{
            display: 'inline-flex',
            alignItems: 'center',
            gap: 6,
            fontSize: 11.5,
            color: 'var(--text-muted)',
          }}
        >
          <strong style={{ color: 'var(--text-strong)' }}>{cedentName}</strong>
          {programmeName && <span>· {programmeName}</span>}
          {status && (
            <span
              style={{
                padding: '1px 7px',
                borderRadius: 999,
                fontSize: 10,
                fontWeight: 700,
                background: 'var(--surface-2)',
                border: '1px solid var(--border)',
                color: 'var(--accent-soft)',
              }}
            >
              {status}
            </span>
          )}
          {programmeId && (
            <code style={{ fontSize: 10.5, color: 'var(--text-faint)' }}>{programmeId}</code>
          )}
        </div>
      )}
    </nav>
  );
}
