// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AllocationAndBranches } from './AllocationAndBranches';

vi.mock('../api/client', () => ({
  fetchJson: vi.fn(async () => []),
  postJson: vi.fn(async () => ({ waterfall: {}, layers: [], retroCostConservationError: 0 })),
}));

vi.mock('../components/RetroMarketCurveChart', () => ({
  RetroMarketCurveChart: ({ title }: { title: string }) => <div>{title}</div>,
}));

describe('Retro market curves', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  it('shows a separate curve for aggregate XL and catastrophe XL', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <AllocationAndBranches />
      </QueryClientProvider>,
    );
    expect(screen.getByText('Aggregate XL')).toBeTruthy();
    expect(screen.getByText('Catastrophe XL')).toBeTruthy();
    expect(screen.getByText(/rate on line vs loss on line/i)).toBeTruthy();
  });
});
