import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { api, fetchJson, postJson } from '../api/client';
import { ProfitBuildUp } from '../components/ProfitBuildUp';
import { RetroMarketCurveChart } from '../components/RetroMarketCurveChart';
import { SortableTh } from '../components/SortableTh';
import { fmtPct, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import {
  RETRO_BOOK_ID,
  fetchInwardsRetroPoints,
  fetchRetroCurves,
  fitCatastropheCurve,
  saveRetroCurves,
  type InwardsRetroPoint,
  type RetroMarketCurves,
} from '../utils/retroMarketCurve';

const NO_INWARDS_POINTS: InwardsRetroPoint[] = [];

export function AllocationAndBranches({ totalCapital = 450 }: { totalCapital?: number }) {
  const qc = useQueryClient();
  const [allocMethod, setAllocMethod] = useState('TAIL_RELIEF_COTVAR');
  const [retroRp, setRetroRp] = useState('US-FL-WS');
  const [retroTriggerBn, setRetroTriggerBn] = useState(40);
  const [retroLimit, setRetroLimit] = useState(25);
  const [branchName, setBranchName] = useState('');
  const [branchProgId, setBranchProgId] = useState('');
  const [branchShare, setBranchShare] = useState(0.5);
  const [stressRp, setStressRp] = useState('US-FL-WS');
  const [targetRoc, setTargetRoc] = useState(0.0);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [allocSort, setAllocSort] = useState<TableSort | null>(null);
  const onAllocSort = (column: string) => setAllocSort((current) => toggleSort(current, column));
  const programmesQ = useQuery({ queryKey: ['programmes'], queryFn: () => api.listProgrammes() });
  const scenariosQ = useQuery({ queryKey: ['scenarios'], queryFn: () => fetchJson<any[]>('/api/scenarios') });
  const activeBranchProgId = branchProgId || programmesQ.data?.[0]?.programmeId || 'prog-farmers-us-27';
  const curvesKey = ['retro-market-curves', RETRO_BOOK_ID] as const;
  const curvesQ = useQuery({
    queryKey: curvesKey,
    queryFn: () => fetchRetroCurves(RETRO_BOOK_ID),
  });
  const curves = curvesQ.data;
  const pointsKey = ['inwards-retro-points', RETRO_BOOK_ID] as const;
  const pointsQ = useQuery({
    queryKey: pointsKey,
    queryFn: () => fetchInwardsRetroPoints(RETRO_BOOK_ID),
  });
  const retroPoints = pointsQ.data ?? NO_INWARDS_POINTS
  const saveSeq = useRef(0);

  const updateCurves = (next: RetroMarketCurves) => {
    if (!curvesQ.data) return;
    const seq = ++saveSeq.current;
    setSaveError(null);
    qc.setQueryData(curvesKey, next);
    void saveRetroCurves(next, RETRO_BOOK_ID).then(
      (saved) => {
        if (seq === saveSeq.current) qc.setQueryData(curvesKey, saved);
      },
      (err: unknown) => {
        if (seq === saveSeq.current) setSaveError(err instanceof Error ? err.message : String(err));
      },
    );
  };

  const allocKey = `${allocMethod}|${retroRp}|${retroTriggerBn}|${retroLimit}|${totalCapital}`;
  const allocKeyRef = useRef(allocKey);
  allocKeyRef.current = allocKey;
  const allocPending = useRef(allocKey);
  const [allocFor, setAllocFor] = useState<string | null>(null);
  const allocMut = useMutation({
    mutationFn: () => {
      allocPending.current = allocKeyRef.current;
      return postJson<any>('/api/allocation/gross-net', {
        view: 'ADJUSTED',
        totalCapital,
        allocationMethod: allocMethod,
        retroIlwRegionPerils: [retroRp],
        retroIlwTriggerBn: retroTriggerBn,
        retroIlwLimitM: retroLimit,
        retroIlwRol: 0.2,
      });
    },
    onSuccess: () => setAllocFor(allocPending.current),
  });

  const branchesQ = useQuery({
    queryKey: ['branches'],
    queryFn: () => fetchJson<any[]>('/api/branches'),
  });

  const createBranchMut = useMutation({
    mutationFn: () =>
      postJson<any>('/api/branches', {
        name: branchName,
        signedLineOverrides: { [activeBranchProgId]: branchShare },
      }),
    onSuccess: (br) => {
      qc.invalidateQueries({ queryKey: ['branches'] });
      diffMut.mutate(br.branchId);
      btMut.mutate(br.branchId);
    },
  });

  const diffMut = useMutation({
    mutationFn: (branchId: string) =>
      postJson<any>(`/api/branches/${branchId}/diff?view=ADJUSTED&totalCapital=${totalCapital}`),
  });

  const btKey = String(totalCapital);
  const btKeyRef = useRef(btKey);
  btKeyRef.current = btKey;
  const btPending = useRef(btKey);
  const [btFor, setBtFor] = useState<string | null>(null);
  const btMut = useMutation({
    mutationFn: (branchId?: string) => {
      btPending.current = btKeyRef.current;
      return postJson<any>('/api/backtest/matrix', {
        branchId: branchId ?? null,
        startYear: 1990,
        endYear: 2025,
        totalCapital,
        asIsTrended: true,
      });
    },
    onSuccess: () => setBtFor(btPending.current),
  });

  const reverseMut = useMutation({
    mutationFn: () =>
      postJson<any>('/api/scenarios/reverse-stress', {
        name: `Reverse Stress (${stressRp}) ROC <= ${targetRoc}%`,
        targetRocPct: targetRoc,
        totalCapital,
        seedRegionPeril: stressRp,
        baseGroundUpM: 100,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['scenarios'] }),
  });

  const alloc = allocFor === allocKey && !allocMut.isPending ? allocMut.data : null;
  const { fmtMoneyM, unitM } = moneyIn(alloc?.currency);
  const diffMoney = moneyIn(diffMut.data?.currency).fmtMoneyM;
  const backtest = btFor === btKey && !btMut.isPending ? btMut.data : null;
  // The stress run states every amount in the book's currency and says which one.
  const stressCcy: string = reverseMut.data?.currency ?? 'USD';
  const stressSign = stressCcy === 'USD' ? '$' : `${stressCcy} `;

  return (
    <>
      <div className="card">
        <div className="card-title">
          <span>Retro market: rate on line vs loss on line</span>
        </div>
        <p className="deal-sub" style={{ marginTop: 0 }}>
          Catastrophe XL. Loss on line is expected loss divided by limit. Inwards retro layers that already have an
          unadjusted model loss on line and a quoted rate are plotted on the same axes. The optimizer can price a
          suggested buy off this curve. The chart is saved on this book, so another computer shows the same line.
        </p>
        {(curvesQ.error || pointsQ.error || saveError) && (
          <div className="error-banner">
            {String((curvesQ.error as Error | null)?.message ?? (pointsQ.error as Error | null)?.message ?? saveError)}
          </div>
        )}
        {curves?.outOfDate && (
          <p className="deal-sub" role="status">
            This saved retro curve is out of date. It is not the current market. Saving the chart again marks the new curve current.
          </p>
        )}
        {curves ? (
          <div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 6 }}>
              <button
                type="button"
                className="btn"
                disabled={retroPoints.length < 2}
                onClick={() => {
                  const fitted = fitCatastropheCurve(
                    retroPoints.map((point) => ({ lolPct: point.unadjustedLolPct, rolPct: point.quotedRolPct })),
                  );
                  if (fitted.length >= 2) updateCurves({ ...curves, occurrence: fitted });
                }}
              >
                Fit curve to points
              </button>
            </div>
            <RetroMarketCurveChart
              title="Catastrophe XL"
              points={curves.occurrence}
              scatter={retroPoints}
              onChange={(occurrence) => updateCurves({ ...curves, occurrence })}
            />
            {pointsQ.isSuccess && retroPoints.length === 0 && (
              <p className="deal-sub">No inwards retro layers priced yet.</p>
            )}
          </div>
        ) : (
          curvesQ.isPending && <p className="deal-sub">Loading the chart saved on this book.</p>
        )}
      </div>

      <div className="card">
        <div className="card-title">
          <span>Retro Allocation & Fund Waterfall</span>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <select
              value={allocMethod}
              onChange={(e) => setAllocMethod(e.target.value)}
              title="Method for allocating retro cost & recovery back to individual inwards layers."
            >
              <option value="TAIL_RELIEF_COTVAR">Tail Relief (Co-TVaR)</option>
              <option value="EXPECTED_RECOVERY">Expected Recovery Share</option>
              <option value="HYBRID_RECOVERY_TAIL">Hybrid (70% Tail / 30% Rec)</option>
            </select>
            <select
              aria-label="Retro ILW region-peril"
              value={retroRp}
              onChange={(e) => setRetroRp(e.target.value)}
              title="Industry-index region-peril for the indicative retro ILW waterfall."
            >
              {['US-FL-WS', 'US-TX-WS', 'US-SE-WS', 'US-NE-WT', 'US-MW-CS', 'US-CA-EQ', 'US-CA-WF', 'EU-DE-WS', 'JP-KANTO-EQ'].map((rp) => (
                <option key={rp} value={rp}>{rp}</option>
              ))}
            </select>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }} title="Industry loss trigger in $B.">
              Trigger ($B)
              <input type="number" value={retroTriggerBn} onChange={(e) => setRetroTriggerBn(Number(e.target.value))} style={{ width: 58, marginLeft: 4 }} />
            </label>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }} title={`Retro ILW limit in ${unitM}.`}>
              Limit ({unitM})
              <input type="number" value={retroLimit} onChange={(e) => setRetroLimit(Number(e.target.value))} style={{ width: 60, marginLeft: 4 }} />
            </label>
            <button className="btn" onClick={() => allocMut.mutate()}>
              Compute Gross vs Net
            </button>
          </div>
        </div>
        {(allocMut.error || createBranchMut.error || diffMut.error || btMut.error || reverseMut.error) && (
          <div className="error-banner">
            {String(
              ((allocMut.error ?? createBranchMut.error ?? diffMut.error ?? btMut.error ?? reverseMut.error) as Error).message,
            )}
          </div>
        )}
        {alloc && (
          <>
            {alloc.lossDataIncomplete && (
              <p className="deal-sub" role="status">
                A deal in this book has no loss file. Its expected loss is unknown, not zero.
              </p>
            )}
            <div className="grid-kpi">
              <div className="kpi" title="Expected Return on Fund Capital before outwards retrocession costs and recoveries.">
                <div className="kpi-label">Gross Mean ROC</div>
                <div className="kpi-val">{fmtPct(alloc.waterfall.grossMeanRocPct, 2)}</div>
              </div>
              <div className="kpi" title="Expected Return on Fund Capital after outwards retrocession premiums and recoveries.">
                <div className="kpi-label">Net Mean ROC</div>
                <div className="kpi-val">{fmtPct(alloc.waterfall.netMeanRocPct, 2)}</div>
              </div>
              <div className="kpi" title="Effective investor IRR accounting for expected trapped collateral drag.">
                <div className="kpi-label">Net Effective IRR</div>
                <div className="kpi-val" style={{ color: 'var(--accent)' }}>{fmtPct(alloc.waterfall.netEffectiveIrrPct, 2)}</div>
              </div>
              <div className="kpi" title="Expected collateral locked beyond expiry due to loss development buffers.">
                <div className="kpi-label">Exp Trapped Collat</div>
                <div className="kpi-val">{fmtMoneyM(alloc.waterfall.expectedTrappedCollateral, 2)}</div>
              </div>
              <div className="kpi" title="Portfolio 1-in-250 AEP Tail Value at Risk before and after the retro hedge.">
                <div className="kpi-label">Gross → Net TVaR 250</div>
                <div className="kpi-val" style={{ color: 'var(--positive)' }}>
                  {fmtMoneyM(alloc.waterfall.grossTvar250, 1)} → {fmtMoneyM(alloc.waterfall.netTvar250, 1)}
                </div>
              </div>
              <div className="kpi" title="Numerical conservation check verifying allocated layer retro costs sum exactly to total retro premium.">
                <div className="kpi-label">Retro profit after fees and retro cost</div>
                <div className="kpi-val">{fmtMoneyM(alloc.waterfall.expectedNetProfit, 2)}</div>
              </div>
              <div className="kpi" title="Numerical conservation check verifying allocated layer retro costs sum exactly to total retro premium.">
                <div className="kpi-label">Retro Conservation Err</div>
                <div className="kpi-val">{alloc.retroCostConservationError.toExponential(1)}</div>
              </div>
            </div>
            <ProfitBuildUp build={alloc.waterfall.profitBuildUp} currency={alloc.currency} />
            <div className="table-wrap"><table className="dense-table">
              <thead>
                <tr>
                  <SortableTh column="cedent" sort={allocSort} onSort={onAllocSort}>Cedent</SortableTh>
                  <SortableTh column="layer" sort={allocSort} onSort={onAllocSort}>Layer</SortableTh>
                  <SortableTh column="gross" sort={allocSort} onSort={onAllocSort} className="num" title="Gross co-TVaR">Gross</SortableTh>
                  <SortableTh column="gmroc" sort={allocSort} onSort={onAllocSort} className="num" title="Gross marginal return on capital">GmROC</SortableTh>
                  <SortableTh column="cost" sort={allocSort} onSort={onAllocSort} className="num" title="Allocated retro cost">Cost</SortableTh>
                  <SortableTh column="rec" sort={allocSort} onSort={onAllocSort} className="num" title="Allocated retro recovery">Rec</SortableTh>
                  <SortableTh column="relief" sort={allocSort} onSort={onAllocSort} className="num" title="TVaR relief">Relief</SortableTh>
                  <SortableTh column="net" sort={allocSort} onSort={onAllocSort} className="num" title="Net co-TVaR">Net</SortableTh>
                  <SortableTh column="nmroc" sort={allocSort} onSort={onAllocSort} className="num" title="Net marginal return on capital">NmROC</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy(alloc.layers, allocSort, (l: any, column) => {
                  switch (column) {
                    case 'cedent':
                      return l.cedentName;
                    case 'layer':
                      return l.layerName;
                    case 'gross':
                      return l.grossCotvar250;
                    case 'gmroc':
                      return l.grossMrocPct;
                    case 'cost':
                      return l.allocatedRetroCost;
                    case 'rec':
                      return l.allocatedRetroRecovery;
                    case 'relief':
                      return l.retroTvarRelief;
                    case 'net':
                      return l.netCotvar250;
                    case 'nmroc':
                      return l.netMrocPct;
                    default:
                      return null;
                  }
                }).map((l: any) => (
                  <tr key={`${l.programmeId}-${l.layerId}`}>
                    <td>{l.cedentName}</td>
                    <td>{l.layerName}</td>
                    <td className="num">{fmtMoneyM(l.grossCotvar250, 2)}</td>
                    <td className="num">{fmtPct(l.grossMrocPct, 1)}</td>
                    <td className="num">{fmtMoneyM(l.allocatedRetroCost, 2)}</td>
                    <td className="num">{fmtMoneyM(l.allocatedRetroRecovery, 2)}</td>
                    <td className="num" style={{ color: 'var(--positive)' }}>{fmtMoneyM(l.retroTvarRelief, 2)}</td>
                    <td className="num">{fmtMoneyM(l.netCotvar250, 2)}</td>
                    <td className="num" style={{ color: 'var(--accent)', fontWeight: 600 }}>{fmtPct(l.netMrocPct, 1)}</td>
                  </tr>
                ))}
                {alloc.recoveryAboveLayerLosses?.expectedRecovery > 0 ? (
                  <tr>
                    <td></td>
                    <td>Recovery above layer losses</td>
                    <td className="num" title={alloc.recoveryAboveLayerLosses.cotvarNote}>—</td>
                    <td className="num">—</td>
                    <td className="num">—</td>
                    <td className="num">{fmtMoneyM(alloc.recoveryAboveLayerLosses.expectedRecovery, 2)}</td>
                    <td className="num" title={alloc.recoveryAboveLayerLosses.cotvarNote}>—</td>
                    <td className="num" title={alloc.recoveryAboveLayerLosses.cotvarNote}>—</td>
                    <td className="num">—</td>
                  </tr>
                ) : null}
              </tbody>
            </table></div>
            {alloc.recoveryAboveLayerLosses?.expectedRecovery > 0 ? (
              <p style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 8 }}>
                Recovery above layer losses is overlay recovery that no assumed layer absorbs, because the cover pays
                more than those layers lose. It is not a layer. Co-TVaR is blank, and the layer figures and the net book
                total are unchanged.
              </p>
            ) : null}
          </>
        )}
      </div>

      <div className="grid-2">
        <div className="card">
          <div className="card-title">
            <span>Portfolio Branches & Backtest · 1990–2025</span>
          </div>
          <div style={{ display: 'flex', gap: 8, marginBottom: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            <input
              value={branchName}
              autoComplete="off"
              placeholder="Branch name"
              onChange={(e) => setBranchName(e.target.value)}
              style={{ width: 150 }}
            />
            <select
              aria-label="Branch target programme"
              value={activeBranchProgId}
              onChange={(e) => setBranchProgId(e.target.value)}
              style={{ maxWidth: 200 }}
              title="Select any programme in the book to override its signed line in a what-if branch."
            >
              {(programmesQ.data ?? []).map((p) => (
                <option key={p.programmeId} value={p.programmeId}>
                  {p.cedentName} — {p.programmeName}
                </option>
              ))}
            </select>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }} title="What-if signed share (%) for the selected programme.">
              Share (%)
              <input
                type="number"
                step="5"
                value={Number((branchShare * 100).toFixed(1))}
                onChange={(e) => setBranchShare(Number(e.target.value) / 100)}
                style={{ width: 62, marginLeft: 4 }}
              />
            </label>
            <button className="btn" disabled={!branchName.trim() || createBranchMut.isPending} onClick={() => createBranchMut.mutate()}>
              Branch, Diff & Backtest
            </button>
            <button className="btn" disabled={btMut.isPending} onClick={() => btMut.mutate(undefined)}>
              {btMut.isPending ? 'Running backtest…' : 'Run backtest'}
            </button>
          </div>
          {diffMut.data && (
            <div style={{ padding: 8, background: 'var(--surface-sunken)', borderRadius: 6, marginBottom: 8, fontSize: 12 }}>
              <strong>Branch Diff ({diffMut.data.branchName}):</strong> Mean ROC {fmtPct(diffMut.data.baselineMeanRocPct, 2)} →{' '}
              {fmtPct(diffMut.data.branchMeanRocPct, 2)} ({fmtPct(diffMut.data.deltaMeanRocPct, 2, { signed: true })}) | TVaR 250{' '}
              {diffMoney(diffMut.data.baselineTvar250, 1)} → {diffMoney(diffMut.data.branchTvar250, 1)} (
              {diffMoney(diffMut.data.deltaTvar250, 1, { signed: true })})
            </div>
          )}
          {backtest && (
            <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
              Historical Backtest (1990–2025 Trended As-Is): Baseline Avg ROC{' '}
              <strong style={{ color: 'var(--text)' }}>{backtest.baselineAvgRocPct}%</strong>
              {backtest.branchAvgRocPct != null && (
                <>
                  {' '}
                  | Branch Avg ROC <strong style={{ color: 'var(--accent)' }}>{backtest.branchAvgRocPct}%</strong>
                </>
              )}{' '}
              | Worst Year: <strong>{backtest.worstYearBaseline}</strong> ({backtest.worstYearRocPct}%)
            </div>
          )}
          <div style={{ marginTop: 8, fontSize: 11, color: 'var(--text-muted)' }}>
            Saved branches ({branchesQ.data?.length ?? 0}):{' '}
            {(branchesQ.data ?? []).length === 0 ? (
              <span>None yet.</span>
            ) : (
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 6 }}>
                {(branchesQ.data ?? []).slice(0, 8).map((br: any) => (
                  <button
                    key={br.branchId}
                    type="button"
                    className="btn btn-ghost"
                    style={{ fontSize: 10.5, padding: '2px 8px' }}
                    title="Click to run Diff & Historical Backtest on this saved branch."
                    onClick={() => {
                      diffMut.mutate(br.branchId);
                      btMut.mutate(br.branchId);
                    }}
                  >
                    {br.name}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="card">
          <div className="card-title">
            <span>Reverse Stress Testing</span>
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
            <select
              aria-label="Reverse stress seed region-peril"
              value={stressRp}
              onChange={(e) => setStressRp(e.target.value)}
              title="Region-peril event to scale up until the fund breaches the target ROC."
            >
              {['US-FL-WS', 'US-TX-WS', 'US-SE-WS', 'US-NE-WT', 'US-CA-EQ', 'US-CA-WF', 'US-MW-CS', 'EU-DE-WS', 'JP-KANTO-EQ'].map((rp) => (
                <option key={rp} value={rp}>{rp}</option>
              ))}
            </select>
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }} title="Target fund Return on Capital (%) threshold to breach.">
              Target Breach ROC (%)
              <input type="number" step="5" value={targetRoc} onChange={(e) => setTargetRoc(Number(e.target.value))} style={{ width: 70, marginLeft: 4 }} />
            </label>
            <button className="btn" onClick={() => reverseMut.mutate()}>
              Forge Minimum Breaching Scenario
            </button>
          </div>
          {reverseMut.data && (
            <div style={{ padding: 10, background: 'var(--surface-sunken)', borderRadius: 6, fontSize: 12, marginBottom: 8 }}>
              <div>
                <span className="badge">{reverseMut.data.scenario.provenanceTag}</span>{' '}
                <strong>{reverseMut.data.scenario.name}</strong>
              </div>
              <div style={{ marginTop: 6, color: 'var(--accent-soft)' }}>
                Required {stressRp} Ground-Up Loss: <strong>{stressSign}{reverseMut.data.requiredGroundUpM.toFixed(2)}m</strong> (×
                {reverseMut.data.requiredMultiplier}) → Fund Loss {stressSign}{reverseMut.data.resultingPortfolioLossM.toFixed(2)}m →
                ROC <strong>{reverseMut.data.resultingRocPct}%</strong>
              </div>
            </div>
          )}
          {(scenariosQ.data?.length ?? 0) > 0 && (
            <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Saved scenarios ({scenariosQ.data?.length}):{' '}
              {(scenariosQ.data ?? []).slice(0, 5).map((s: any) => s.name).join(' · ')}
            </div>
          )}
        </div>
      </div>
    </>
  );
}
