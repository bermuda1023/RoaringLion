// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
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

afterEach(() => cleanup());

describe('uplift table', () => {
  it('starts collapsed and hides house-view notes under region rows', () => {
    const rows = upliftRowsFromSource(
      [
        { region: 'US-FL', peril: 'WS', regionPeril: 'US-FL-WS' },
        { region: 'US-TX', peril: 'WS', regionPeril: 'US-TX-WS' },
      ],
      [
        {
          regionPerilKey: 'US-FL-WS',
          flatSeverityFactor: 1.1,
          curvePoints: [],
          additiveLoad: 0,
          note: 'FL Wind house view: +10% demand surge + working-layer severity curve uplift',
        },
        {
          regionPerilKey: 'US-TX-WS',
          flatSeverityFactor: 1.06,
          curvePoints: [],
          additiveLoad: 0,
          note: 'TX coastal exposure growth load',
        },
      ],
    );
    render(
      <UpliftTable
        rows={rows}
        dirty={false}
        saving={false}
        error={null}
        onChange={() => undefined}
        onSave={() => undefined}
      />,
    );

    const toggle = screen.getByRole('button', { name: 'House uplift by region and peril' });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByTestId('uplift-row-US-FL-WS')).toBeNull();
    expect(screen.queryByText(/demand surge/)).toBeNull();
    expect(screen.queryByText(/coastal exposure growth load/)).toBeNull();
    expect(screen.queryByText(/Each row is a region and peril/)).toBeNull();

    fireEvent.click(toggle);

    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const florida = screen.getByTestId('uplift-row-US-FL-WS');
    const texas = screen.getByTestId('uplift-row-US-TX-WS');
    expect(florida.textContent).toContain('Florida');
    expect(florida.textContent).toContain('US-FL');
    expect(florida.textContent).toContain('Wind');
    expect(florida.textContent).toContain('WS');
    expect(florida.textContent).not.toMatch(/demand surge/);
    expect(texas.textContent).toContain('Texas');
    expect(texas.textContent).toContain('US-TX');
    expect(texas.textContent).not.toMatch(/coastal exposure/);
    expect(screen.getByLabelText('Growth US-FL-WS')).toBeTruthy();
    expect(screen.getByLabelText('ITV US-FL-WS')).toBeTruthy();
    expect(screen.getByLabelText('LAE US-FL-WS')).toBeTruthy();
    expect(screen.queryByText(/Each row is a region and peril/)).toBeNull();

    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByTestId('uplift-row-US-FL-WS')).toBeNull();
  });

  it('shows only the source rows and keeps the three factors separate from the applied product', () => {
    const onSave = vi.fn();
    render(<Harness onSave={onSave} />);
    fireEvent.click(screen.getByRole('button', { name: 'House uplift by region and peril' }));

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

  it('highlights a Pareto-fitted row and keeps the growth factor editable', () => {
    const rows = upliftRowsFromSource(
      [
        { region: 'US-TX', peril: 'WS', regionPeril: 'US-TX-WS' },
        { region: 'US-FL', peril: 'WS', regionPeril: 'US-FL-WS' },
      ],
      [
        {
          regionPerilKey: 'US-TX-WS',
          flatSeverityFactor: 1,
          growthFactor: 1,
          itvLoad: 1,
          leLoad: 1,
          curvePoints: [
            { lossThreshold: 35, factor: 1.2 },
            { lossThreshold: 90, factor: 1.8 },
          ],
          additiveLoad: 0,
          calibrationSource: 'PARETO',
          calibrationMode: 'LAYER_EL',
          frequencyFactor: 0.42,
          note: 'Pareto-fitted layer EL, frequency 0.42×',
        },
        {
          regionPerilKey: 'US-FL-WS',
          flatSeverityFactor: 1.1,
          growthFactor: 1.1,
          itvLoad: 1,
          leLoad: 1,
          curvePoints: [{ lossThreshold: 20, factor: 1.18 }],
          additiveLoad: 0,
          note: 'FL Wind house view: +10% demand surge',
        },
      ],
    );
    const onChange = vi.fn();
    render(
      <UpliftTable rows={rows} dirty={false} saving={false} error={null} onChange={onChange} onSave={() => undefined} />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'House uplift by region and peril' }));

    const texas = screen.getByTestId('uplift-row-US-TX-WS');
    const florida = screen.getByTestId('uplift-row-US-FL-WS');
    expect(texas.className).toContain('uplift-row-pareto');
    expect(texas.textContent).toContain('Pareto-fitted');
    expect(texas.textContent).toContain('1.20–1.80×');
    expect(texas.textContent).toContain('$35m→1.20×');
    expect(texas.textContent).toContain('$90m→1.80×');
    expect(texas.textContent).toContain('frequency 0.42×');
    expect(texas.textContent).not.toMatch(/demand surge/);
    expect(florida.className).not.toContain('uplift-row-pareto');
    expect(florida.textContent).not.toContain('Pareto-fitted');
    expect(florida.textContent).not.toMatch(/demand surge/);
    expect(screen.getByTestId('uplift-applied-US-TX-WS').textContent).toBe('1.0000');

    fireEvent.change(screen.getByLabelText('Growth US-TX-WS'), { target: { value: '1.04' } });
    const updater = onChange.mock.calls[0][0] as (current: UpliftDraftRow[]) => UpliftDraftRow[];
    const next = updater(rows);
    const wind = next.find((row) => row.regionPerilKey === 'US-TX-WS');
    expect(wind?.growthFactor).toBeCloseTo(1.04);
    expect(wind?.calibrationSource).toBe('PARETO');
    expect(wind?.curvePoints).toEqual([
      { lossThreshold: 35, factor: 1.2 },
      { lossThreshold: 90, factor: 1.8 },
    ]);
    expect(wind?.frequencyFactor).toBeCloseTo(0.42);
  });
});
