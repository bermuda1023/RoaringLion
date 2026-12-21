import { useRef, useState } from 'react';
import { intakeApi, type SubmissionDraftOut } from '../api/intake';

export const ACCEPTED_EXTS =
  '.pdf,.xlsx,.xlsm,.xls,.csv,.parquet,.txt,.md,.markdown,.text,.log,.png,.jpg,.jpeg,.webp,.gif,.heic,.heif,.bmp,.tif,.tiff';

export function SubmissionDropZone({
  programmeId,
  programmeLabel,
  onDraftCreated,
  compact = false,
  attachToProgramme = false,
  onBusyChange,
}: {
  programmeId?: string | null;
  programmeLabel?: string | null;
  onDraftCreated: (draft: SubmissionDraftOut) => void;
  compact?: boolean;
  /** Inside a programme, the file is attached and read. Submissions keeps the review step. */
  attachToProgramme?: boolean;
  onBusyChange?: (busy: boolean) => void;
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [dragOver, setDragOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lossUnit, setLossUnit] = useState('');
  const [numTrials, setNumTrials] = useState('');

  const handleFiles = async (files: FileList | File[] | null) => {
    if (!files || files.length === 0) return;
    setError(null);
    setBusy(true);
    onBusyChange?.(true);
    try {
      for (const file of Array.from(files)) {
        const draft = await intakeApi.uploadDropIn(file, programmeId, attachToProgramme, {
          lossUnit: lossUnit || undefined,
          numTrials: numTrials.trim() === '' ? undefined : Number(numTrials),
        });
        onDraftCreated(draft);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Submission upload failed.');
    } finally {
      setBusy(false);
      onBusyChange?.(false);
      if (inputRef.current) inputRef.current.value = '';
    }
  };

  return (
    <div>
      <div
        role="region"
        aria-label="Submission drop zone"
        data-testid="submission-drop-zone"
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragOver(false);
          void handleFiles(e.dataTransfer.files);
        }}
        onClick={() => !busy && inputRef.current?.click()}
        style={{
          border: `1.5px dashed ${dragOver ? 'var(--accent)' : 'var(--border-strong)'}`,
          background: dragOver ? 'var(--accent-bg)' : 'var(--surface-2)',
          borderRadius: 'var(--radius)',
          padding: compact ? '16px 18px' : '24px 22px',
          cursor: busy ? 'wait' : 'pointer',
          textAlign: 'center',
          transition: 'border-color 140ms ease, background 140ms ease',
        }}
      >
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPTED_EXTS}
          multiple
          data-testid="submission-file-input"
          aria-label="Upload submission file"
          style={{ display: 'none' }}
          onChange={(e) => void handleFiles(e.target.files)}
        />
        <div style={{ fontWeight: 600, color: 'var(--text-strong)', marginBottom: 4 }}>
          {busy
            ? attachToProgramme
              ? 'Reading the file…'
              : 'Ingesting submission into draft queue…'
            : programmeLabel
              ? `Drop PDF, Excel, CSV, text, or pictures for ${programmeLabel}`
              : 'Drop a submission PDF, Excel schedule, CSV, text file, or picture here'}
        </div>
        <div style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          {attachToProgramme ? (
            <>The file is attached to this programme and read on the platform.</>
          ) : (
            <>
              Accepts PDF, Excel (<code>.xlsx</code>, <code>.xls</code>), CSV, text (<code>.txt</code>, <code>.md</code>), and pictures (<code>.png</code>, <code>.jpg</code>, <code>.jpeg</code>, <code>.webp</code>, <code>.gif</code>, <code>.heic</code>). Draft only.{' '}
              {programmeLabel
                ? 'Confirming attaches the file to this programme.'
                : 'Nothing is written to a programme until you confirm.'}
            </>
          )}
        </div>
      </div>
      <div
        style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginTop: 8 }}
        onClick={(e) => e.stopPropagation()}
      >
        <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Loss unit
          <select
            aria-label="Loss unit"
            value={lossUnit}
            onChange={(e) => setLossUnit(e.target.value)}
            style={{ marginLeft: 6 }}
          >
            <option value="">Declare or use file header</option>
            <option value="USD_M">Millions ($M)</option>
            <option value="USD">Dollars</option>
            <option value="USD_B">Billions ($B)</option>
          </select>
        </label>
        <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          YELT trials
          <input
            aria-label="YELT trial count"
            type="number"
            min={1}
            value={numTrials}
            placeholder="Required if sparse"
            onChange={(e) => setNumTrials(e.target.value)}
            style={{ width: 120, marginLeft: 6 }}
          />
        </label>
        <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          YELT and ELT uploads need a declared unit. Sparse YELTs also need the catalogue trial count. Amounts are never rescaled from size.
        </span>
      </div>
      {error && (
        <div
          role="alert"
          style={{
            marginTop: 8,
            padding: '8px 12px',
            borderRadius: 'var(--radius-sm)',
            background: 'var(--negative-bg)',
            color: 'var(--negative)',
            fontSize: 'var(--fs-sm)',
          }}
        >
          {error}
        </div>
      )}
    </div>
  );
}
