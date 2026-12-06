// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { UpliftTable } from './UpliftTable';
import { upliftRowsFromSource, type UpliftDraftRow } from '../utils/upliftRows';

function Harness({ onSave }: { onSave: (rows: UpliftDraftRow[]) => void }) {
  const [rows, setRows] = useState(() =>
    upliftRowsFromSource(
      [
        { region: 'JP-TY', peril: 'WS', regionPeril: 'JP-TY-WS' },
        { region: 'JP-KANTO', peril: 'EQ', regionPeril: 'JP-KANTO-EQ' },
        { region: 'US-FL', peril: 'WS', regionPeril: 'US-FL-WS' },
      ].slice(0, 2),
      [],
    ),
  );
  const [dirty, setDirty] = useState(false);
  return (
    <UpliftTable
      rows={rows}
      dirty={dirty}
      saving={false}
      error={null}
      onChange={(update) => {
        setRows(update);
        setDirty(true);
      }}
      onSave={() => onSave(rows)}
    />
  );
}

describe('uplift table', () => {
  it('shows only the source rows and keeps the three factors separate from the applied product', () => {
    const onSave = vi.fn();
    render(<Harness onSave={onSave} />);

    expect(screen.getByTestId('uplift-row-JP-TY-WS')).toBeTruthy();
    expect(screen.getByTestId('uplift-row-JP-KANTO-EQ')).toBeTruthy();
    expect(screen.queryByTestId('uplift-row-US-FL-WS')).toBeNull();
    expect(screen.getByTestId('uplift-row-JP-TY-WS').textContent).toContain('Japan');
    expect(screen.getByTestId('uplift-row-JP-TY-WS').textContent).toContain('Wind');
    expect(screen.getByTestId('uplift-row-JP-KANTO-EQ').textContent).toContain('Quake');
    expect(screen.getByTestId('uplift-applied-JP-TY-WS').textContent).toBe('1.0000');

    fireEvent.change(screen.getByLabelText('Growth JP-TY-WS'), { target: { value: '1.04' } });
    fireEvent.change(screen.getByLabelText('ITV JP-TY-WS'), { target: { value: '1.10' } });
    expect(screen.getByRole('columnheader', { name: 'LAE' })).toBeTruthy();
    expect(screen.queryByRole('columnheader', { name: 'LE' })).toBeNull();

    fireEvent.change(screen.getByLabelText('LAE JP-TY-WS'), { target: { value: '1.05' } });

    expect(screen.getByTestId('uplift-applied-JP-TY-WS').textContent).toBe((1.04 * 1.1 * 1.05).toFixed(4));
    expect(screen.getByLabelText('Growth JP-KANTO-EQ')).toHaveProperty('value', '1');

    fireEvent.click(screen.getByRole('button', { name: 'Save uplift' }));
    expect(onSave).toHaveBeenCalledTimes(1);
    const [saved] = onSave.mock.calls[0] as [UpliftDraftRow[]];
    const wind = saved.find((row) => row.regionPerilKey === 'JP-TY-WS');
    expect(wind?.growthFactor).toBeCloseTo(1.04);
    expect(wind?.itvLoad).toBeCloseTo(1.1);
    expect(wind?.leLoad).toBeCloseTo(1.05);
  });
});
