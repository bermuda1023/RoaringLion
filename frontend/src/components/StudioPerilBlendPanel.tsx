import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';
import { api, fetchJson, postJson } from '../api/client';
import type { GraphSpec, NodeViewMetrics, ProgrammeDeal } from '../types/contracts';
import { fmtMoneyM, fmtNum, fmtPct } from '../utils/format';
import { LAYER_NODE_TYPES } from '../utils/nodeLabels';
import {
  evalPerilModelOnLayer,
  loadProgrammePerilModels,
  saveProgrammePerilModels,
  type FittedPerilModel,
} from '../utils/paretoMath';

interface LayerPerilCatElRow {
  layerId: string;
  totalCatEl100M: number;
  byPeril: Record<string, number>;
}

function numParam(v: unknown): number {
  const n = Number(v);
  return Number.isFinite(n) ? n : 0;
}

export function StudioPerilBlendPanel({
  programme,
  draftGraph,
  adjById,
}: {
  programme: ProgrammeDeal;
  draftGraph: GraphSpec;
  adjById: Record<string, NodeViewMetrics>;
}) {
  const qc = useQueryClient();
  const programmeId = programme.programmeId;

  const modelsQ = useQuery({
    queryKey: ['programmePerilModels', programmeId],
    queryFn: () => loadProgrammePerilModels(programmeId),
    staleTime: 30_000,
  });

  const perilCatElQ = useQuery({
    queryKey: ['layerPerilCatEl', programmeId],
    queryFn: async () => {
      try {
        const res = await fetchJson<LayerPerilCatElRow[]>(
          `/api/programmes/${encodeURIComponent(programmeId)}/layer-peril-el`,
        );
        return Array.isArray(res) ? res : [];
      } catch {
        return [];
      }
    },
    staleTime: 30_000,
  });

  const perilCatByLayer = useMemo(
    () => new Map((perilCatElQ.data ?? []).map((r) => [r.layerId, r])),
    [perilCatElQ.data],
  );

  const savedModels = modelsQ.data ?? [];

  const availablePerils = useMemo(() => {
    const set = new Set<string>();
    for (const rp of programme.regionPerils ?? []) {
      const p = rp.split('-').pop()?.toUpperCase();
      if (p) set.add(p);
    }
    for (const m of savedModels) {
      if (m.peril) set.add(m.peril.toUpperCase());
    }
    return [...set];
  }, [programme.regionPerils, savedModels]);

  const [selectedPeril, setSelectedPeril] = useState<string>('');
  const [weights, setWeights] = useState<Record<string, { cat: number; burn: number; pareto: number }>>({});
  const [saveMsg, setSaveMsg] = useState<string | null>(null);

  useEffect(() => {
    if (availablePerils.length > 0 && (!selectedPeril || !availablePerils.includes(selectedPeril))) {
      setSelectedPeril(savedModels[0]?.peril ?? availablePerils[0]);
    }
  }, [availablePerils, selectedPeril, savedModels]);

  useEffect(() => {
    const next: Record<string, { cat: number; burn: number; pareto: number }> = {};
    for (const p of availablePerils) {
      const m = savedModels.find((x) => x.peril === p);
      next[p] = {
        cat: m?.catWeightPct ?? 100,
        burn: m?.burnWeightPct ?? 0,
        pareto: m?.paretoWeightPct ?? 0,
      };
    }
    setWeights(next);
    setSaveMsg(null);
  }, [programmeId, modelsQ.data, availablePerils.join(',')]);

  const saveWeightsMut = useMutation({
    mutationFn: (nextWeights: Record<string, { cat: number; burn: number; pareto: number }>) => {
      const updated: FittedPerilModel[] = savedModels.map((m) => {
        const w = nextWeights[m.peril] ?? { cat: 100, burn: 0, pareto: 0 };
        return { ...m, catWeightPct: w.cat, burnWeightPct: w.burn, paretoWeightPct: w.pareto };
      });
      return saveProgrammePerilModels(programmeId, updated);
    },
    onSuccess: (res) => {
      qc.setQueryData(['programmePerilModels', programmeId], res);
      setSaveMsg('Per-peril EL blend weights saved (100% basis).');
    },
  });

  const skewAdjustedMut = useMutation({
    mutationFn: async () => {
      if (!activeModel) throw new Error('Save a peril parametrization in Burn & Claims first');
      const expWeightPct = Math.max(0, Math.min(100, Math.round(((activeW.burn + activeW.pareto) / wSum) * 100)));
      // Build target RP curve from the saved parametrization
      const u = Math.max(0.1, activeModel.thresholdM);
      const lam = Math.max(1e-6, activeModel.annualFrequencyLambda);
      const targetRpCurve = [2, 5, 10, 25, 50, 100, 250].map((rp) => {
        const ts = -Math.log(1 - 1 / rp) / lam;
        let sev = u;
        if (ts < 1) {
          if (activeModel.modelFamily === 'PARETO' && activeModel.alpha) {
            sev = u * Math.max(ts, 1e-9) ** (-1 / activeModel.alpha);
          } else if (activeModel.modelFamily === 'GPD' && activeModel.xi != null && activeModel.sigma != null) {
            sev = Math.abs(activeModel.xi) < 1e-6
              ? u - activeModel.sigma * Math.log(Math.max(ts, 1e-9))
              : u + (activeModel.sigma / activeModel.xi) * (Math.max(ts, 1e-9) ** -activeModel.xi - 1);
          } else {
            sev = u * (1 + Math.log(rp));
          }
        }
        if (activeModel.tailCapM != null) sev = Math.min(sev, activeModel.tailCapM);
        return { returnPeriod: rp, targetLoss: Number(sev.toFixed(3)) };
      });

      try {
        await postJson(`/api/programmes/${encodeURIComponent(programmeId)}/calibrate-uplift`, {
          programmeId,
          peril: selectedPeril,
          targetRpCurve,
          blendWeightPct: expWeightPct > 0 ? expWeightPct : 50,
          applyToUpliftSet: true,
        });
        return { mode: 'piecewise' as const, weight: expWeightPct > 0 ? expWeightPct : 50 };
      } catch (err) {
        const msg = String((err as Error)?.message ?? '');
        if (!/not found|404/i.test(msg)) throw err;
        // Fallback to live PUT /api/programmes/{id}/uplifts using calibrated flat severity ratio
        let sumCat = 0;
        let sumBlend = 0;
        for (const node of graphLayers) {
          const p = node.params ?? {};
          const att = numParam(p.occAttachment ?? p.aggAttachment ?? p.trigger ?? 0);
          const lim = numParam(p.occLimit ?? p.aggLimit ?? p.limit ?? 0);
          const reinst = p.reinstatements != null && p.reinstatements !== '' ? Number(p.reinstatements) : null;
          const catRow = perilCatByLayer.get(node.nodeId);
          const catEl = catRow
            ? (selectedPeril && selectedPeril !== 'ALL' ? (catRow.byPeril[selectedPeril] ?? 0) : catRow.totalCatEl100M)
            : adjById[node.nodeId]
              ? adjById[node.nodeId].el / (numParam(p.placedShare) > 1e-6 ? numParam(p.placedShare) : 1)
              : 0;
          const ev = evalPerilModelOnLayer(activeModel, att, lim, reinst);
          const bEl = (activeW.cat * catEl + activeW.burn * ev.histBurnEl100 + activeW.pareto * ev.paretoEl100) / wSum;
          sumCat += catEl;
          sumBlend += bEl;
        }
        const ratio = sumCat > 1e-6 ? Math.max(0.2, Math.min(5.0, sumBlend / sumCat)) : 1.0;
        const matchedRps = (programme.regionPerils ?? []).filter(
          (rp) => selectedPeril === 'ALL' || rp.toUpperCase().endsWith(`-${selectedPeril}`),
        );
        const targetRps = matchedRps.length > 0 ? matchedRps : ['ALL'];
        const existingRules = (programme.upliftSet?.rules ?? []).filter(
          (r) => !targetRps.includes(r.regionPerilKey),
        );
        const nextRules = [
          ...existingRules,
          ...targetRps.map((rpKey) => ({
            regionPerilKey: rpKey,
            growthFactor: Number(ratio.toFixed(3)),
            itvLoad: 1.0,
            leLoad: 1.0,
            flatSeverityFactor: Number(ratio.toFixed(3)),
            curvePoints: [],
            additiveLoad: 0.0,
          })),
        ];
        await api.updateUplifts(programmeId, nextRules);
        return { mode: 'flat' as const, factor: Number(ratio.toFixed(3)) };
      }
    },
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ['programmes'] });
      qc.invalidateQueries({ queryKey: ['dagEval'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      setSaveMsg(
        res.mode === 'piecewise'
          ? `Applied ${res.weight}% ${selectedPeril} piecewise severity curve to Adjusted View UpliftSet — DAG, rollups & Optimizer updated.`
          : `Applied ${res.factor}× ${selectedPeril} calibrated severity factor to Adjusted View UpliftSet — DAG, rollups & Optimizer updated.`,
      );
    },
  });

  const activeModel = savedModels.find((m) => m.peril === selectedPeril) ?? null;
  const activeW = weights[selectedPeril] ?? { cat: 100, burn: 0, pareto: 0 };
  const wSum = Math.max(1, activeW.cat + activeW.burn + activeW.pareto);

  const graphLayers = useMemo(
    () =>
      draftGraph.nodes.filter(
        (n) => LAYER_NODE_TYPES.includes(n.nodeType) && n.nodeType !== 'CASCADING_TOWER',
      ),
    [draftGraph.nodes],
  );

  if (graphLayers.length === 0) return null;

  return (
    <div className="panel" data-testid="studio-peril-blend-panel" style={{ marginTop: 12 }}>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: 10,
          flexWrap: 'wrap',
          marginBottom: 8,
        }}
      >
        <div>
          <div className="panel-title" style={{ marginBottom: 2 }}>
            Per-Peril Experience &amp; Cat Model Blending (100% Basis · Default 100% Cat Model)
          </div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Saved Burn &amp; Pareto/GPD parametrizations flow live through your current layer attachments &amp; limits in the graph.
          </div>
        </div>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
          {availablePerils.map((p) => {
            const hasFit = savedModels.some((m) => m.peril === p);
            return (
              <button
                key={p}
                type="button"
                className={`tab ${selectedPeril === p ? 'active' : ''}`}
                onClick={() => {
                  setSelectedPeril(p);
                  setSaveMsg(null);
                }}
              >
                {p}
                {hasFit ? ' · Fitted' : ' · 100% Cat'}
              </button>
            );
          })}
        </div>
      </div>

      {activeModel ? (
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: 12,
            padding: '8px 10px',
            borderRadius: 6,
            background: 'var(--surface-2)',
            border: '1px solid var(--surface-3)',
            marginBottom: 10,
            fontSize: 11,
          }}
        >
          <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center' }}>
            <span className="badge">{activeModel.peril} · {activeModel.modelFamily}</span>
            <span>u = <b>{fmtMoneyM(activeModel.thresholdM, 1)}</b></span>
            <span>λ = <b>{fmtNum(activeModel.annualFrequencyLambda, 3)}/yr</b></span>
            {activeModel.alpha != null && <span>α = <b>{fmtNum(activeModel.alpha, 3)}</b></span>}
            {activeModel.xi != null && <span>ξ = <b>{fmtNum(activeModel.xi, 3)}</b></span>}
            {activeModel.sigma != null && <span>σ = <b>{fmtNum(activeModel.sigma, 3)}</b></span>}
            {activeModel.mu != null && <span>μ = <b>{fmtNum(activeModel.mu, 3)}</b></span>}
          </div>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
              Cat %
              <input
                type="number"
                min={0}
                max={100}
                step={5}
                value={activeW.cat}
                onChange={(e) => {
                  const n = Math.max(0, Math.min(100, Number(e.target.value) || 0));
                  setWeights((prev) => ({ ...prev, [selectedPeril]: { ...activeW, cat: n } }));
                  setSaveMsg(null);
                }}
                style={{ width: 54, textAlign: 'right', fontSize: 11 }}
              />
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
              Burn %
              <input
                type="number"
                min={0}
                max={100}
                step={5}
                value={activeW.burn}
                onChange={(e) => {
                  const n = Math.max(0, Math.min(100, Number(e.target.value) || 0));
                  setWeights((prev) => ({ ...prev, [selectedPeril]: { ...activeW, burn: n } }));
                  setSaveMsg(null);
                }}
                style={{ width: 54, textAlign: 'right', fontSize: 11 }}
              />
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
              {activeModel.modelFamily} %
              <input
                type="number"
                min={0}
                max={100}
                step={5}
                value={activeW.pareto}
                onChange={(e) => {
                  const n = Math.max(0, Math.min(100, Number(e.target.value) || 0));
                  setWeights((prev) => ({ ...prev, [selectedPeril]: { ...activeW, pareto: n } }));
                  setSaveMsg(null);
                }}
                style={{ width: 54, textAlign: 'right', fontSize: 11 }}
              />
            </label>
            <button
              type="button"
              className="btn"
              style={{ fontSize: 11, padding: '4px 10px' }}
              disabled={saveWeightsMut.isPending}
              onClick={() => saveWeightsMut.mutate(weights)}
            >
              {saveWeightsMut.isPending ? 'Saving…' : 'Save Blend'}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              style={{ fontSize: 11, padding: '4px 8px' }}
              title="Skew this programme's Adjusted View (UpliftSet) toward the current blended experience curve so correlated rollups & Optimizer reflect it."
              disabled={skewAdjustedMut.isPending}
              onClick={() => skewAdjustedMut.mutate()}
            >
              {skewAdjustedMut.isPending ? 'Applying…' : 'Skew Adjusted View'}
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              style={{ fontSize: 11, padding: '4px 8px' }}
              disabled={saveWeightsMut.isPending}
              onClick={() => {
                const next = { ...weights, [selectedPeril]: { cat: 100, burn: 0, pareto: 0 } };
                setWeights(next);
                saveWeightsMut.mutate(next);
              }}
            >
              100% Cat
            </button>
          </div>
        </div>
      ) : (
        <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 8 }}>
          No Burn/Pareto parametrization saved for <b>{selectedPeril || 'this peril'}</b> yet — defaulted to <b>100% Cat Model</b>. Fit and save a curve in <b>Burn &amp; Claims</b> to flow it live through your layers here.
        </div>
      )}

      {saveMsg && <div className="success-banner" style={{ marginBottom: 8 }}>{saveMsg}</div>}
      {skewAdjustedMut.isError && <div className="error-banner" style={{ marginBottom: 8 }}>{String((skewAdjustedMut.error as Error).message)}</div>}

      {activeModel && (
      <div className="table-wrap">
        <table className="dense-table">
          <thead>
            <tr>
              <th>Live Graph Layer (100% Basis)</th>
              <th className="num">Live Limit xs Att</th>
              <th className="num">Cat Model EL ({selectedPeril}, 100%)</th>
              <th className="num">Live Hist Burn ({selectedPeril}, 100%)</th>
              <th className="num">Live {activeModel?.modelFamily ?? 'Pareto'} ({selectedPeril}, 100%)</th>
              <th className="num">Blended EL ({selectedPeril}, 100%)</th>
              <th className="num">Blended LR</th>
            </tr>
          </thead>
          <tbody>
            {graphLayers.map((node) => {
              const p = node.params ?? {};
              const att = numParam(p.occAttachment ?? p.aggAttachment ?? p.trigger ?? 0);
              const lim = numParam(p.occLimit ?? p.aggLimit ?? p.limit ?? 0);
              const reinst = p.reinstatements != null && p.reinstatements !== '' ? Number(p.reinstatements) : null;
              const dep = numParam(p.depositPremium ?? 0);

              const catRow = perilCatByLayer.get(node.nodeId);
              let catEl100: number | null = null;
              if (catRow) {
                catEl100 = selectedPeril && selectedPeril !== 'ALL' ? (catRow.byPeril[selectedPeril] ?? 0) : catRow.totalCatEl100M;
              } else if (adjById[node.nodeId]) {
                const share = numParam(p.placedShare) > 1e-6 ? numParam(p.placedShare) : 1;
                catEl100 = Number((adjById[node.nodeId].el / share).toFixed(4));
              }

              const liveEval = activeModel ? evalPerilModelOnLayer(activeModel, att, lim, reinst) : null;
              const blendedEl = liveEval
                ? (activeW.cat * (catEl100 ?? 0) + activeW.burn * liveEval.histBurnEl100 + activeW.pareto * liveEval.paretoEl100) / wSum
                : (catEl100 ?? 0);
              const blendedLrPct = dep > 1e-6 ? (blendedEl / dep) * 100 : null;

              return (
                <tr key={node.nodeId}>
                  <td>
                    <span className="mono" style={{ marginRight: 5, color: 'var(--text-muted)' }}>
                      {String(p.layerCode ?? '')}
                    </span>
                    {String(p.labelName || node.label).split(' — ')[0]}
                  </td>
                  <td className="num">{fmtMoneyM(lim, 1)} xs {fmtMoneyM(att, 1)}</td>
                  <td className="num">{catEl100 != null ? fmtMoneyM(catEl100, 3) : '—'}</td>
                  <td className="num">{liveEval ? fmtMoneyM(liveEval.histBurnEl100, 3) : '—'}</td>
                  <td className="num">{liveEval ? fmtMoneyM(liveEval.paretoEl100, 3) : '—'}</td>
                  <td className="num" style={{ fontWeight: 600, color: 'var(--accent)' }}>
                    {fmtMoneyM(blendedEl, 3)}
                  </td>
                  <td className="num" style={{ fontWeight: 600 }}>
                    {blendedLrPct != null ? fmtPct(blendedLrPct, 1) : '—'}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      )}
    </div>
  );
}
