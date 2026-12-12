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
      <div className="rl-breadcrumb-track">
        {STEPS.map((step) => (
          <button
            key={step.key}
            type="button"
            className={`rl-breadcrumb-step ${current === step.key ? 'active' : ''}`}
            aria-current={current === step.key ? 'step' : undefined}
            onClick={() => onNavigate(step.key)}
          >
            {step.label}
          </button>
        ))}
      </div>

      {cedentName && !isEe && (
        <div className="rl-breadcrumb-meta">
          <strong>{cedentName}</strong>
          {programmeName && <span>· {programmeName}</span>}
          {status && <span className="rl-breadcrumb-status">{status}</span>}
          {programmeId && <code>{programmeId}</code>}
        </div>
      )}
    </nav>
  );
}
