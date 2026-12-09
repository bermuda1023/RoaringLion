// County hurricane loss from wind-band area fractions (ExposureEclipse state/damageAssumptions.ts).
//   custom: each Saffir-Simpson slice of the county uses that category's mean ± SD damage ratio.
//   pcs:    the backend prices each county's 10 mph mix on the PCS-calibrated curve and the
//           empirical holdout factors give the range.

export type DamageModel = 'custom' | 'pcs';
export type SshwsKey = '0' | '1' | '2' | '3' | '4' | '5';
export type SshwsAssumptions = Record<SshwsKey, { mean: number; sd: number }>;

export const SSHWS_KEYS: SshwsKey[] = ['0', '1', '2', '3', '4', '5'];
export const SSHWS_LABEL: Record<SshwsKey, string> = {
  '0': 'TS',
  '1': 'Cat 1',
  '2': 'Cat 2',
  '3': 'Cat 3',
  '4': 'Cat 4',
  '5': 'Cat 5',
};

// Trained on the wind-dominant PCS events (ExposureEclipse DEFAULTS), percent of TIV.
export const DEFAULT_SSHWS: SshwsAssumptions = {
  '0': { mean: 0.04, sd: 0.06 },
  '1': { mean: 1.4, sd: 2.3 },
  '2': { mean: 2.4, sd: 1.7 },
  '3': { mean: 4.3, sd: 4.2 },
  '4': { mean: 14.2, sd: 7.5 },
  '5': { mean: 27.3, sd: 14.5 },
};

export interface WindBand {
  category: number;
  areaFraction: number;
  maxWindKt: number;
}

export interface LossBand {
  mean: number;
  low: number;
  high: number;
}

export function customCountyLoss(
  tivM: number,
  bands: WindBand[],
  exposedFraction: number,
  assumptions: SshwsAssumptions,
): LossBand {
  const base = tivM * Math.max(0, Math.min(1, exposedFraction));
  let mean = 0;
  let low = 0;
  let high = 0;
  for (const b of bands) {
    if (b.category < 0 || b.areaFraction <= 0) continue;
    const a = assumptions[String(b.category) as SshwsKey] ?? { mean: 0, sd: 0 };
    const dr = Math.max(0, Math.min(1, a.mean / 100));
    const sd = Math.max(0, a.sd / 100);
    const slice = base * b.areaFraction;
    mean += slice * dr;
    low += slice * Math.max(0, dr - sd);
    high += slice * Math.min(1, dr + sd);
  }
  return { mean, low, high };
}

export function pcsCountyLoss(
  pcsLossAtFullM: number,
  tivM: number,
  exposedFraction: number,
  panelBand: { lowFactor: number | null; highFactor: number | null },
): LossBand {
  const scale = Math.max(0, Math.min(1, exposedFraction));
  const mean = pcsLossAtFullM * scale;
  return {
    mean,
    low: mean * (panelBand.lowFactor ?? 0.6),
    high: Math.min(tivM * scale, mean * (panelBand.highFactor ?? 1.8)),
  };
}

/** The slice that covers most of the county (not the hottest point). */
export function representativeBand(bands: WindBand[]): WindBand | null {
  const live = bands.filter((b) => b.category >= 0 && b.areaFraction >= 0.005);
  if (!live.length) return null;
  return live.reduce((best, b) => (b.areaFraction > best.areaFraction ? b : best));
}

/**
 * Largest-remainder (Hamilton) integer rounding for wind-band area fractions so
 * displayed percentages always sum cleanly to 100% (or the rounded total of fractions).
 */
export function roundBandPercents(bands: WindBand[]): number[] {
  if (!bands.length) return [];
  const raw = bands.map((b) => Math.max(0, b.areaFraction) * 100);
  const target = Math.round(raw.reduce((acc, v) => acc + v, 0));
  const floors = raw.map((v) => Math.floor(v));
  let remainder = target - floors.reduce((acc, v) => acc + v, 0);
  if (remainder > 0) {
    const order = raw
      .map((v, idx) => ({ idx, frac: v - floors[idx]! }))
      .sort((a, b) => b.frac - a.frac || a.idx - b.idx);
    for (let i = 0; i < remainder && i < order.length; i++) {
      floors[order[i]!.idx]! += 1;
    }
  } else if (remainder < 0) {
    const order = raw
      .map((v, idx) => ({ idx, frac: v - floors[idx]! }))
      .sort((a, b) => a.frac - b.frac || a.idx - b.idx);
    for (let i = 0; i < -remainder && i < order.length; i++) {
      if (floors[order[i]!.idx]! > 0) floors[order[i]!.idx]! -= 1;
    }
  }
  return floors;
}

import { fetchPreference, persistPreference } from '../api/preferences';

export const SSHWS_PREF_KEY = 'sshws-assumptions';

export function sanitizeSshws(raw: unknown): SshwsAssumptions {
  const out = { ...DEFAULT_SSHWS };
  if (!raw || typeof raw !== 'object') return out;
  const parsed = raw as Partial<SshwsAssumptions>;
  for (const k of SSHWS_KEYS) {
    const v = parsed[k];
    if (v && Number.isFinite(v.mean) && Number.isFinite(v.sd)) {
      out[k] = { mean: v.mean, sd: v.sd };
    }
  }
  return out;
}

export function loadSshws(): SshwsAssumptions {
  return { ...DEFAULT_SSHWS };
}

export async function fetchSshws(): Promise<SshwsAssumptions> {
  const saved = await fetchPreference<Partial<SshwsAssumptions>>(SSHWS_PREF_KEY);
  return sanitizeSshws(saved);
}

export function saveSshws(a: SshwsAssumptions): void {
  void persistPreference(SSHWS_PREF_KEY, a);
}
