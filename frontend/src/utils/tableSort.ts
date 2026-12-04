export type SortDir = 'asc' | 'desc';

export interface TableSort {
  column: string;
  dir: SortDir;
}

export type SortValue = string | number | boolean | null | undefined;

/** First click sorts ascending. A second click on the same column reverses it. */
export function toggleSort(current: TableSort | null, column: string): TableSort {
  if (current?.column === column) {
    return { column, dir: current.dir === 'asc' ? 'desc' : 'asc' };
  }
  return { column, dir: 'asc' };
}

function isBlank(value: SortValue): boolean {
  return value == null || value === '';
}

/** Blanks stay last in both directions. Equal values compare as 0 so the caller can keep the original order. */
export function compareSortValues(a: SortValue, b: SortValue, dir: SortDir): number {
  const aBlank = isBlank(a);
  const bBlank = isBlank(b);
  if (aBlank && bBlank) return 0;
  if (aBlank) return 1;
  if (bBlank) return -1;
  let cmp = 0;
  if (typeof a === 'number' && typeof b === 'number') cmp = a - b;
  else if (typeof a === 'boolean' && typeof b === 'boolean') cmp = Number(a) - Number(b);
  else cmp = String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: 'base' });
  return dir === 'asc' ? cmp : -cmp;
}

/** Stable sort. `value` is read once per row; a null sort returns a shallow copy. */
export function sortBy<T>(
  rows: readonly T[],
  sort: TableSort | null,
  value: (row: T, column: string) => SortValue,
): T[] {
  if (!sort) return [...rows];
  return rows
    .map((row, index) => ({ row, index }))
    .sort((a, b) => {
      const cmp = compareSortValues(value(a.row, sort.column), value(b.row, sort.column), sort.dir);
      return cmp !== 0 ? cmp : a.index - b.index;
    })
    .map((item) => item.row);
}
