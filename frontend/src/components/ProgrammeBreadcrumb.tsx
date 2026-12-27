export type WorkflowTab = 'cms' | 'modelsops' | 'notes' | 'burn' | 'dag' | 'exposure' | 'files';

interface ProgrammeBreadcrumbProps {
  current: WorkflowTab;
  programmeId?: string;
  cedentName?: string;
  programmeName?: string;
  status?: string;
  variant?: 'dark' | 'ee';
  onNavigate: (tab: WorkflowTab) => void;
}

const LEFT_STEPS: { key: WorkflowTab; label: string }[] = [
  { key: 'cms', label: 'Programs' },
  { key: 'modelsops', label: 'Cat Modeling' },
  { key: 'notes', label: 'Underwriting Notes' },
  { key: 'burn', label: 'Burn & Claims' },
  { key: 'dag', label: 'Structuring Studio' },
  { key: 'exposure', label: 'Exposure & Map' },
];

export function ProgrammeBreadcrumb({
  current,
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
        {LEFT_STEPS.map((step) => (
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

      <div className="rl-breadcrumb-right">
        <button
          type="button"
          className={`rl-breadcrumb-step rl-breadcrumb-files ${current === 'files' ? 'active' : ''}`}
          aria-current={current === 'files' ? 'step' : undefined}
          onClick={() => onNavigate('files')}
          data-testid="breadcrumb-files-step"
        >
          Files
        </button>
      </div>
    </nav>
  );
}
