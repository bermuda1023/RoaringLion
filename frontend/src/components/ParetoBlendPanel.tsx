import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { fetchJson, postJson } from '../api/client';
import { fmtMoneyM, fmtNum, fmtPct } from '../utils/format';

export type CurveFamily = 'PARETO' | 'GPD' | 'LOGNORMAL';

export interface ParetoRpPoint {
  returnPeriod: number;
  severityM: number;
}

export interface ParetoLayerResult {
  layerId: string;
  layerCode: string;
  label: string;
  attachment: number;
  limit: number;
  modeledElM: number | null;
  histBurnElM: number | null;
  paretoElM: number;
  paretoLrPct: number | null;
}

export interface ParetoFitResponse {
  programmeId: string;
  modelFamily: CurveFamily;
  thresholdM: number;
  nExceedances: number;
  numYears: number;
  annualFrequencyLambda: number;
  alpha: number | null;
  xi: number | null;
  sigma: number | null;
  mu: number | null;
  ksStat: number;
  returnPeriodCurve: ParetoRpPoint[];
  layers: ParetoLayerResult[];
  note: string;
}

export interface LayerElBlendItem {
  layerId: string;
  catModelWeight: number;
  histBurnWeight: number;
  paretoWeight: number;
  histBurnElM: number | null;
  paretoElM: number | null;
  paretoModel: string | null;
}

interface ContractLayerBrief {
  nodeId: string;
  layerCode?: string;
  label: string;
  attachment?: number | null;
  limit?: number | null;
  depositPremium?: number;
  expectedLoss?: number | null;
}

export function ParetoBlendPanel({
  programmeId,
  trendedLosses,
  numYears,
  histBurnElByLayer,
}: {
  programmeId: string;
  trendedLosses: number[];
  numYears: number;
  histBurnElByLayer?: Record<string, number>;
}) {
  const qc = useQueryClient();
  const [family, setFamily] = useState<CurveFamily>('PARETO');
  const [thresholdStr, setThresholdStr] = useState('');
  const [tailCapStr, setTailCapStr] = useState('');
  const [fitResult, setFitResult] = useState<ParetoFitResponse | null>(null);
  const [weights, setWeights] = useState<Record<string, { cat: number; hist: number; pareto: number }>>({});
  const [saveMsg, setSaveMsg] = useState<string | null>(null);

  const layersQ = useQuery({
    queryKey: ['contractLayers', programmeId],
    queryFn: () => fetchJson<ContractLayerBrief[]>(`/api/contracts/${encodeURIComponent(programmeId)}/layers`),
    staleTime: 30_000,
  });
  const layers = Array.isArray(layersQ.data) ? layersQ.data : [];

  const blendsQ = useQuery({
    queryKey: ['layerElBlends', programmeId],
    queryFn: () => fetchJson<LayerElBlendItem[]>(`/api/programmes/${encodeURIComponent(programmeId)}/el-blends`),
    staleTime: 30_000,
  });

  useEffect(() => {
    const saved = Array.isArray(blendsQ.data) ? blendsQ.data : [];
    const next: Record<string, { cat: number; hist: number; pareto: number }> = {};
    for (const b of saved) {
      next[b.layerId] = {
        cat: Math.round(b.catModelWeight * 100),
        hist: Math.round(b.histBurnWeight * 100),
        pareto: Math.round(b.paretoWeight * 100),
      };
    }
    setWeights(next);
  }, [blendsQ.data, programmeId]);

  const fitMut = useMutation({
    mutationFn: () => {
      const parsedThr = thresholdStr.trim() === '' ? null : Number(thresholdStr);
      const parsedCap = tailCapStr.trim() === '' ? null : Number(tailCapStr);
      return postJson<ParetoFitResponse>('/api/burn-cost/fit-pareto', {
        programmeId,
        trendedLosses,
        numYears: Math.max(1, numYears),
        thresholdM: parsedThr != null && Number.isFinite(parsedThr) && parsedThr > 0 ? parsedThr : null,
        modelFamily: family,
        tailCapM: parsedCap != null && Number.isFinite(parsedCap) && parsedCap > 0 ? parsedCap : null,
        layers: layers.map((l) => ({
          layerId: l.nodeId,
          layerCode: l.layerCode ?? '',
          label: l.label,
          attachment: l.attachment ?? 0,
          limit: l.limit ?? 0,
          depositPremium: l.depositPremium ?? 0,
          modeledEl: l.expectedLoss ?? null,
          histBurnEl: histBurnElByLayer?.[l.nodeId] ?? null,
        })),
      });
    },
    onSuccess: (res) => {
      setFitResult(res);
      setSaveMsg(null);
    },
  });

  const saveBlendsMut = useMutation({
    mutationFn: () => {
      const payload: LayerElBlendItem[] = layers.map((l) => {
        const w = weights[l.nodeId] ?? { cat: 100, hist: 0, pareto: 0 };
        const fitRow = fitResult?.layers.find((r) => r.layerId === l.nodeId);
        return {
          layerId: l.nodeId,
          catModelWeight: w.cat / 100,
          histBurnWeight: w.hist / 100,
          paretoWeight: w.pareto / 100,
          histBurnElM: histBurnElByLayer?.[l.nodeId] ?? fitRow?.histBurnElM ?? null,
          paretoElM: fitRow?.paretoElM ?? null,
          paretoModel: fitResult?.modelFamily ?? null,
        };
      });
      return fetchJson<LayerElBlendItem[]>(`/api/programmes/${encodeURIComponent(programmeId)}/el-blends`, {
        method: 'PUT',
        body: JSON.stringify({ blends: payload }),
      });
    },
    onSuccess: (saved) => {
      qc.setQueryData(['layerElBlends', programmeId], saved);
      setSaveMsg('Per-layer EL blend weights saved (optional — default 100% Cat Model).');
    },
  });

  const getW = (id: string) => weights[id] ?? { cat: 100, hist: 0, pareto: 0 };
  const setW = (id: string, field: 'cat' | 'hist' | 'pareto', raw: string) => {
    const n = Math.max(0, Math.min(100, Number(raw) || 0));
    setSaveMsg(null);
    setWeights((prev) => ({
      ...prev,
      [id]: { ...(prev[id] ?? { cat: 100, hist: 0, pareto: 0 }), [field]: n },
    }));
  };

  return (
    <div className="panel" data-testid="pareto-blend-panel" style={{ marginTop: 14 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
        <div>
          <div className="panel-title" style={{ marginBottom: 2 }}>
            Statistical Curve Fitting (Pareto / GPD / Lognormal) &amp; Optional EL Blending
          </div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Fit a severity tail to trended historical events, run it analytically through the layer structure, and optionally blend with Cat Model EL for Loss Ratios (defaults to 100% Cat Model; portfolio EP/TVaR rollups remain on the 100k YELT).
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <select
            aria-label="Severity curve family"
            value={family}
            onChange={(e) => setFamily(e.target.value as CurveFamily)}
            style={{ fontSize: 12 }}
          >
            <option value="PARETO">Pareto (Type I MLE)</option>
            <option value="GPD">Generalized Pareto (GPD PWM)</option>
            <option value="LOGNORMAL">Lognormal (MLE)</option>
          </select>
          <input
            type="number"
            step="1"
            placeholder="Threshold $M (auto)"
            value={thresholdStr}
            onChange={(e) => setThresholdStr(e.target.value)}
            style={{ width: 135, fontSize: 12 }}
          />
          <input
            type="number"
            step="10"
            placeholder="Tail cap $M (opt)"
            value={tailCapStr}
            onChange={(e) => setTailCapStr(e.target.value)}
            style={{ width: 125, fontSize: 12 }}
          />
          <button
            type="button"
            className="btn"
            onClick={() => fitMut.mutate()}
            disabled={fitMut.isPending || trendedLosses.length === 0}
          >
            {fitMut.isPending ? 'Fitting…' : `Fit ${family} Curve (${trendedLosses.length} events)`}
          </button>
        </div>
      </div>

      {fitMut.isError && <div className="error-banner">{String((fitMut.error as Error).message)}</div>}
      {saveBlendsMut.isError && <div className="error-banner">{String((saveBlendsMut.error as Error).message)}</div>}
      {saveMsg && <div className="success-banner" style={{ marginBottom: 8 }}>{saveMsg}</div>}

      {fitResult && (
        <div style={{ marginBottom: 12 }}>
          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              gap: 14,
              padding: '8px 10px',
              borderRadius: 6,
              background: 'var(--surface-2)',
              border: '1px solid var(--surface-3)',
              fontSize: 11,
              marginBottom: 8,
            }}
          >
            <span>Threshold u: <b>{fmtMoneyM(fitResult.thresholdM, 2)}</b></span>
            <span>Exceedances: <b>{fitResult.nExceedances}</b> ({fitResult.numYears} yrs)</span>
            <span>Annual Freq λ: <b>{fmtNum(fitResult.annualFrequencyLambda, 3)}/yr</b></span>
            {fitResult.alpha != null && <span>Pareto α: <b>{fmtNum(fitResult.alpha, 3)}</b></span>}
            {fitResult.xi != null && <span>GPD ξ: <b>{fmtNum(fitResult.xi, 3)}</b></span>}
            {fitResult.sigma != null && <span>Scale σ: <b>{fmtNum(fitResult.sigma, 3)}</b></span>}
            {fitResult.mu != null && <span>Log-Mean μ: <b>{fmtNum(fitResult.mu, 3)}</b></span>}
            <span>KS Stat: <b>{fmtNum(fitResult.ksStat, 3)}</b></span>
          </div>
          {fitResult.returnPeriodCurve.length > 0 && (
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', fontSize: 11, color: 'var(--text-muted)', marginBottom: 8 }}>
              <strong>Fitted Ground-Up Severity RP Curve:</strong>
              {fitResult.returnPeriodCurve.map((pt) => (
                <span key={pt.returnPeriod}>
                  1-in-{pt.returnPeriod}: <b style={{ color: 'var(--text)' }}>{fmtMoneyM(pt.severityM, 1)}</b>
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {layers.length > 0 && (
        <>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
            <span style={{ fontSize: 11, fontWeight: 600, color: 'var(--accent-soft)' }}>
              Per-Layer EL &amp; Loss Ratio Blend (Optional — Defaults to 100% Cat Model)
            </span>
            <div style={{ display: 'flex', gap: 6 }}>
              <button
                type="button"
                className="btn btn-ghost"
                onClick={() => {
                  const reset: Record<string, { cat: number; hist: number; pareto: number }> = {};
                  layers.forEach((l) => {
                    reset[l.nodeId] = { cat: 100, hist: 0, pareto: 0 };
                  });
                  setWeights(reset);
                }}
              >
                Reset to 100% Cat Model
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => saveBlendsMut.mutate()}
                disabled={saveBlendsMut.isPending}
              >
                {saveBlendsMut.isPending ? 'Saving…' : 'Save EL Blends'}
              </button>
            </div>
          </div>
          <div className="table-wrap">
            <table className="dense-table">
              <thead>
                <tr>
                  <th>Layer</th>
                  <th className="num">100% Prem</th>
                  <th className="num">Cat Model EL</th>
                  <th className="num">Hist Burn EL</th>
                  <th className="num">Pareto/GPD EL</th>
                  <th className="num">Cat %</th>
                  <th className="num">Burn %</th>
                  <th className="num">Pareto %</th>
                  <th className="num">Blended EL</th>
                  <th className="num">Blended LR</th>
                </tr>
              </thead>
              <tbody>
                {layers.map((l) => {
                  const w = getW(l.nodeId);
                  const wSum = Math.max(1, w.cat + w.hist + w.pareto);
                  const fitRow = fitResult?.layers.find((r) => r.layerId === l.nodeId);
                  const catEl = l.expectedLoss ?? 0;
                  const histEl = histBurnElByLayer?.[l.nodeId] ?? fitRow?.histBurnElM ?? 0;
                  const parEl = fitRow?.paretoElM ?? 0;
                  const blendedEl = (w.cat * catEl + w.hist * histEl + w.pareto * parEl) / wSum;
                  const prem = l.depositPremium ?? 0;
                  const blendedLr = prem > 1e-6 ? (blendedEl / prem) * 100 : null;
                  return (
                    <tr key={l.nodeId}>
                      <td>
                        <span className="mono" style={{ marginRight: 5, color: 'var(--text-muted)' }}>{l.layerCode}</span>
                        {l.label}
                      </td>
                      <td className="num">{fmtMoneyM(prem, 2)}</td>
                      <td className="num">{l.expectedLoss != null ? fmtMoneyM(l.expectedLoss, 3) : '—'}</td>
                      <td className="num">{histBurnElByLayer?.[l.nodeId] != null ? fmtMoneyM(histEl, 3) : '—'}</td>
                      <td className="num">{fitRow ? fmtMoneyM(parEl, 3) : '—'}</td>
                      <td className="num">
                        <input
                          type="number"
                          min={0}
                          max={100}
                          step={5}
                          aria-label={`Cat model weight for ${l.label}`}
                          value={w.cat}
                          onChange={(e) => setW(l.nodeId, 'cat', e.target.value)}
                          style={{ width: 52, textAlign: 'right' }}
                        />
                      </td>
                      <td className="num">
                        <input
                          type="number"
                          min={0}
                          max={100}
                          step={5}
                          aria-label={`Historical burn weight for ${l.label}`}
                          value={w.hist}
                          onChange={(e) => setW(l.nodeId, 'hist', e.target.value)}
                          style={{ width: 52, textAlign: 'right' }}
                        />
                      </td>
                      <td className="num">
                        <input
                          type="number"
                          min={0}
                          max={100}
                          step={5}
                          aria-label={`Pareto weight for ${l.label}`}
                          value={w.pareto}
                          onChange={(e) => setW(l.nodeId, 'pareto', e.target.value)}
                          style={{ width: 52, textAlign: 'right' }}
                        />
                      </td>
                      <td className="num" style={{ fontWeight: 600, color: 'var(--accent)' }}>
                        {fmtMoneyM(blendedEl, 3)}
                      </td>
                      <td className="num" style={{ fontWeight: 600 }}>
                        {blendedLr != null ? fmtPct(blendedLr, 1) : '—'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
