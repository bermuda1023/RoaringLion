import type { ProgrammeDeal } from '../types/contracts';

const MAX_FUZZY_GAP = 4;
const WORD_SEP = /[\s\-_/.·:+()]+/;

function isWordBoundary(text: string, index: number): boolean {
  if (index === 0) return true;
  return WORD_SEP.test(text[index - 1]);
}

function stripSeparators(text: string): string {
  return text.replace(/[\s\-_/.·:+()]+/g, '');
}

/**
 * Matches `token` against `rawField` using contiguous/prefix checks first, then a
 * bounded-gap ordered subsequence (where each next char is within MAX_FUZZY_GAP chars
 * or at a word boundary). This rule is strictly prefix-monotonic: if `token + c` matches,
 * `token` always matches too, so typing more characters never grows the result list.
 *
 * Returns a positive score on match, or 0 when there is no match.
 */
export function matchTokenInField(rawToken: string, rawField: string, weight = 1): number {
  const token = rawToken.toLowerCase();
  const field = rawField.toLowerCase().trim();
  if (!token || !field) return 0;

  if (field === token) return 1200 * weight;
  if (field.startsWith(token)) return 1000 * weight;

  // Word-prefix match (e.g. "wind" in "US Wind Tower", "group" in "Farmers Group")
  const words = field.split(WORD_SEP).filter(Boolean);
  if (words.some((w) => w === token)) return 920 * weight;
  if (words.some((w) => w.startsWith(token))) return 850 * weight;

  // Contiguous substring match
  const subIdx = field.indexOf(token);
  if (subIdx !== -1) {
    return (720 - Math.min(subIdx, 60)) * weight;
  }

  // Separator-stripped contiguous substring (e.g. "usflws" matches "US-FL-WS")
  const compactToken = stripSeparators(token);
  const compactField = stripSeparators(field);
  if (compactToken.length > 0) {
    if (compactField.startsWith(compactToken)) return 780 * weight;
    const compactIdx = compactField.indexOf(compactToken);
    if (compactIdx !== -1) return (660 - Math.min(compactIdx, 60)) * weight;
  }

  // Bounded-gap fuzzy subsequence + word-initial acronym DP
  // dp[j] = best score ending at field[j] for token[0..i]
  const m = token.length;
  const n = field.length;
  if (m > n) return 0;

  let prevIdx: number[] = [];
  let prevScore: number[] = [];

  for (let j = 0; j < n; j++) {
    if (field[j] === token[0]) {
      prevIdx.push(j);
      prevScore.push(isWordBoundary(field, j) ? 40 : 15);
    }
  }
  if (prevIdx.length === 0) return 0;

  for (let i = 1; i < m; i++) {
    const ch = token[i];
    const nextIdx: number[] = [];
    const nextScore: number[] = [];

    for (let j = 0; j < n; j++) {
      if (field[j] !== ch) continue;
      const boundary = isWordBoundary(field, j);
      let best = -Infinity;

      for (let k = 0; k < prevIdx.length; k++) {
        const p = prevIdx[k];
        if (p >= j) break;
        const gap = j - p - 1;
        if (gap <= MAX_FUZZY_GAP || boundary) {
          const bonus = gap === 0 ? 30 : boundary ? 25 : Math.max(2, 16 - gap * 3);
          const candidate = prevScore[k] + bonus;
          if (candidate > best) best = candidate;
        }
      }

      if (best > -Infinity) {
        nextIdx.push(j);
        nextScore.push(best);
      }
    }

    if (nextIdx.length === 0) return 0;
    prevIdx = nextIdx;
    prevScore = nextScore;
  }

  const maxDp = Math.max(...prevScore);
  return Math.min(500, 180 + maxDp) * weight;
}

function searchableFields(p: ProgrammeDeal): { text: string; weight: number }[] {
  const fields: { text: string | undefined; weight: number }[] = [
    { text: p.cedentName, weight: 1.4 },
    { text: p.programmeName, weight: 1.3 },
    { text: `${p.cedentName} ${p.programmeName}`, weight: 1.25 },
    { text: p.programmeId, weight: 1.15 },
    { text: p.renewalPeriod, weight: 1.0 },
    { text: String(p.treatyYear), weight: 1.0 },
    { text: p.status, weight: 0.85 },
    { text: p.office, weight: 0.85 },
    { text: p.broker, weight: 0.85 },
    { text: p.underwriter, weight: 0.8 },
    { text: p.structure, weight: 0.85 },
    { text: p.instrument, weight: 0.8 },
  ];
  for (const rp of p.regionPerils ?? []) {
    fields.push({ text: rp, weight: 0.95 });
  }
  return fields.filter((f): f is { text: string; weight: number } => Boolean(f.text && f.text.trim()));
}

/**
 * Fuzzy-searches programmes across cedent, programme name, ID, year/fund, perils, broker,
 * office, and status. Returns an empty array when the query is blank so no companies are
 * listed until the user starts typing, and narrows monotonically as more characters are typed.
 */
export function fuzzySearchProgrammes<T extends ProgrammeDeal>(
  programmes: readonly T[],
  rawQuery: string,
  limit = 12,
): T[] {
  const trimmed = rawQuery.trim();
  if (!trimmed || programmes.length === 0) return [];

  const tokens = trimmed.toLowerCase().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return [];

  const scored: { programme: T; score: number }[] = [];

  for (const programme of programmes) {
    const fields = searchableFields(programme);
    let totalScore = 0;
    let allMatched = true;

    for (const token of tokens) {
      let bestTokenScore = 0;
      for (const field of fields) {
        const s = matchTokenInField(token, field.text, field.weight);
        if (s > bestTokenScore) bestTokenScore = s;
      }
      if (bestTokenScore <= 0) {
        allMatched = false;
        break;
      }
      totalScore += bestTokenScore;
    }

    if (allMatched) {
      scored.push({ programme, score: totalScore });
    }
  }

  scored.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    const cedentCmp = a.programme.cedentName.localeCompare(b.programme.cedentName);
    if (cedentCmp !== 0) return cedentCmp;
    if (b.programme.treatyYear !== a.programme.treatyYear) {
      return b.programme.treatyYear - a.programme.treatyYear;
    }
    return a.programme.programmeName.localeCompare(b.programme.programmeName);
  });

  return limit > 0 ? scored.slice(0, limit).map((s) => s.programme) : scored.map((s) => s.programme);
}
