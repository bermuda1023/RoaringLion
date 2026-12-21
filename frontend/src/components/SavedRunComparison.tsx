import { useEffect, useMemo, useState } from 'react';
import { rememberAuditName, rememberedAuditName } from '../audit/rememberedName';
import { fmtMoneyM, fmtNum, fmtPct, fmtRatioPct } from '../utils/format';
import {
  compareSavedRuns,
  constraintSummary,
  objectiveShortLabel,
  themeLabel,
  type RunTheme,
  type SavedOptimizerRun,
  type SavedRunConstraint,
  type ThemeRow,
} from '../utils/savedOptimizerRun';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { SortableTh } from './SortableTh';

const THEME_RANK: Record<RunTheme, number> = {
  BENEFICIAL: 0,
  DESTRUCTIVE: 1,
  MIXED: 2,
  UNEVEN: 3,
};

function formatSavedAt(iso: string): string {
  const moment = new Date(iso);
  if (Number.isNaN(moment.getTime())) return iso;
  const text = moment.toLocaleString('en-GB', {
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZone: 'UTC',
  });
  return `${text} UTC`;
}

function horizonLabel(horizon: string): string {
  return horizon === 'FORWARD_PLANNING' ? 'Forward' : horizon === 'CURRENT' ? 'Current' : horizon;
}

function viewLabel(view: string): string {
  return view === 'ADJUSTED' ? 'Adjusted' : view === 'UNADJUSTED' ? 'Unadjusted' : view;
}

function ratioText(value: number): string {
  return `${fmtNum(value, 2)}×`;
}

function runCountText(row: ThemeRow): string {
  if (row.runCount === row.selectedCount) return String(row.runCount);
  return `${row.runCount} of ${row.selectedCount}`;
}

function shortConstraints(rows: readonly SavedRunConstraint[]): string {
  const full = constraintSummary(rows);
  if (rows.length <= 2) return full;
  const head = rows
    .slice(0, 2)
    .map((row) => (row.detail ? `${row.label} ${row.detail}` : row.label))
    .join(' · ');
  return `${head} · +${rows.length - 2}`;
}

function boundText(run: SavedOptimizerRun): string {
  const count = run.layerBounds?.length ?? 0;
  if (count === 0) return '';
  return count === 1 ? '1 participation bound' : `${count} participation bounds`;
}

function constraintLine(run: SavedOptimizerRun): { short: string; title: string } {
  const bounds = boundText(run);
  const summary = constraintSummary(run.constraints);
  const title = [summary === 'None' ? '' : summary, bounds].filter(Boolean).join(' · ') || 'None';
  const shortBase = shortConstraints(run.constraints);
  const short = bounds ? (shortBase === 'None' ? bounds : `${shortBase} · ${bounds}`) : shortBase;
  return { short, title };
}

function horizonLine(run: SavedOptimizerRun): { text: string; title: string } {
  const base = horizonLabel(run.horizon);
  const statuses = run.includedStatuses;
  if (!statuses || statuses.length === 0) {
    return { text: base, title: 'Default statuses for this horizon' };
  }
  return { text: `${base} · ${statuses.length}`, title: statuses.join(', ') };
}

function retroTitle(run: SavedOptimizerRun): string {
  if (!run.retro.enabled) return 'Retro optimization was off';
  const cat = run.retro.includeCatXl
    ? run.retro.catXlReinstatements != null
      ? `Cat XL · ${fmtNum(run.retro.catXlReinstatements, 0)} reinst. at ${fmtPct(run.retro.catXlReinstatementPct ?? 100, 0)}`
      : 'Cat XL'
    : 'No cat XL';
  return `${run.retro.includeAggXl ? 'Agg XL' : 'No agg XL'} · ${cat} · cost of capital ${fmtPct(run.retro.costOfCapitalPct, 0)}`;
}

export function SavedRunComparison({
  runs,
  loadFailed,
  canSave,
  saving,
  saveError,
  solveNote,
  onSave,
  onRemove,
}: {
  runs: SavedOptimizerRun[];
  loadFailed: boolean;
  canSave: boolean;
  saving: boolean;
  saveError: string | null;
  solveNote?: string | null;
  onSave: (label: string) => void;
  onRemove: (runId: string) => void;
}) {
  const [label, setLabel] = useState('');
  const [auditName, setAuditName] = useState(rememberedAuditName);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [runSort, setRunSort] = useState<TableSort | null>(null);
  const [themeSort, setThemeSort] = useState<TableSort | null>(null);

  useEffect(() => {
    setSelected((current) => {
      const ids = new Set(runs.map((run) => run.runId));
      const next = new Set([...current].filter((id) => ids.has(id)));
      return next.size === current.size ? current : next;
    });
  }, [runs]);

  const selectedRuns = useMemo(
    () => runs.filter((run) => selected.has(run.runId)),
    [runs, selected],
  );
  const themes = useMemo(() => compareSavedRuns(selectedRuns), [selectedRuns]);
  const themeRows = useMemo(
    () =>
      sortBy(themes, themeSort, (row, column) => {
        if (column === 'layer') return `${row.cedentName} ${row.layerName}`;
        if (column === 'theme') return THEME_RANK[row.theme];
        if (column === 'runs') return row.runCount;
        if (column === 'typical') return row.typicalDeltaShare;
        if (column === 'objectives') return row.objectives.map(objectiveShortLabel).join(', ');
        return null;
      }),
    [themes, themeSort],
  );
  const runRows = useMemo(
    () =>
      sortBy(runs, runSort, (run, column) => {
        if (column === 'on') return selected.has(run.runId);
        if (column === 'saved') return run.savedAt;
        if (column === 'name') return run.label;
        if (column === 'objective') return objectiveShortLabel(run.objective);
        if (column === 'horizon') return horizonLabel(run.horizon);
        if (column === 'view') return viewLabel(run.view);
        if (column === 'fund') return run.fundCapitalM;
        if (column === 'minLine') return run.minLineShare;
        if (column === 'lock') return run.lockInForceHedges;
        if (column === 'retro') return run.retro.enabled;
        if (column === 'constraints') return constraintSummary(run.constraints);
        if (column === 'point') return run.selectedPointIndex;
        if (column === 'return') return run.metrics.expectedProfitM;
        if (column === 'fundReturn') return run.metrics.meanRocPct;
        if (column === 'collateral') return run.metrics.returnOnCollateralPct;
        if (column === 'sharpe') return run.metrics.returnToStdDev;
        if (column === 'tvar100') return run.metrics.tvar100M;
        if (column === 'tvar250') return run.metrics.tvar250M;
        return null;
      }),
    [runs, runSort, selected],
  );

  const objectiveLine = [...new Set(selectedRuns.map((run) => objectiveShortLabel(run.objective)))].join(', ');
  const themeCounts = {
    beneficial: themes.filter((row) => row.theme === 'BENEFICIAL').length,
    destructive: themes.filter((row) => row.theme === 'DESTRUCTIVE').length,
    mixed: themes.filter((row) => row.theme === 'MIXED').length,
    uneven: themes.filter((row) => row.theme === 'UNEVEN').length,
  };

  const toggle = (runId: string) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(runId)) next.delete(runId);
      else next.add(runId);
      return next;
    });
  };

  return (
    <section className="panel saved-run-panel" data-testid="saved-run-panel" style={{ marginBottom: 14 }}>
      <div className="saved-run-head">
        <div>
          <div className="panel-title" style={{ marginBottom: 2 }}>
            Saved runs
          </div>
          <p className="saved-run-note">
            Each save keeps this frontier point. It does not change the live book.
          </p>
        </div>
        <form
          className="saved-run-save"
          onSubmit={(event) => {
            event.preventDefault();
            if (!canSave || saving) return;
            rememberAuditName(auditName);
            onSave(label);
            setLabel('');
          }}
        >
          <input
            aria-label="Your name for this save"
            placeholder="Your name, unverified"
            value={auditName}
            onChange={(event) => setAuditName(event.target.value)}
            maxLength={120}
          />
          <input
            aria-label="Saved run name"
            placeholder="Name (optional)"
            value={label}
            onChange={(event) => setLabel(event.target.value)}
            maxLength={120}
          />
          <button type="submit" className="btn" disabled={!canSave || saving}>
            {saving ? 'Saving…' : 'Save this point'}
          </button>
        </form>
      </div>
      {solveNote && (
        <p className="saved-run-note" data-testid="saved-run-solve-note">
          {solveNote}
        </p>
      )}
      {saveError && <div className="error-banner">{saveError}</div>}
      {loadFailed && <div className="warning-banner">Saved runs could not be loaded.</div>}

      <div className="saved-run-scroll" data-testid="saved-run-scroll" style={{ maxHeight: 220, overflow: 'auto' }}>
        {runRows.length === 0 ? (
          <p className="saved-run-empty">No saved runs yet. Solve a frontier, then save the point you are looking at.</p>
        ) : (
          <table aria-label="Saved optimization runs">
            <thead>
              <tr>
                <SortableTh column="on" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))}>
                  On
                </SortableTh>
                <SortableTh column="saved" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))}>
                  Saved
                </SortableTh>
                <SortableTh column="name" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))}>
                  Name
                </SortableTh>
                <SortableTh column="objective" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))}>
                  Objective
                </SortableTh>
                <SortableTh column="horizon" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))}>
                  Horizon
                </SortableTh>
                <SortableTh column="view" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))}>
                  View
                </SortableTh>
                <SortableTh column="fund" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))} className="num" title="Fund capital">
                  Fund
                </SortableTh>
                <SortableTh column="minLine" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))} className="num" title="Minimum line">
                  Min line
                </SortableTh>
                <SortableTh column="lock" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))} title="In-force hedge lock">
                  Hedge lock
                </SortableTh>
                <SortableTh column="retro" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))} title="Retro optimization">
                  Retro
                </SortableTh>
                <SortableTh column="constraints" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))}>
                  Constraints
                </SortableTh>
                <SortableTh column="point" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))} className="num" title="Frontier point that was saved">
                  Point
                </SortableTh>
                <SortableTh column="return" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))} className="num" title="Expected return">
                  Exp. return
                </SortableTh>
                <SortableTh column="fundReturn" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))} className="num" title="Return on fund capital">
                  On fund
                </SortableTh>
                <SortableTh column="collateral" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))} className="num" title="Return on trust collateral">
                  On collateral
                </SortableTh>
                <SortableTh
                  column="sharpe"
                  sort={runSort}
                  onSort={(column) => setRunSort((current) => toggleSort(current, column))}
                  className="num"
                  title="Sharpe: expected profit ÷ standard deviation of annual profit"
                >
                  Sharpe
                </SortableTh>
                <SortableTh column="tvar100" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))} className="num" title="1-in-100 TVaR">
                  1-in-100
                </SortableTh>
                <SortableTh column="tvar250" sort={runSort} onSort={(column) => setRunSort((current) => toggleSort(current, column))} className="num" title="1-in-250 TVaR">
                  1-in-250
                </SortableTh>
              </tr>
            </thead>
            <tbody>
              {runRows.map((run) => {
                const constraints = constraintLine(run);
                const horizon = horizonLine(run);
                return (
                  <tr key={run.runId} data-testid={`saved-run-${run.runId}`}>
                    <td>
                      <input
                        type="checkbox"
                        checked={selected.has(run.runId)}
                        aria-label={`Select ${run.label}`}
                        onChange={() => toggle(run.runId)}
                      />
                    </td>
                    <td>{formatSavedAt(run.savedAt)}</td>
                    <td>
                      <div className="saved-run-name">
                        <span>{run.label}</span>
                        <button type="button" className="btn btn-ghost" aria-label={`Remove ${run.label}`} onClick={() => onRemove(run.runId)}>
                          Remove
                        </button>
                      </div>
                    </td>
                    <td>{objectiveShortLabel(run.objective)}</td>
                    <td title={horizon.title}>{horizon.text}</td>
                    <td>{viewLabel(run.view)}</td>
                    <td className="num">{fmtMoneyM(run.fundCapitalM, 0)}</td>
                    <td className="num">{fmtRatioPct(run.minLineShare, 1)}</td>
                    <td>{run.lockInForceHedges ? 'On' : 'Off'}</td>
                    <td title={retroTitle(run)}>{run.retro.enabled ? 'On' : 'Off'}</td>
                    <td className="constraint-cell" title={constraints.title}>
                      {constraints.short}
                    </td>
                    <td className="num" title={run.selectedPointStatus || undefined}>
                      #{run.selectedPointIndex + 1}
                    </td>
                    <td className="num">{fmtMoneyM(run.metrics.expectedProfitM, 2)}</td>
                    <td className="num">{fmtPct(run.metrics.meanRocPct, 1)}</td>
                    <td className="num">{fmtPct(run.metrics.returnOnCollateralPct, 1)}</td>
                    <td className="num" title="Expected profit ÷ standard deviation of annual profit">
                      {ratioText(run.metrics.returnToStdDev)}
                    </td>
                    <td className="num">{fmtMoneyM(run.metrics.tvar100M, 1)}</td>
                    <td className="num">{fmtMoneyM(run.metrics.tvar250M, 1)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      {selectedRuns.length > 0 && (
        <div className="saved-run-metrics" data-testid="saved-run-metrics" style={{ maxHeight: 88, overflow: 'auto' }}>
          {selectedRuns.map((run) => (
            <div key={run.runId}>
              <strong>{run.label}</strong>
              <span>Std {fmtMoneyM(run.metrics.stdDevM, 2)}</span>
              <span>Profit/1-in-100 {ratioText(run.metrics.returnToTvar100)}</span>
              <span>Profit/1-in-250 {ratioText(run.metrics.returnToTvar250)}</span>
              <span>Profit/1-in-500 {ratioText(run.metrics.returnToTvar500)}</span>
              <span>Profit/1-in-1000 {ratioText(run.metrics.returnToTvar1000)}</span>
              <span>VaR 100 {fmtMoneyM(run.metrics.var100M, 1)}</span>
              <span>VaR 250 {fmtMoneyM(run.metrics.var250M, 1)}</span>
              <span>Collateral {fmtMoneyM(run.metrics.deployedCollateralM, 1)}</span>
              <span>EL {fmtMoneyM(run.metrics.expectedLossM, 2)}</span>
              <span>Premium {fmtMoneyM(run.metrics.grossPremiumM, 2)}</span>
            </div>
          ))}
        </div>
      )}

      <div className="saved-run-theme">
        <div className="panel-title" style={{ marginBottom: 2 }}>
          Common theme
        </div>
        {selectedRuns.length < 2 ? (
          <p className="saved-run-empty">Select two or more saved runs. A layer that moves the same way in all of them is the theme.</p>
        ) : (
          <>
            <p className="saved-run-note" data-testid="saved-run-theme-summary">
              {selectedRuns.length} runs · {objectiveLine} · {themeCounts.beneficial} beneficial · {themeCounts.destructive}{' '}
              destructive · {themeCounts.mixed} mixed
              {themeCounts.uneven > 0 ? ` · ${themeCounts.uneven} uneven` : ''}
            </p>
            <p className="saved-run-legend">
              Beneficial: share up in every selected run. Destructive: share cut in every selected run. Mixed: up in some and down in others. Uneven: moved, but not in every selected run.
            </p>
            <div
              className="saved-run-scroll"
              data-testid="saved-run-theme-scroll"
              style={{ maxHeight: 260, overflow: 'auto' }}
            >
              {themeRows.length === 0 ? (
                <p className="saved-run-empty">No layer moved together across these runs.</p>
              ) : (
                <table aria-label="Layers that move together">
                  <thead>
                    <tr>
                      <SortableTh column="layer" sort={themeSort} onSort={(column) => setThemeSort((current) => toggleSort(current, column))}>
                        Layer
                      </SortableTh>
                      <SortableTh column="theme" sort={themeSort} onSort={(column) => setThemeSort((current) => toggleSort(current, column))}>
                        Theme
                      </SortableTh>
                      <SortableTh column="runs" sort={themeSort} onSort={(column) => setThemeSort((current) => toggleSort(current, column))} className="num" title="Selected runs that include this layer">
                        Runs
                      </SortableTh>
                      <SortableTh column="typical" sort={themeSort} onSort={(column) => setThemeSort((current) => toggleSort(current, column))} className="num" title="Median share change">
                        Typical Δ
                      </SortableTh>
                      <SortableTh column="objectives" sort={themeSort} onSort={(column) => setThemeSort((current) => toggleSort(current, column))}>
                        Objectives
                      </SortableTh>
                    </tr>
                  </thead>
                  <tbody>
                    {themeRows.map((row) => (
                      <tr key={row.layerKey} data-testid={`theme-row-${row.layerKey}`}>
                        <td>
                          <div style={{ fontWeight: 600 }}>{row.cedentName}</div>
                          <div style={{ color: 'var(--text-muted)' }}>{row.layerName}</div>
                        </td>
                        <td>
                          <span className={`theme-pill ${row.theme.toLowerCase()}`}>{themeLabel(row.theme)}</span>
                        </td>
                        <td className="num" title={`${row.increasedCount} increased · ${row.cutCount} cut`}>
                          {runCountText(row)}
                        </td>
                        <td className={`num ${row.typicalDeltaShare > 0 ? 'pass' : row.typicalDeltaShare < 0 ? 'fail' : ''}`}>
                          {fmtRatioPct(row.typicalDeltaShare, 1, { signed: true })}
                        </td>
                        <td>{row.objectives.map(objectiveShortLabel).join(', ')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </>
        )}
      </div>
    </section>
  );
}
