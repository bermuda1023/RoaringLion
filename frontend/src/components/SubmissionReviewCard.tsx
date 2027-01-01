import { useEffect, useState } from 'react';
import { CreatableCombobox } from './CreatableCombobox';
import { getDirectory, upsertBrokerCompany, withCurrentName } from '../settings/directory';
import { SortableTh } from './SortableTh';
import { moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import {
  intakeApi,
  type IntakeExtractedData,
  type IntakeLayerDraft,
  type SubmissionConfirmResponse,
  type SubmissionDraftOut,
} from '../api/intake';

const SOURCE_LABEL: Record<string, string> = {
  DROP_IN: 'Drop-in',
  EMAIL: 'Email',
  FOLDER: 'Watched folder',
};

const FIELD_LABEL: Record<string, string> = {
  cedentName: 'Cedent',
  programmeName: 'Programme name',
  inceptionDate: 'Inception date',
  regionPerils: 'Region and peril',
  layers: 'Layers',
  lossHistory: 'Loss history',
  broker: 'Broker',
};

function scorePercent(score: number): string {
  return `${Math.round(score * 100)}%`;
}

function matchCopy(draft: SubmissionDraftOut, allowCreateProgramme: boolean): { title: string; detail: string } {
  const label = draft.targetProgrammeLabel || draft.targetProgrammeId || '';
  switch (draft.matchStatus) {
    case 'EXPLICIT':
      return {
        title: 'Programme supplied',
        detail: label
          ? `${label} was supplied with this file. The matcher did not choose it.`
          : 'A programme id was supplied with this file, and its name was not returned.',
      };
    case 'MATCHED':
      return {
        title: 'One programme matched',
        detail: label
          ? `${label} is the only programme that met the match bar. Confirming is a separate step.`
          : 'One programme met the match bar, and its name was not returned.',
      };
    case 'AMBIGUOUS':
      return {
        title: 'More than one programme fits',
        detail: allowCreateProgramme
          ? 'Choose one programme or create a new one. Confirm stays blocked until you do.'
          : 'Choose one programme. Confirm stays blocked until you do.',
      };
    case 'UNMATCHED':
      return {
        title: 'No programme matched',
        detail: allowCreateProgramme
          ? 'Nothing in the file reached the match bar. Confirming creates a new programme.'
          : 'Nothing in the file reached the match bar. Confirming attaches this file to the open programme.',
      };
    default:
      return label
        ? {
            title: 'Programme already chosen',
            detail: `${label} is stored on this draft. This row has no match result.`,
          }
        : {
            title: 'No match recorded',
            detail: 'This draft has no match result and no programme id.',
          };
  }
}

function fileStanding(item: SubmissionDraftOut): string {
  const status =
    item.status === 'PENDING_REVIEW'
      ? 'Pending review'
      : item.status === 'CONFIRMED'
        ? 'Confirmed'
        : item.status === 'DISCARDED'
          ? 'Discarded'
          : item.status;
  const target = item.targetProgrammeLabel || item.targetProgrammeId;
  return target ? `${status}. Target ${target}` : `${status}. No target programme`;
}

function confidenceTone(score: number): { bg: string; color: string; label: string } {
  if (score >= 0.85) return { bg: 'var(--positive-bg)', color: 'var(--positive)', label: 'High' };
  if (score >= 0.6) return { bg: 'var(--warning-bg)', color: 'var(--warning)', label: 'Medium' };
  return { bg: 'var(--negative-bg)', color: 'var(--negative)', label: 'Review' };
}

const LINE_NAMES = { writtenLine: 'Written line', estimatedSignedLine: 'Estimated signed line', signedLine: 'Signed line' };

export function SubmissionReviewCard({
  draft,
  groupDrafts,
  groupError,
  onSelectDraft,
  onConfirmed,
  onDiscarded,
  allowCreateProgramme = true,
  lockedProgrammeId = null,
}: {
  draft: SubmissionDraftOut;
  groupDrafts?: SubmissionDraftOut[];
  groupError?: string | null;
  onSelectDraft?: (draftId: string) => void;
  onConfirmed: (res: SubmissionConfirmResponse) => void;
  onDiscarded: (draft: SubmissionDraftOut) => void;
  /** Submission queue only. A programme Files tab never offers a new programme. */
  allowCreateProgramme?: boolean;
  lockedProgrammeId?: string | null;
}) {
  const [extracted, setExtracted] = useState<IntakeExtractedData>(draft.extracted);
  const { unitM } = moneyIn(extracted.currency);
  /** A row read from the file in another currency says so; the heading names the draft's currency. */
  const rowMark = (currency: string | undefined) =>
    currency && moneyIn(currency).unitM !== unitM ? moneyIn(currency).mark : '';
  const [confirmMode, setConfirmMode] = useState<'CREATE_NEW' | 'ATTACH_EXISTING'>(
    !allowCreateProgramme || draft.targetProgrammeId ? 'ATTACH_EXISTING' : 'CREATE_NEW',
  );
  const [ambiguousChoice, setAmbiguousChoice] = useState<string | null>(null);
  const [busy, setBusy] = useState<'confirm' | 'discard' | 'save' | null>(null);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [layerSort, setLayerSort] = useState<TableSort | null>(null);
  const [lossSort, setLossSort] = useState<TableSort | null>(null);
  const [exposureSort, setExposureSort] = useState<TableSort | null>(null);
  const [brokerNames, setBrokerNames] = useState<string[]>([]);
  const onLayerSort = (column: string) => setLayerSort((current) => toggleSort(current, column));
  const onLossSort = (column: string) => setLossSort((current) => toggleSort(current, column));
  const onExposureSort = (column: string) => setExposureSort((current) => toggleSort(current, column));
  const sortedLayers = sortBy(
    extracted.layers.map((lyr, idx) => ({ lyr, idx })),
    layerSort,
    ({ lyr }, column) => {
      switch (column) {
        case 'code':
          return lyr.layerCode;
        case 'type':
          return lyr.layerType;
        case 'limit':
          return lyr.limit;
        case 'attachment':
          return lyr.attachment;
        case 'premium':
          return lyr.depositPremium;
        case 'written':
          return lyr.writtenLine;
        case 'estimated':
          return lyr.estimatedSignedLine ?? null;
        case 'line':
          return lyr.signedLine;
        default:
          return null;
      }
    },
  );
  const sortedLosses = sortBy(extracted.lossHistory, lossSort, (row, column) => {
    switch (column) {
      case 'year':
        return row.year;
      case 'event':
        return row.eventName;
      case 'loss':
        return row.groundUpLossM;
      case 'peril':
        return row.regionPerilKey;
      default:
        return null;
    }
  });

  useEffect(() => {
    setExtracted(draft.extracted);
    setConfirmMode(!allowCreateProgramme || draft.targetProgrammeId ? 'ATTACH_EXISTING' : 'CREATE_NEW');
    setAmbiguousChoice(null);
    setError(null);
    setSavedMsg(null);
  }, [draft.draftId, draft.updatedAt, draft.matchStatus, allowCreateProgramme, draft.targetProgrammeId]);

  useEffect(() => {
    let cancelled = false;
    getDirectory()
      .then((directory) => {
        if (!cancelled) setBrokerNames(directory.brokerCompanies.map((row) => row.name));
      })
      .catch(() => {
        if (!cancelled) setBrokerNames([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const tone = confidenceTone(draft.overallConfidence);
  const isPending = draft.status === 'PENDING_REVIEW';

  const updateLayer = (idx: number, patch: Partial<IntakeLayerDraft>) => {
    setExtracted((prev) => {
      const next = [...prev.layers];
      const merged = { ...next[idx], ...patch };
      if ('depositPremium' in patch || 'limit' in patch) {
        merged.rol = merged.limit > 0 ? Number((merged.depositPremium / merged.limit).toFixed(6)) : null;
      }
      next[idx] = merged;
      return { ...prev, layers: next };
    });
  };

  const handleConfirm = async () => {
    setBusy('confirm');
    setError(null);
    const ambiguous = draft.matchStatus === 'AMBIGUOUS';
    if (ambiguous && !ambiguousChoice) {
      setError(allowCreateProgramme ? 'Choose a programme or create a new one before confirming.' : 'Choose a programme before confirming.');
      setBusy(null);
      return;
    }
    const createNew = allowCreateProgramme && (ambiguous ? ambiguousChoice === 'new' : confirmMode === 'CREATE_NEW');
    const targetProgrammeId = !allowCreateProgramme
      ? ambiguous && ambiguousChoice && ambiguousChoice !== 'new'
        ? ambiguousChoice
        : lockedProgrammeId || draft.targetProgrammeId
      : ambiguous
        ? createNew
          ? null
          : ambiguousChoice
        : createNew
          ? null
          : draft.targetProgrammeId;
    try {
      const res = await intakeApi.confirmDraft(draft.draftId, {
        mode: createNew ? 'CREATE_NEW' : 'ATTACH_EXISTING',
        targetProgrammeId,
        extracted,
        ...(ambiguous ? { reviewedMatch: true } : {}),
      });
      onConfirmed(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to confirm submission draft.');
    } finally {
      setBusy(null);
    }
  };

  const handleSaveEdits = async () => {
    setBusy('save');
    setError(null);
    setSavedMsg(null);
    try {
      await intakeApi.updateDraft(draft.draftId, extracted);
      setSavedMsg('Draft edits saved.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save submission draft edits.');
    } finally {
      setBusy(null);
    }
  };

  const handleDiscard = async () => {
    setBusy('discard');
    setError(null);
    try {
      const res = await intakeApi.discardDraft(draft.draftId);
      onDiscarded(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to discard submission draft.');
    } finally {
      setBusy(null);
    }
  };

  const graphLayerCount = draft.graph.nodes.filter((n) => n.nodeType === 'OCC_XL' || n.nodeType === 'AGG_XL').length;
  const graphPricingCount = draft.graph.nodes.filter((n) => n.nodeType === 'PRICING_OUTPUT').length;
  const ambiguous = draft.matchStatus === 'AMBIGUOUS';
  const candidates = draft.matchCandidates ?? [];
  const outcome = matchCopy(draft, allowCreateProgramme);
  const scores = Object.entries(extracted.fieldConfidence ?? {});
  const groupCount = draft.groupSize ?? (groupDrafts?.length || 1);
  const confirmLabel =
    busy === 'confirm'
      ? 'Writing…'
      : !allowCreateProgramme
        ? 'Confirm and attach to programme'
        : ambiguous
          ? !ambiguousChoice
            ? 'Choose a programme to confirm'
            : ambiguousChoice === 'new'
              ? 'Confirm as a new programme'
              : 'Confirm and attach to programme'
          : confirmMode === 'ATTACH_EXISTING' && draft.targetProgrammeId
            ? 'Confirm and attach to programme'
            : 'Confirm into Programs';

  return (
    <div
      className="card"
      data-testid="submission-review-card"
      style={{ borderColor: isPending ? 'var(--accent-strong)' : 'var(--border)' }}
    >
      <div className="card-title" style={{ flexWrap: 'wrap', gap: 10 }}>
        <div>
          <span>Review {draft.sourceFilename}</span>
          <p className="inbox-note" data-testid="draft-confidence-badge">
            {SOURCE_LABEL[draft.door] ?? draft.door}, {draft.sourceFileType}. Overall confidence {scorePercent(draft.overallConfidence)} ({tone.label}).{' '}
            {draft.status === 'PENDING_REVIEW' ? 'Pending review' : draft.status === 'CONFIRMED' ? 'Confirmed' : draft.status === 'DISCARDED' ? 'Discarded' : draft.status}.
          </p>
        </div>
        {isPending && (
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            {savedMsg && <span style={{ fontSize: 'var(--fs-sm)', color: 'var(--teal)' }}>{savedMsg}</span>}
            <button
              type="button"
              className="btn btn-ghost"
              data-testid="save-draft-btn"
              disabled={busy !== null}
              onClick={() => void handleSaveEdits()}
              title="Save field and layer edits before switching drafts or confirming."
            >
              {busy === 'save' ? 'Saving…' : 'Save draft'}
            </button>
            <button
              type="button"
              className="btn secondary"
              data-testid="discard-draft-btn"
              disabled={busy !== null}
              onClick={() => void handleDiscard()}
            >
              {busy === 'discard' ? 'Discarding…' : 'Discard'}
            </button>
            <button
              type="button"
              className="btn"
              data-testid="confirm-draft-btn"
              disabled={busy !== null || (ambiguous && !ambiguousChoice)}
              onClick={() => void handleConfirm()}
            >
              {confirmLabel}
            </button>
          </div>
        )}
      </div>

      <p className="inbox-note">
        Reference: <code>{draft.sourceRef || draft.sourceFilename}</code>
        {draft.simSetId && (
          <>
            . Loss source: <code>{draft.simSetId}</code>
            {draft.simSetName ? ` (${draft.simSetName})` : ''}
          </>
        )}
        . Sketched graph: {draft.graph.nodes.length} nodes ({graphLayerCount} layer{graphLayerCount === 1 ? '' : 's'}, {graphPricingCount} pricing output{graphPricingCount === 1 ? '' : 's'}), {draft.graph.edges.length} edges.
      </p>
      {draft.reusedExisting && (
        <p className="inbox-note" data-testid="reused-existing">
          This file was already in the queue. Its match and terms were left unchanged.
        </p>
      )}

      {groupCount > 1 && (
        <section className="inbox-group" data-testid="submission-group" aria-label="Files that arrived together">
          <h3>Arrived together</h3>
          <p className="inbox-note">
            {groupCount} files arrived together{draft.groupLabel ? ` from ${draft.groupLabel}` : ''}. They may share a target programme. Each file stays pending until you confirm that file.
          </p>
          {groupError && <p className="inbox-note">{groupError}</p>}
          {groupDrafts && groupDrafts.length > 0 && (
            <ul className="inbox-scores">
              {groupDrafts.map((item) => (
                <li key={item.draftId}>
                  {onSelectDraft && item.draftId !== draft.draftId ? (
                    <button type="button" className="btn btn-ghost" onClick={() => onSelectDraft(item.draftId)}>
                      {item.sourceFilename}
                    </button>
                  ) : (
                    <strong>{item.sourceFilename}</strong>
                  )}{' '}
                  {fileStanding(item)}
                  {item.draftId === draft.draftId ? ' (this file)' : ''}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <section className="inbox-mapping" data-testid="match-outcome">
        <h3>{outcome.title}</h3>
        <p className="inbox-note">{outcome.detail}</p>
        {ambiguous && (
          <fieldset className="inbox-choice" data-testid="ambiguous-candidates">
            <legend>Choose a programme</legend>
            {candidates.length === 0 && (
              <p className="inbox-note">The server marked this match as ambiguous and did not send any programmes.</p>
            )}
            {candidates.map((candidate) => (
              <label key={candidate.programmeId}>
                <input
                  type="radio"
                  name={`ambiguous-${draft.draftId}`}
                  checked={ambiguousChoice === candidate.programmeId}
                  onChange={() => setAmbiguousChoice(candidate.programmeId)}
                />
                <span>
                  {candidate.label || candidate.programmeId}
                  <span className="inbox-meta">
                    Score {candidate.score}
                    {candidate.reason ? `. ${candidate.reason}` : ''}
                  </span>
                </span>
              </label>
            ))}
            {allowCreateProgramme && (
            <label>
              <input
                type="radio"
                name={`ambiguous-${draft.draftId}`}
                checked={ambiguousChoice === 'new'}
                onChange={() => setAmbiguousChoice('new')}
              />
              <span>Create a new programme</span>
            </label>
            )}
          </fieldset>
        )}
        {!ambiguous && allowCreateProgramme && draft.targetProgrammeId && isPending && (
          <fieldset className="inbox-choice">
            <legend>What to write</legend>
            <label>
              <input
                type="radio"
                name={`mode-${draft.draftId}`}
                checked={confirmMode === 'ATTACH_EXISTING'}
                onChange={() => setConfirmMode('ATTACH_EXISTING')}
              />
              Attach to {draft.targetProgrammeLabel || draft.targetProgrammeId}. Status stays as it is.
            </label>
            <label>
              <input
                type="radio"
                name={`mode-${draft.draftId}`}
                checked={confirmMode === 'CREATE_NEW'}
                onChange={() => setConfirmMode('CREATE_NEW')}
              />
              Create a new programme instead.
            </label>
          </fieldset>
        )}
        {!ambiguous && !allowCreateProgramme && isPending && (
          <p className="inbox-note" data-testid="programme-attach-only">
            Confirming attaches this file to {draft.targetProgrammeLabel || lockedProgrammeId || 'this programme'}. It does not create a programme.
          </p>
        )}
        {scores.length > 0 ? (
          <ul className="inbox-scores" data-testid="field-scores">
            {scores.map(([key, score]) => (
              <li key={key}>
                {FIELD_LABEL[key] ?? key}: {scorePercent(score)}
              </li>
            ))}
          </ul>
        ) : (
          <p className="inbox-note">No field scores were returned.</p>
        )}
      </section>

      <section className={extracted.warnings.length > 0 ? 'inbox-exceptions' : 'inbox-mapping'} data-testid="match-exceptions">
        <h3>Exceptions</h3>
        {extracted.warnings.length > 0 ? (
          <ul>
            {extracted.warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        ) : (
          <p className="inbox-note">No exceptions reported.</p>
        )}
      </section>

      {extracted.rawExcerpt && (
        <section className="inbox-mapping" data-testid="submission-reading">
          <h3>Reading</h3>
          <p className="inbox-note">{extracted.rawExcerpt}</p>
        </section>
      )}

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
          gap: 10,
          marginBottom: 14,
        }}
      >
        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Cedent
          <input
            type="text"
            aria-label="Cedent"
            disabled={!isPending}
            value={extracted.cedentName}
            onChange={(e) => setExtracted((p) => ({ ...p, cedentName: e.target.value }))}
          />
        </label>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Programme Name
          <input
            type="text"
            aria-label="Programme Name"
            disabled={!isPending}
            value={extracted.programmeName}
            onChange={(e) => setExtracted((p) => ({ ...p, programmeName: e.target.value }))}
          />
        </label>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Inception Date
          <input
            type="text"
            aria-label="Inception Date"
            disabled={!isPending}
            value={extracted.inceptionDate ?? ''}
            onChange={(e) => setExtracted((p) => ({ ...p, inceptionDate: e.target.value || null }))}
          />
        </label>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Region / Peril
          <input
            type="text"
            aria-label="Region / Peril"
            disabled={!isPending}
            value={extracted.regionPerils.join(', ')}
            onChange={(e) =>
              setExtracted((p) => ({
                ...p,
                regionPerils: e.target.value
                  .split(',')
                  .map((s) => s.trim())
                  .filter(Boolean),
              }))
            }
          />
        </label>
        <CreatableCombobox
          label="Broker"
          value={extracted.broker}
          disabled={!isPending}
          labelStyle={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}
          options={withCurrentName(brokerNames, extracted.broker)}
          onChange={(name) => setExtracted((current) => ({ ...current, broker: name }))}
          onCreate={async (name) => {
            await upsertBrokerCompany(name);
            setBrokerNames((current) => withCurrentName(current, name));
          }}
        />
      </div>

      {extracted.layers.length > 0 && (
        <div style={{ marginBottom: 14 }}>
          <div style={{ fontSize: 'var(--fs-xs)', fontWeight: 600, color: 'var(--text-muted)', marginBottom: 6 }}>
            Extracted Layers ({extracted.layers.length})
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <SortableTh column="code" sort={layerSort} onSort={onLayerSort}>Code</SortableTh>
                  <SortableTh column="type" sort={layerSort} onSort={onLayerSort}>Type</SortableTh>
                  <SortableTh column="limit" sort={layerSort} onSort={onLayerSort} className="num">Limit ({unitM})</SortableTh>
                  <SortableTh column="attachment" sort={layerSort} onSort={onLayerSort} className="num">Attachment ({unitM})</SortableTh>
                  <SortableTh column="premium" sort={layerSort} onSort={onLayerSort} className="num">Premium ({unitM})</SortableTh>
                  <SortableTh column="written" sort={layerSort} onSort={onLayerSort} className="num">Written (%)</SortableTh>
                  <SortableTh column="estimated" sort={layerSort} onSort={onLayerSort} className="num" title="Used while the layer is not signed.">Est. signed (%)</SortableTh>
                  <SortableTh column="line" sort={layerSort} onSort={onLayerSort} className="num" title="Blank = not signed yet: the estimated line counts, else the written line. 0 = 0% signed.">Signed (%)</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortedLayers.map(({ lyr, idx }) => (
                  <tr key={`${lyr.layerCode}-${idx}`}>
                    <td>{lyr.layerCode}</td>
                    <td>{lyr.layerType}</td>
                    <td className="num">
                      <input
                        type="number"
                        step="0.5"
                        disabled={!isPending}
                        value={lyr.limit}
                        style={{ width: 84, textAlign: 'right' }}
                        onChange={(e) => updateLayer(idx, { limit: Number(e.target.value) || 0 })}
                      />
                    </td>
                    <td className="num">
                      <input
                        type="number"
                        step="0.5"
                        disabled={!isPending}
                        value={lyr.attachment}
                        style={{ width: 84, textAlign: 'right' }}
                        onChange={(e) => updateLayer(idx, { attachment: Number(e.target.value) || 0 })}
                      />
                    </td>
                    <td className="num">
                      <input
                        type="number"
                        step="0.1"
                        disabled={!isPending}
                        value={lyr.depositPremium}
                        style={{ width: 84, textAlign: 'right' }}
                        onChange={(e) => updateLayer(idx, { depositPremium: Number(e.target.value) || 0 })}
                      />
                    </td>
                    {(['writtenLine', 'estimatedSignedLine', 'signedLine'] as const).map((key) => (
                      <td className="num" key={key}>
                        <input
                          type="number"
                          step="1"
                          min="0"
                          max="100"
                          aria-label={`${LINE_NAMES[key]} for ${lyr.layerCode}`}
                          disabled={!isPending}
                          value={lyr[key] == null ? '' : Number((lyr[key] * 100).toFixed(4))}
                          style={{ width: 70, textAlign: 'right' }}
                          onChange={(e) => {
                            const blank = (key === 'estimatedSignedLine' || key === 'signedLine') && e.target.value === '';
                            updateLayer(idx, { [key]: blank ? null : Math.min(1, Math.max(0, (Number(e.target.value) || 0) / 100)) });
                          }}
                        />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {(extracted.exposureHistory?.length ?? 0) > 0 && (
        <div style={{ marginBottom: 10 }}>
          <div style={{ fontSize: 'var(--fs-sm)', fontWeight: 600, color: 'var(--text-muted)', marginBottom: 6 }}>
            Exposure history ({extracted.exposureHistory?.length})
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <SortableTh column="year" sort={exposureSort} onSort={onExposureSort}>Year</SortableTh>
                  <SortableTh column="policies" sort={exposureSort} onSort={onExposureSort} className="num">Policies</SortableTh>
                  <SortableTh column="premium" sort={exposureSort} onSort={onExposureSort} className="num">Premium ({unitM})</SortableTh>
                  <SortableTh column="tiv" sort={exposureSort} onSort={onExposureSort} className="num">TIV ({unitM})</SortableTh>
                  <SortableTh column="score" sort={exposureSort} onSort={onExposureSort} className="num">Score</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy(extracted.exposureHistory ?? [], exposureSort, (row, column) => {
                  if (column === 'year') return row.year;
                  if (column === 'policies') return row.policyCount;
                  if (column === 'premium') return row.premiumM;
                  if (column === 'tiv') return row.tivM;
                  if (column === 'score') return row.confidence;
                  return null;
                }).map((row) => (
                  <tr key={`${row.year}-${row.sourceFilename}`}>
                    <td>{row.year}</td>
                    <td className="num">{row.policyCount ?? '—'}</td>
                    <td className="num">{row.premiumM == null ? '—' : `${rowMark(row.currency)}${row.premiumM}`}</td>
                    <td className="num">{row.tivM == null ? '—' : `${rowMark(row.currency)}${row.tivM}`}</td>
                    <td className="num">{row.confidence == null ? '—' : scorePercent(row.confidence)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {extracted.lossHistory.length > 0 && (
        <div style={{ marginBottom: 10 }}>
          <div style={{ fontSize: 'var(--fs-xs)', fontWeight: 600, color: 'var(--text-muted)', marginBottom: 6 }}>
            Extracted Loss History ({extracted.lossHistory.length})
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <SortableTh column="year" sort={lossSort} onSort={onLossSort}>Year</SortableTh>
                  <SortableTh column="event" sort={lossSort} onSort={onLossSort}>Event</SortableTh>
                  <SortableTh column="loss" sort={lossSort} onSort={onLossSort} className="num">Ground-Up Loss ({unitM})</SortableTh>
                  <SortableTh column="peril" sort={lossSort} onSort={onLossSort}>Region / Peril</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortedLosses.map((row, idx) => (
                  <tr key={idx}>
                    <td>{row.year ?? '—'}</td>
                    <td>{row.eventName}</td>
                    <td className="num">{rowMark(row.currency)}{row.groundUpLossM.toFixed(1)}</td>
                    <td>{row.regionPerilKey ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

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
