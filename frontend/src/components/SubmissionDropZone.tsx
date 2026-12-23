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
  const [catalogId, setCatalogId] = useState('');
  const [region, setRegion] = useState('');
  const [peril, setPeril] = useState('');
  const [vendor, setVendor] = useState('');
  const [rateFile, setRateFile] = useState<File | null>(null);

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
          eventCatalogId: catalogId.trim() || undefined,
          region: region.trim() || undefined,
          peril: peril.trim() || undefined,
          vendor: vendor.trim() || undefined,
          eventRateFile: rateFile,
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
            <option value="USD_K">Thousands ($K)</option>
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
        <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Catalogue
          <input
            aria-label="Vendor catalogue id"
            value={catalogId}
            placeholder="RMS / AIR id"
            onChange={(e) => setCatalogId(e.target.value)}
            style={{ width: 120, marginLeft: 6 }}
          />
        </label>
        <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Region
          <input
            aria-label="Declared region"
            value={region}
            placeholder="US-HI"
            onChange={(e) => setRegion(e.target.value)}
            style={{ width: 80, marginLeft: 6 }}
          />
        </label>
        <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Peril
          <input
            aria-label="Declared peril"
            value={peril}
            placeholder="WS"
            onChange={(e) => setPeril(e.target.value)}
            style={{ width: 60, marginLeft: 6 }}
          />
        </label>
        <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Vendor
          <input
            aria-label="Vendor"
            value={vendor}
            placeholder="RMS or AIR"
            onChange={(e) => setVendor(e.target.value)}
            style={{ width: 90, marginLeft: 6 }}
          />
        </label>
        <label style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Event-rate table
          <input
            aria-label="Event rate table file"
            type="file"
            accept=".csv,.parquet"
            onChange={(e) => setRateFile(e.target.files?.[0] ?? null)}
            style={{ marginLeft: 6 }}
          />
        </label>
        <span style={{ fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          CSV or Parquet ELT, PLT, and YELT/YLT are accepted on the platform. Declare USD, USD_K, USD_M, or USD_B.
          An ELT without Rate needs the catalogue id and event-rate table. Amounts are never rescaled from size.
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
