// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ProgrammeRateChange, type RateChangeComparison } from './ProgrammeRateChange';

vi.mock('echarts', () => ({
  init: () => ({
    setOption: vi.fn(),
    resize: vi.fn(),
    dispose: vi.fn(),
  }),
}));

function method(id: string, label: string, rate: number | null, primary = false) {
  return {
    methodId: id,
    label,
    primary,
    usesExpectedLoss: id !== 'same-attachment',
    independentOfUplift: id === 'same-attachment',
    programmeRateChangePct: rate,
    thisYearPremiumM: rate == null ? null : 18,
    theoreticalPremiumM: rate == null ? null : 15,
    premiumGapM: rate == null ? null : 3,
    note: id === 'same-attachment' ? 'Attachment only.' : 'Read on last year.',
    layers: [
      {
        layerId: 'c1',
        label: '1st Cat XL',
        elPct: 20,
        rolPct: 36,
        premiumM: 18,
        theoreticalRolPct: 30,
        theoreticalPremiumM: 15,
        rateChangePct: 20,
        inHeadline: true,
        note: null,
      },
      {
        layerId: 'c3',
        label: 'No loss',
        elPct: null,
        rolPct: 15,
        premiumM: 3,
        theoreticalRolPct: null,
        theoreticalPremiumM: null,
        rateChangePct: null,
        inHeadline: false,
        note: 'No modelled expected loss on this layer.',
      },
    ],
  };
}

const comparison: RateChangeComparison = {
  priorProgrammeId: 'prog-prior',
  priorProgrammeName: 'Tower (2026)',
  priorTreatyYear: 2026,
  currency: 'USD',
  views: {
    ADJUSTED: {
      view: 'ADJUSTED',
      priorLayers: [{ layerId: 'p1', label: 'Prior', elPct: 10, rolPct: 20 }],
      currentLayers: [{ layerId: 'c1', label: '1st Cat XL', elPct: 20, rolPct: 36 }],
      priorCurve: [
        { elPct: 10, rolPct: 20 },
        { elPct: 30, rolPct: 40 },
      ],
      powerCurve: [],
      curveNote: 'Joined last year.',
      methods: [
        method('curve-interpolation', 'Programme curve (EL% vs ROL%)', 20, true),
        method('power-curve', 'Power curve (log EL% vs log ROL%)', 11),
        method('matched-el', 'ROL ratio at the nearest EL%', 8),
        method('same-attachment', 'Premium on line at the same attachment', 5),
      ],
    },
    UNADJUSTED: {
      view: 'UNADJUSTED',
      priorLayers: [{ layerId: 'p1', label: 'Prior', elPct: 8, rolPct: 20 }],
      currentLayers: [{ layerId: 'c1', label: '1st Cat XL', elPct: 16, rolPct: 36 }],
      priorCurve: [
        { elPct: 8, rolPct: 20 },
        { elPct: 24, rolPct: 40 },
      ],
      powerCurve: [],
      curveNote: 'Joined last year.',
      methods: [
        method('curve-interpolation', 'Programme curve (EL% vs ROL%)', 12, true),
        method('power-curve', 'Power curve (log EL% vs log ROL%)', 9),
        method('matched-el', 'ROL ratio at the nearest EL%', 6),
        method('same-attachment', 'Premium on line at the same attachment', 5),
      ],
    },
  },
};

describe('ProgrammeRateChange', () => {
  afterEach(() => cleanup());

  it('shows adjusted and unadjusted prices and labels each method', () => {
    render(<ProgrammeRateChange comparison={comparison} />);
    expect(screen.getByTestId('programme-rate-change')).toBeTruthy();
    expect(screen.getByTestId('rate-change-adjusted-rate').textContent).toBe('+20.00%');
    expect(screen.getByTestId('rate-change-unadjusted-rate').textContent).toBe('+12.00%');
    expect(screen.getByText('After the house uplift')).toBeTruthy();
    expect(screen.getByText('Before the house uplift')).toBeTruthy();
    expect(screen.getByTestId('rate-change-chart')).toBeTruthy();
    expect(screen.getByText('No modelled expected loss on this layer.')).toBeTruthy();

    fireEvent.click(screen.getByTestId('rate-change-unadjusted'));
    expect(screen.getByTestId('rate-change-unadjusted-rate').textContent).toBe('+12.00%');

    fireEvent.click(screen.getByTestId('rate-method-same-attachment'));
    expect(screen.getByTestId('rate-change-method-note').textContent).toContain('Premium on line at the same attachment');
    expect(screen.getByTestId('rate-change-method-note').textContent).toContain('Both views show the same figure.');
    expect(screen.getByTestId('rate-change-adjusted-rate').textContent).toBe('+5.00%');
    expect(screen.getByTestId('rate-change-unadjusted-rate').textContent).toBe('+5.00%');
  });
});
