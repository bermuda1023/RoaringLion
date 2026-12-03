// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from './App';
import { api, fetchJson } from './api/client';
import type { HealthStatus } from './types/contracts';

vi.mock('./pages/PortfolioOptimizer', () => ({
  PortfolioOptimizer: () => <div data-testid="optimizer-page" />,
}));

vi.mock('./api/client', () => ({
  API_BASE: '',
  fetchJson: vi.fn(),
  api: {
    listProgrammes: vi.fn(),
    getBenchmarks: vi.fn(),
    listManifests: vi.fn(),
    checkStaleness: vi.fn(),
  },
}));

function renderApp() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <App />
    </QueryClientProvider>,
  );
}

function setSidebarBox(el: HTMLElement, scrollHeight: number, clientHeight: number) {
  Object.defineProperty(el, 'scrollHeight', { configurable: true, get: () => scrollHeight });
  Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => clientHeight });
}

beforeEach(() => {
  window.location.hash = '#optimizer';
  window.localStorage.clear();
  vi.mocked(api.listProgrammes).mockResolvedValue([]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('Kraken sidebar', () => {
  it('hides the scrollbar when the menu fits and shows it only when the menu overflows', async () => {
    vi.mocked(fetchJson).mockResolvedValue({
      status: 'ok',
      programmesLoaded: 0,
      optimizerCompute: { cpuCores: 1, memoryGb: 2 },
    } satisfies HealthStatus);

    renderApp();
    const sidebar = await screen.findByTestId('kraken-sidebar');
    await screen.findByTestId('optimizer-compute');

    // jsdom lays nothing out, so the box reports 0×0 until a test sets it.
    // Equal content and viewport means the menu fits.
    setSidebarBox(sidebar, 600, 600);
    window.dispatchEvent(new Event('resize'));
    await waitFor(() => expect(sidebar.getAttribute('data-overflow')).toBe('false'));
    expect(getComputedStyle(sidebar).scrollbarWidth).toBe('none');

    // A single subpixel does not count as overflow.
    setSidebarBox(sidebar, 601, 600);
    window.dispatchEvent(new Event('resize'));
    await waitFor(() => expect(sidebar.getAttribute('data-overflow')).toBe('false'));
    expect(getComputedStyle(sidebar).scrollbarWidth).toBe('none');

    setSidebarBox(sidebar, 900, 600);
    window.dispatchEvent(new Event('resize'));
    await waitFor(() => expect(sidebar.getAttribute('data-overflow')).toBe('true'));
    expect(getComputedStyle(sidebar).scrollbarWidth).toBe('thin');

    setSidebarBox(sidebar, 400, 600);
    window.dispatchEvent(new Event('resize'));
    await waitFor(() => expect(sidebar.getAttribute('data-overflow')).toBe('false'));
    expect(getComputedStyle(sidebar).scrollbarWidth).toBe('none');
  });

  it('shows the cores and memory reported by the health API', async () => {
    vi.mocked(fetchJson).mockResolvedValue({
      status: 'ok',
      programmesLoaded: 0,
      optimizerCompute: { cpuCores: 8, memoryGb: 16 },
    } satisfies HealthStatus);

    renderApp();
    const status = await screen.findByTestId('sidebar-status');
    await screen.findByText('Systems online');
    expect(status.textContent).toContain('Systems online');
    const compute = await screen.findByTestId('optimizer-compute');
    expect(compute.textContent).toContain('8 cores');
    expect(compute.textContent).toContain('16 GB');
    expect(compute.textContent).not.toContain('1 core');
  });

  it('shows the API host capacity when health reports 1 core and 2 GB', async () => {
    vi.mocked(fetchJson).mockResolvedValue({
      status: 'ok',
      programmesLoaded: 0,
      optimizerCompute: { cpuCores: 1, memoryGb: 2 },
    } satisfies HealthStatus);

    renderApp();
    const compute = await screen.findByTestId('optimizer-compute');
    expect(screen.getByTestId('sidebar-status').textContent).toContain('Systems online');
    expect(compute.textContent).toContain('1 core');
    expect(compute.textContent).toContain('2 GB');
    expect(compute.textContent).not.toContain('8 cores');
    expect(compute.textContent).not.toContain('16 GB');
  });

  it('leaves the capacity off the status line when health does not send it', async () => {
    vi.mocked(fetchJson).mockResolvedValue({ status: 'ok', programmesLoaded: 0 } satisfies HealthStatus);

    renderApp();
    expect((await screen.findByText('Systems online')).textContent).toContain('Systems online');
    expect(screen.queryByTestId('optimizer-compute')).toBeNull();
  });
});
