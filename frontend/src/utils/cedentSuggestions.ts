/**
 * Cedent names already stored on other programmes.
 * A suggestion is an exact stored string. A different spelling is a different cedent.
 * Programme name, year, and structure are not part of the match.
 */
export function cedentNameSuggestions(storedNames: readonly string[], typed: string): string[] {
  const query = typed.trim().toLowerCase();
  if (!query) return [];

  const unique: string[] = [];
  const seen = new Set<string>();
  for (const name of storedNames) {
    if (!name.trim() || seen.has(name)) continue;
    seen.add(name);
    unique.push(name);
  }

  return unique
    .filter((name) => name !== typed && name.toLowerCase().startsWith(query))
    .sort((a, b) => a.localeCompare(b, undefined, { sensitivity: 'base' }));
}
