// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LayerStatusBadge } from './DealStatusBadge';

afterEach(cleanup);

describe('LayerStatusBadge', () => {
  it('keeps an unbought planned hedge as a candidate', () => {
    render(<LayerStatusBadge status="PLANNED" direction="EXTERNAL_RETRO" />);
    expect(screen.getByText('HEDGE CANDIDATE')).toBeTruthy();
    expect(screen.queryByText('Proposed hedge')).toBeNull();
    expect(screen.queryByText('PLANNED')).toBeNull();
  });

  it('labels a bought synthetic in the results list without calling it bound', () => {
    render(<LayerStatusBadge status="PLANNED" direction="EXTERNAL_RETRO" proposed />);
    expect(screen.getByText('Proposed hedge')).toBeTruthy();
    expect(screen.queryByText('HEDGE CANDIDATE')).toBeNull();
    expect(screen.queryByText('BOUND')).toBeNull();
    expect(screen.queryByText('PLANNED')).toBeNull();
  });

  it('leaves a bound hedge labeled as held, even if a caller sets proposed', () => {
    render(<LayerStatusBadge status="BOUND" direction="EXTERNAL_RETRO" proposed />);
    expect(screen.getByText('HEDGE')).toBeTruthy();
    expect(screen.getByText('BOUND')).toBeTruthy();
    expect(screen.queryByText('Proposed hedge')).toBeNull();
    expect(screen.queryByText('HEDGE CANDIDATE')).toBeNull();
  });
});
