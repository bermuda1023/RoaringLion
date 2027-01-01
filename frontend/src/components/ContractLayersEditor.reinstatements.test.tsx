// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ContractLayersEditor } from './ContractLayersEditor';

describe('add layer form', () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it('asks for reinstatements on an occurrence layer and does not ask on an aggregate one', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => [] })));
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ContractLayersEditor programmeId="prog-new" currency="USD" onSaved={() => undefined} />
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByRole('button', { name: '+ Add layer' }));
    const add = () => screen.getByRole('button', { name: 'Add' });
    expect(add().title).toMatch(/reinstatements must be 0 or more/);
    fireEvent.change(screen.getByLabelText('New layer type'), { target: { value: 'AGG_XL' } });
    expect(add().title).not.toMatch(/reinstatements/);
    expect(add().title).toMatch(/limit must be greater than 0/);
  });
});
