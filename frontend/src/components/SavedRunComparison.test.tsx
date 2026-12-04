// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { SavedOptimizerRun, SavedRunLayer } from '../utils/savedOptimizerRun';
import { SavedRunComparison } from './SavedRunComparison';

function layer(layerKey: string, cedentName: string, deltaShare: number): SavedRunLayer {
  return {
    layerKey,
    programmeId: layerKey,
    layerId: 'L1',
    cedentName,
    programmeName: 'Cat XL',
    layerName: '1st Cat XL',
    direction: 'ASSUMED',
    status: 'BOUND',
    currentShare: 0.4,
    optimalShare: 0.4 + deltaShare,
    deltaShare,
  };
}

function run(id: string, objective: SavedOptimizerRun['objective'], sharpe: number, layers: SavedRunLayer[]): SavedOptimizerRun {
  return {
    runId: id,
    savedAt: id === 'early' ? '2026-12-01T09:00:00Z' : '2026-12-04T15:30:00Z',
    label: id === 'early' ? 'Tail book' : 'Sharpe book',
    objective,
    horizon: 'FORWARD_PLANNING',
    view: 'ADJUSTED',
    fundCapitalM: id === 'early' ? 300 : 450,
    minLineShare: 0.05,
    lockInForceHedges: true,
    retro: {
      enabled: id !== 'early',
      includeAggXl: true,
      includeCatXl: true,
      costOfCapitalPct: 10,
      minPremiumM: null,
      maxPremiumM: null,
      minLayers: null,
      maxLayers: null,
      stackLayers: false,
      minLineShare: 0.5,
      minRolPct: null,
      maxRolPct: null,
    },
    constraints: [
      { kind: 'TVAR', label: '1-in-100 TVaR · all perils', detail: '≤ $95.0m' },
      { kind: 'CEDENT_CAP', label: 'Single cedent', detail: '≤ $85.0m' },
    ],
    selectedPointIndex: 2,
    selectedPointStatus: 'Optimal',
    selectedTargetTvar250M: 80,
    metrics: {
      expectedProfitM: 12.5,
      meanRocPct: 8.2,
      returnOnCollateralPct: 15,
      returnToStdDev: sharpe,
      stdDevM: 4.2,
      tvar100M: 60,
      tvar250M: 90,
      returnToTvar100: 0.21,
      returnToTvar250: 0.14,
      returnToTvar500: 0.11,
      returnToTvar1000: 0.09,
      tvar50M: 40,
      tvar500M: 110,
      tvar1000M: 140,
      var100M: 48,
      var250M: 72,
      deployedCollateralM: 110,
      fundCapitalM: 450,
      capitalUtilizationPct: 24,
      capitalHeadroomM: 340,
      grossPremiumM: 22,
      netPremiumM: 20,
      expectedLossM: 9.5,
      elCapitalRatio: 0.04,
      riskRewardRatio: 0.14,
      retroPremiumM: 1,
      retroExpectedRecoveryM: 0.4,
    },
    layers,
  };
}

const runs = [
  run('early', 'MAX_RETURN_ON_TVAR_100', 1.1, [layer('fl', 'Florida Wind', 0.12), layer('gulf', 'Gulf Coast', -0.08)]),
  run('late', 'MAX_RISK_ADJUSTED_RETURN', 2.4, [layer('fl', 'Florida Wind', 0.04), layer('gulf', 'Gulf Coast', 0.06)]),
];

function renderPanel(overrides?: Partial<Parameters<typeof SavedRunComparison>[0]>) {
  const onSave = vi.fn();
  const onRemove = vi.fn();
  render(
    <SavedRunComparison
      runs={runs}
      loadFailed={false}
      canSave
      saving={false}
      saveError={null}
      onSave={onSave}
      onRemove={onRemove}
      {...overrides}
    />,
  );
  return { onSave, onRemove };
}

describe('SavedRunComparison', () => {
  afterEach(() => cleanup());

  it('lays the runs out as a comparison and keeps its own scroll', () => {
    renderPanel();
    const scroll = screen.getByTestId('saved-run-scroll');
    expect(scroll.style.overflow).toBe('auto');
    expect(scroll.style.maxHeight).toBe('220px');
    expect(screen.getByText('Sharpe book')).toBeTruthy();
    expect(screen.getByText('Tail book')).toBeTruthy();
    expect(screen.getAllByText(/Profit ÷ 1-in-100 TVaR/).length).toBeGreaterThan(0);
    expect(screen.getByText('2.40×')).toBeTruthy();
    expect(screen.getAllByText(/1-in-100 TVaR/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/"layerKey"/)).toBeNull();
    expect(screen.queryByText(/deltaShare/)).toBeNull();
    expect(screen.getByText(/does not change the live book/)).toBeTruthy();

    const table = screen.getByRole('table', { name: 'Saved optimization runs' });
    for (const head of within(table).getAllByRole('columnheader')) {
      expect(within(head).getByRole('button')).toBeTruthy();
    }
  });

  it('sorts every saved-run column from its header', () => {
    renderPanel();
    const table = screen.getByRole('table', { name: 'Saved optimization runs' });
    fireEvent.click(within(table).getByRole('button', { name: /^Fund/ }));
    fireEvent.click(within(table).getByRole('button', { name: /^Fund/ }));
    const byFund = within(table).getAllByRole('row').slice(1).map((row) => within(row).getByText(/book/).textContent);
    expect(byFund[0]).toBe('Sharpe book');
    fireEvent.click(within(table).getByRole('button', { name: /^Sharpe/ }));
    fireEvent.click(within(table).getByRole('button', { name: /^Sharpe/ }));
    const bySharpe = within(table).getAllByRole('row').slice(1).map((row) => within(row).getByText(/book/).textContent);
    expect(bySharpe[0]).toBe('Sharpe book');
  });

  it('marks a layer up in every run as beneficial and a layer that moves both ways as mixed', () => {
    renderPanel();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select Tail book' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select Sharpe book' }));

    const themeScroll = screen.getByTestId('saved-run-theme-scroll');
    expect(themeScroll.style.overflow).toBe('auto');
    expect(themeScroll.style.maxHeight).toBe('260px');
    const themeTable = screen.getByRole('table', { name: 'Layers that move together' });
    for (const head of within(themeTable).getAllByRole('columnheader')) {
      expect(within(head).getByRole('button')).toBeTruthy();
    }

    const summary = screen.getByTestId('saved-run-theme-summary');
    expect(summary.textContent).toContain('2 runs');
    expect(summary.textContent).toContain('Profit ÷ 1-in-100 TVaR');
    expect(summary.textContent).toContain('Profit − λ × TVaR');
    expect(summary.textContent).toContain('1 beneficial');
    expect(summary.textContent).toContain('1 mixed');

    const florida = screen.getByTestId('theme-row-fl');
    expect(within(florida).getByText('Beneficial')).toBeTruthy();
    expect(within(florida).getByText('2')).toBeTruthy();
    expect(within(florida).getByText('+8.0%')).toBeTruthy();
    expect(florida.textContent).toContain('Profit ÷ 1-in-100 TVaR');
    expect(florida.textContent).toContain('Profit − λ × TVaR');

    const gulf = screen.getByTestId('theme-row-gulf');
    expect(within(gulf).getByText('Mixed')).toBeTruthy();

    fireEvent.click(within(themeTable).getByRole('button', { name: /Typical/ }));
    const order = within(themeTable)
      .getAllByRole('row')
      .slice(1)
      .map((row) => row.getAttribute('data-testid'));
    expect(order[0]).toBe('theme-row-gulf');
  });

  it('saves the name that was typed and can remove a run', () => {
    const { onSave, onRemove } = renderPanel();
    fireEvent.change(screen.getByRole('textbox', { name: 'Saved run name' }), { target: { value: 'December book' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save this point' }));
    expect(onSave).toHaveBeenCalledWith('December book');
    fireEvent.click(screen.getByRole('button', { name: 'Remove Sharpe book' }));
    expect(onRemove).toHaveBeenCalledWith('late');
  });

  it('asks for a solved point before saving', () => {
    const { onSave } = renderPanel({ canSave: false });
    expect((screen.getByRole('button', { name: 'Save this point' }) as HTMLButtonElement).disabled).toBe(true);
    expect(onSave).not.toHaveBeenCalled();
  });
});
