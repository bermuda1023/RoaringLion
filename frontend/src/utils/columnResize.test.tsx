// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { Fragment, useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SortableTh } from '../components/SortableTh';
import { MIN_COLUMN_WIDTH } from './columnResize';
import { sortBy, type TableSort } from './tableSort';

function Grid({ rows }: { rows: { name: string; limit: number; child: string }[] }) {
  const [sort, setSort] = useState<TableSort | null>(null);
  const sorted = sortBy(rows, sort, (row, column) => (column === 'limit' ? row.limit : row.name));
  return (
    <table>
      <thead>
        <tr>
          <SortableTh column="name" sort={sort} onSort={(column) => setSort((current) => (
            current?.column === column
              ? { column, dir: current.dir === 'asc' ? 'desc' : 'asc' }
              : { column, dir: 'asc' }
          ))}>
            Name
          </SortableTh>
          <SortableTh column="limit" sort={sort} onSort={(column) => setSort((current) => (
            current?.column === column
              ? { column, dir: current.dir === 'asc' ? 'desc' : 'asc' }
              : { column, dir: 'asc' }
          ))} className="num">
            Limit
          </SortableTh>
          <SortableTh column="toggle" sort={sort} onSort={() => undefined} sortable={false} resizable={false}>
            {''}
          </SortableTh>
        </tr>
      </thead>
      <tbody>
        {sorted.map((row) => (
          <Fragment key={row.name}>
            <tr>
              <td>{row.name}</td>
              <td>{row.limit}</td>
              <td />
            </tr>
            <tr>
              <td colSpan={3}>{row.child}</td>
            </tr>
          </Fragment>
        ))}
      </tbody>
    </table>
  );
}

describe('column resize', () => {
  afterEach(() => cleanup());

  it('drags a header wider, keeps the sibling locked, and resets on a second double-click', () => {
    const rect = (width: number) => ({
      width,
      height: 24,
      top: 0,
      left: 0,
      bottom: 24,
      right: width,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    const spy = viWidth();
    spy.mockImplementation(function mockRect(this: Element) {
      const inline = (this as HTMLElement).style?.width;
      const parsed = inline ? Number.parseFloat(inline) : NaN;
      if (Number.isFinite(parsed) && parsed > 0) return rect(parsed) as DOMRect;
      return rect(this.getAttribute('data-col') === 'limit' ? 80 : 120) as DOMRect;
    });

    render(<Grid rows={[{ name: 'B', limit: 2, child: 'b-layer' }, { name: 'A', limit: 1, child: 'a-layer' }]} />);
    const handle = screen.getByRole('separator', { name: 'Resize Limit column' });
    fireEvent.mouseDown(handle, { clientX: 80 });
    act(() => {
      window.dispatchEvent(new MouseEvent('mousemove', { clientX: 140 }));
      window.dispatchEvent(new MouseEvent('mouseup'));
    });
    const limit = screen.getByRole('columnheader', { name: /Limit/ });
    const name = screen.getByRole('columnheader', { name: /Name/ });
    expect(limit.style.width).toBe(`${80 + 60}px`);
    expect(name.style.width).toBe('120px');
    expect(document.querySelector('table')?.style.getPropertyValue('--rl-col-sum')).not.toBe('');

    fireEvent.doubleClick(handle);
    fireEvent.doubleClick(handle);
    expect(limit.style.width).toBe('');
    expect(document.querySelector('table')?.style.getPropertyValue('--rl-col-sum')).toBe('');
    spy.mockRestore();
  });

  it('nudges with the keyboard and does not resize a utility column', () => {
    render(<Grid rows={[{ name: 'A', limit: 1, child: 'a-layer' }]} />);
    expect(screen.queryByRole('separator', { name: 'Resize toggle column' })).toBeNull();
    const handle = screen.getByRole('separator', { name: 'Resize Name column' });
    const spy = viWidth();
    spy.mockImplementation(() => ({ width: 100, height: 20, top: 0, left: 0, bottom: 20, right: 100, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect);
    fireEvent.keyDown(handle, { key: 'ArrowLeft' });
    const name = screen.getByRole('columnheader', { name: /Name/ });
    expect(Number.parseFloat(name.style.width)).toBeGreaterThanOrEqual(MIN_COLUMN_WIDTH);
    expect(Number.parseFloat(name.style.width)).toBeLessThan(100);
    spy.mockRestore();
  });

  it('sorts parent rows and keeps each child attached', () => {
    render(<Grid rows={[{ name: 'B', limit: 2, child: 'b-layer' }, { name: 'A', limit: 1, child: 'a-layer' }]} />);
    fireEvent.click(screen.getByRole('button', { name: 'Name' }));
    const text = document.querySelector('tbody')?.textContent ?? '';
    expect(text.indexOf('A')).toBeLessThan(text.indexOf('a-layer'));
    expect(text.indexOf('a-layer')).toBeLessThan(text.indexOf('B'));
    expect(text.indexOf('B')).toBeLessThan(text.indexOf('b-layer'));
  });
});

function viWidth() {
  return vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect');
}
