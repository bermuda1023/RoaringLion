// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CurveShiftingMethodology } from './CurveShiftingMethodology';
import { SimSetReshaperCard } from './SimSetReshaperCard';
import type { SimSetDetail } from '../api/client';

const SAMPLE_SIM_SETS: SimSetDetail[] = [
  {
    simSetId: 'sim-ind-1',
    name: 'Background Industry Loss Catalog',
    sourceFormat: 'SYNTHETIC',
    eventCatalogId: 'SYNTH_CAT_V1',
    numTrials: 10000,
    totalEvents: 48000,
    expectedAnnualLoss: 32.5,
    regionPerils: ['US-FL-WS', 'US-CA-EQ', 'US-SCS-CS'],
    contentHash: 'abcdef1234567890',
    currency: 'USD',
    parquetPath: '/data/sim-ind-1.parquet',
    isIndustryCatalog: true,
  },
];

afterEach(() => cleanup());

describe('CurveShiftingMethodology', () => {
  it('renders all curve shifting sections, worked aggregate example, and SVG figures', () => {
    const onClose = vi.fn();
    render(<CurveShiftingMethodology onClose={onClose} />);
    expect(screen.getByTestId('curve-shifting-methodology')).toBeTruthy();
    expect(screen.getByText(/Curve Shifting & YELT Reshaping — Methodology/i)).toBeTruthy();
    expect(screen.getByText(/Piecewise Severity Uplift/i)).toBeTruthy();
    expect(screen.getByText(/Clustered \(Negative Binomial/i)).toBeTruthy();
    expect(screen.getAllByText(/Year-Block Resampling/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/Two-Way OEP vs. AEP Exceedance Targeting/i)).toBeTruthy();
    expect(document.querySelectorAll('svg').length).toBe(3);

    fireEvent.click(screen.getByRole('button', { name: /← Back/i }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe('SimSetReshaperCard', () => {
  it('supports Frequency Mode, Dispersion, AEP targets, and opens Method page', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          simSetId: 'sim-ind-1',
          regionPerilKey: 'US-FL-WS',
          isIndustryCatalog: true,
          unitLabel: '$B',
          frequencyMode: 'NEGATIVE_BINOMIAL',
          beforeAal: 14.2,
          afterAal: 21.8,
          beforeEvents: 6000,
          afterEvents: 9200,
          beforeMultiEventYrPct: 12.4,
          afterMultiEventYrPct: 24.8,
          beforeAepOep10yr: 1.18,
          afterAepOep10yr: 1.44,
          curve: [
            { returnPeriod: 5, beforeOep: 20, afterOep: 22, beforeAep: 24, afterAep: 32 },
            { returnPeriod: 10, beforeOep: 35, afterOep: 38, beforeAep: 41, afterAep: 55 },
          ],
          savedSimSetId: null,
          savedName: null,
          notes: ['Clustered NegBin (1.50×, D=3.0): injected 3,200 events into bursty active years.'],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <SimSetReshaperCard simSets={SAMPLE_SIM_SETS} />
      </QueryClientProvider>,
    );

    // Open discreet Method button and return
    fireEvent.click(screen.getByRole('button', { name: 'Method' }));
    expect(screen.getByTestId('curve-shifting-methodology')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /← Back/i }));
    expect(screen.getByRole('button', { name: /Preview Reshaped Curve/i })).toBeTruthy();

    // Switch to Clustered NegBin and verify Dispersion input appears
    fireEvent.change(screen.getByLabelText('Frequency Mode'), { target: { value: 'NEGATIVE_BINOMIAL' } });
    const dispInput = screen.getByLabelText('Clustering Dispersion');
    fireEvent.change(dispInput, { target: { value: '3.0' } });

    // Add an AEP target and fill it
    fireEvent.click(screen.getByRole('button', { name: '+ Add AEP Target' }));
    fireEvent.change(screen.getByLabelText('AEP target 1 loss'), { target: { value: '55' } });

    // Trigger Preview
    fireEvent.click(screen.getByRole('button', { name: /Preview Reshaped Curve/i }));

    await waitFor(() => {
      expect(screen.getByText(/Multi-Event Yrs/i)).toBeTruthy();
      expect(screen.getByText(/24\.8%/)).toBeTruthy();
      expect(screen.getByText(/1\.44×/)).toBeTruthy();
    });

    const callBody = JSON.parse(String(fetchSpy.mock.calls[0]?.[1]?.body ?? '{}'));
    expect(callBody.frequencyMode).toBe('NEGATIVE_BINOMIAL');
    expect(callBody.clusteringDispersion).toBe(3);
    expect(callBody.aepTargets).toEqual([{ returnPeriod: 5, targetLoss: 55 }]);

    fetchSpy.mockRestore();
  });
});
