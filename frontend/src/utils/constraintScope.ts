/**
 * Peril and region choices for an optimizer constraint.
 *
 * The keys are the region-peril catalogue the structuring filters and the
 * optimizer already share (the synthetic loss set, and the structuring list).
 * Labels are the ones the exposure workbench already shows for those codes.
 * An empty region is the whole peril.
 */

export const BOOK_REGION_PERILS = [
  'US-FL-WS',
  'US-TX-WS',
  'US-SE-WS',
  'US-CA-EQ',
  'JP-KANTO-EQ',
  'EU-DE-WS',
  'US-NE-WS',
  'US-PNW-EQ',
  'US-MW-CS',
  'US-CA-WF',
  'JP-TY-WS',
  'AU-QLD-WS',
  'US-NE-WT',
] as const;

const REGION_LABEL: Record<string, string> = {
  'US-FL': 'US-FL · Florida',
  'US-TX': 'US-TX · Texas / Gulf',
  'US-SE': 'US-SE · US Southeast',
  'US-NE': 'US-NE · US Northeast',
  'US-CA': 'US-CA · California',
  'US-PNW': 'US-PNW · Pacific NW',
  'US-MW': 'US-MW · US Midwest',
  'EU-DE': 'EU-DE · Europe',
  'JP-TY': 'JP-TY · Japan Wind',
  'JP-KANTO': 'JP-KANTO · Japan Kanto',
  'AU-QLD': 'AU-QLD · Australia QLD',
};

/** Same peril names the exposure workbench and the structuring filter already use. */
const PERIL_LABEL: Record<string, string> = {
  WS: 'WS · Hurricane / Windstorm',
  EQ: 'EQ · Earthquake',
  CS: 'CS · Convective Storm',
  WF: 'WF · Wildfire',
  WT: 'WT · Winterstorm',
  FL: 'FL · Flood',
  FR: 'FR · Fire',
  TR: 'TR · Terrorism',
};

export type TailMeasure = 'TVAR' | 'VAR';
export type TailBasis = 'AEP' | 'OEP';

export interface CodedOption {
  code: string;
  label: string;
}

export function splitRegionPeril(key: string): { region: string; peril: string } | null {
  const at = key.lastIndexOf('-');
  if (at <= 0) return null;
  const region = key.slice(0, at);
  const peril = key.slice(at + 1);
  if (!region || !peril) return null;
  return { region, peril };
}

function uniqueSorted(codes: string[]): string[] {
  return [...new Set(codes)].sort();
}

export function bookRegions(): CodedOption[] {
  const codes = uniqueSorted(
    BOOK_REGION_PERILS.map((key) => splitRegionPeril(key)?.region).filter((code): code is string => Boolean(code)),
  );
  return codes.map((code) => ({ code, label: REGION_LABEL[code] ?? code }));
}

export function bookPerils(): CodedOption[] {
  const codes = uniqueSorted(
    BOOK_REGION_PERILS.map((key) => splitRegionPeril(key)?.peril).filter((code): code is string => Boolean(code)),
  );
  return codes.map((code) => ({ code, label: PERIL_LABEL[code] ?? code }));
}

export const CONSTRAINT_REGIONS = bookRegions();
export const CONSTRAINT_PERILS = bookPerils();

export function basisPhrase(basis: TailBasis | undefined): string {
  // The solver's OEP adds up each layer's own largest event. It is not the book's largest event.
  return basis === 'OEP' ? 'OEP sum of layer largest events' : 'AEP full-year total';
}

export function measureWord(measure: TailMeasure | undefined): string {
  return measure === 'VAR' ? 'VaR' : 'TVaR';
}

/** Active measure and basis, for the constraint row. */
export function tailConstraintLabel(measure: TailMeasure | undefined, basis: TailBasis | undefined): string {
  const namedBasis = basis === 'OEP' ? 'OEP' : 'AEP';
  return `${namedBasis} ${measureWord(measure)} · ${basisPhrase(basis)}`;
}

export function scopeKey(peril: string, region: string): string {
  if (peril && region) return `${region}-${peril}`;
  return '';
}
