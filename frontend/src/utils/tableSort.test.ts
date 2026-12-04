import { describe, expect, it } from 'vitest';
import { compareSortValues, sortBy, toggleSort } from './tableSort';

describe('tableSort', () => {
  it('sorts ascending on the first click and reverses on the second', () => {
    expect(toggleSort(null, 'limit')).toEqual({ column: 'limit', dir: 'asc' });
    expect(toggleSort({ column: 'limit', dir: 'asc' }, 'limit')).toEqual({ column: 'limit', dir: 'desc' });
    expect(toggleSort({ column: 'limit', dir: 'desc' }, 'el')).toEqual({ column: 'el', dir: 'asc' });
  });

  it('keeps blanks last in both directions and stays stable', () => {
    const rows = [
      { name: 'b', n: 2 },
      { name: 'a', n: null as number | null },
      { name: 'c', n: 2 },
      { name: 'd', n: 1 },
    ];
    const asc = sortBy(rows, { column: 'n', dir: 'asc' }, (row) => row.n);
    expect(asc.map((row) => row.name)).toEqual(['d', 'b', 'c', 'a']);
    const desc = sortBy(rows, { column: 'n', dir: 'desc' }, (row) => row.n);
    expect(desc.map((row) => row.name)).toEqual(['b', 'c', 'd', 'a']);
    expect(compareSortValues('', null, 'asc')).toBe(0);
  });
});
