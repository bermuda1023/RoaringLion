// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ContractManager } from '../pages/ContractManager';
import { ContractLayersEditor, type ContractLayer } from './ContractLayersEditor';

vi.mock('echarts', () => ({ init: () => ({ setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn() }) }));

const layer = (n: number, over: Partial<ContractLayer> = {}): ContractLayer => ({
  nodeId: `n${n}`,
  layerCode: `L${n}`,
  label: `Layer ${n}`,
  name: `Layer ${n}`,
  nodeType: 'OCC_XL',
  limit: 100,
  attachment: 100 * n,
  depositPremium: 10,
  rol: 0.1,
  reinstatements: 1,
  ripRate: 1,
  writtenLine: 0.5,
  estimatedSignedLine: null,
  signedLine: null,
  ourLimit: 50,
  ourPremium: 5,
  ourShare: 0.5,
  brokeragePct: 0.1,
  ourNetPremium: 4.5,
  rarcPct: null,
  editable: ['limit', 'depositPremium', 'writtenLine', 'estimatedSignedLine', 'signedLine'],
  terms: null,
  autoLabel: true,
  ...over,
});

/** The editor on a deal. `programme` is what GET /api/programmes/{id} answers. */
async function open(layers: ContractLayer[], deal: { status?: string; signed?: number; estimated?: number | null; programme?: object } = {}) {
  window.localStorage.clear();
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => ({
      ok: true,
      json: async () => (url.endsWith('/layers') ? layers : url.includes('/api/programmes/p1') && !url.includes('blends') ? (deal.programme ?? {}) : []),
    })),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ContractLayersEditor
        programmeId="p1"
        currency="USD"
        dealStatus={deal.status ?? 'QUOTED'}
        dealSignedLine={deal.signed ?? 0}
        dealEstimatedLine={deal.estimated ?? null}
        onSaved={() => undefined}
      />
    </QueryClientProvider>,
  );
  await screen.findByLabelText('Signed line for Layer 1');
  await waitFor(() => expect(client.getQueryData(['programmes', 'p1', 'version'])).toBeTruthy());
}

const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
/** Our limit of each layer row, then of the total row. */
const ourLimits = () => screen.getAllByTitle('Our limit').map((cell) => cell.textContent);
const totalSigned = () => screen.getByTestId('total-sign-line').textContent;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('the line in use while typing', () => {
  it('shows a signed total of 0 when nothing is signed, beside our limit at the written line', async () => {
    await open([layer(1), layer(2)]);
    expect(ourLimits()).toEqual(['$50.0m', '$50.0m', '$100.0m']);
    expect(totalSigned()).toBe('0');
  });

  it('weights the signed total by limit', async () => {
    await open([layer(1, { limit: 300, signedLine: 0.4, ourShare: 0.4 }), layer(2, { estimatedSignedLine: 0.2, ourShare: 0.2 })], { signed: 0.3 });
    expect(totalSigned()).toBe('30');
  });

  it('a line typed on one layer leaves an unsigned layer on its written line; 0% signs at 0% and blank unsigns', async () => {
    await open([layer(1), layer(2), layer(3, { estimatedSignedLine: 0.3, ourShare: 0.3 })]);
    type('Signed line for Layer 1', '20');
    expect(ourLimits()).toEqual(['$20.0m', '$50.0m', '$30.0m', '$100.0m']);
    type('Signed line for Layer 1', '0');
    expect(ourLimits()).toEqual(['$0.0m', '$50.0m', '$30.0m', '$80.0m']);
    type('Signed line for Layer 1', '');
    expect(ourLimits()).toEqual(['$50.0m', '$50.0m', '$30.0m', '$130.0m']);
  });

  it('unsigning the only signed layer (clearing to blank) leaves every layer on its written line', async () => {
    await open([layer(1, { signedLine: 0.2, ourShare: 0.2 }), layer(2)], { signed: 0.1 });
    expect(ourLimits()).toEqual(['$20.0m', '$50.0m', '$70.0m']);
    type('Signed line for Layer 1', '');
    expect(ourLimits()).toEqual(['$50.0m', '$50.0m', '$100.0m']);
  });

  it('a layer with no line of its own keeps the contract line as typed', async () => {
    const programme = {
      contractSignedLine: 0,
      contractSignedLineSet: false,
      contractWrittenLine: 0.5,
      graph: {
        nodes: [
          { nodeId: 'n1', nodeType: 'OCC_XL', params: { writtenLine: 0.5 } },
          { nodeId: 'n2', nodeType: 'OCC_XL', params: {} },
        ],
      },
    };
    await open([layer(1), layer(2)], { programme });
    type('Signed line for Layer 1', '20');
    expect(ourLimits()).toEqual(['$20.0m', '$50.0m', '$70.0m']);
  });

  it('a bound deal uses the signed line only', async () => {
    await open([layer(1, { signedLine: 0.2, ourShare: 0.2, estimatedSignedLine: 0.3 }), layer(2, { ourShare: 0 })], { status: 'BOUND', signed: 0.1 });
    type('Signed line for Layer 1', '0');
    expect(ourLimits()).toEqual(['$0.0m', '$0.0m', '$0.0m']);
  });

  it('the expected loss and the technical price move with the line', async () => {
    await open([layer(1, { expectedLoss: 2, expectedRip: 0, technicalPrice: 4, rateAdequacyPct: 125 })]);
    expect(screen.getAllByText('125%')).toHaveLength(2);
    type('Signed line for Layer 1', '25');
    expect(screen.getAllByText('$1.00m')).toHaveLength(2);
    expect(screen.getAllByText('125%')).toHaveLength(2);
  });

  it('a new layer that is not signed shows its written line', async () => {
    await open([layer(1)]);
    fireEvent.click(screen.getByRole('button', { name: '+ Add layer' }));
    const boxes = Array.from(document.querySelectorAll<HTMLInputElement>('input.cell-input.changed'));
    const metric = (name: string) =>
      boxes.find((box) => box.closest('.line-metric')?.querySelector('.line-metric-k')?.textContent === name)!;
    const limit = boxes.find((box) => box.closest('.layer-cluster'))!;
    fireEvent.change(limit, { target: { value: '40' } });
    fireEvent.change(metric('Writ %'), { target: { value: '50' } });
    expect(ourLimits()).toEqual(['$50.0m', '$20.0m', '$50.0m']);
    fireEvent.change(metric('Sign %'), { target: { value: '0' } });
    expect(ourLimits()).toEqual(['$50.0m', '$0.0m', '$50.0m']);
  });

  it('the note names the line in use', async () => {
    await open([layer(1)]);
    expect(screen.getByText(/100% × our line: the signed line, else the estimated signed line, else the written line \(USD\)/)).toBeTruthy();
    cleanup();
    await open([layer(1)], { status: 'BOUND' });
    expect(screen.getByText(/100% × our line: the signed line \(USD\)/)).toBeTruthy();
  });
});

describe('the new-deal form', () => {
  it('shows our premium at the signed line, else at the written line', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => [] })));
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ContractManager onSelectProgramme={() => undefined} />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole('button', { name: '+ New Deal' }));
    const ours = () => Array.from(document.querySelectorAll('.layer-row')).map((row) => /Our (—|\$[\d.]+m)/.exec(row.textContent ?? '')?.[1]);
    const fill = (label: string, value: string, row = 0) =>
      fireEvent.change(screen.getAllByLabelText(label)[row], { target: { value } });
    fill('Limit ($M)', '100');
    fill('ROL (%)', '10');
    expect(ours()).toEqual(['—']);
    fill('Written (%)', '50');
    expect(ours()).toEqual(['$5.00m']);
    fill('Signed (%)', '0');
    expect(ours()).toEqual(['$0.00m']);
    fill('Signed (%)', '20');
    expect(ours()).toEqual(['$2.00m']);
    // Another layer is signed; this one is unsigned (blank), so its written line counts.
    fireEvent.click(screen.getByRole('button', { name: '+ Add layer' }));
    fill('Limit ($M)', '100', 1);
    fill('ROL (%)', '10', 1);
    fill('Written (%)', '50', 1);
    expect(ours()).toEqual(['$2.00m', '$5.00m']);
  });
});
