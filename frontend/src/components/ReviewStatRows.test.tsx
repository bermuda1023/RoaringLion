// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { NodeViewMetrics } from '../types/contracts';
import { contributionLines, ReviewStatRows, type ReviewStatRow } from './ReviewStatRows';

afterEach(() => cleanup());

function metrics(partial: Partial<NodeViewMetrics> & Pick<NodeViewMetrics, 'nodeId' | 'view'>): NodeViewMetrics {
  return {
    nodeLabel: 'Layer A',
    nodeType: 'OCC_XL',
    currency: 'USD',
    el: 1,
    sd: 0,
    maxOcc: 0,
    maxYear: 0,
    expectedRip: 0,
    epPoints: [],
    ...partial,
  };
}

function row(unadj: NodeViewMetrics['contributions'], adj: NodeViewMetrics['contributions']): ReviewStatRow {
  return {
    u: metrics({ nodeId: 'lyr-a', view: 'UNADJUSTED', el: 1, contributions: unadj }),
    a: metrics({ nodeId: 'lyr-a', view: 'ADJUSTED', el: 1.5, contributions: adj }),
    deltaPct: 50,
    tvar250: 4,
    layerCode: 'L1',
  };
}

function renderRows(rows: ReviewStatRow[]) {
  return render(
    <table>
      <tbody>
        <ReviewStatRows rows={rows} selectedNodeId={null} onSelect={() => {}} emptyMessage="Nothing in this list." />
      </tbody>
    </table>,
  );
}

describe('contributionLines', () => {
  it('hides a single region-peril contributor', () => {
    expect(contributionLines(
      [{ regionPeril: 'US-FL-WS', el: 1, share: 1 }],
      [{ regionPeril: 'US-FL-WS', el: 1.2, share: 1 }],
    )).toEqual([]);
  });

  it('keeps every region-peril that actually contributes', () => {
    const lines = contributionLines(
      [
        { regionPeril: 'US-FL-WS', el: 0.4, share: 0.4 },
        { regionPeril: 'US-TX-WS', el: 0.6, share: 0.6 },
      ],
      [
        { regionPeril: 'US-FL-WS', el: 0.5, share: 0.3333 },
        { regionPeril: 'JP-KANTO-EQ', el: 1, share: 0.6667 },
      ],
    );
    expect(lines.map((line) => line.regionPeril)).toEqual(['JP-KANTO-EQ', 'US-TX-WS', 'US-FL-WS']);
    expect(lines[0]).toMatchObject({ elU: null, elA: 1, shareA: 0.6667 });
    expect(lines[2]).toMatchObject({ elU: 0.4, elA: 0.5, shareA: 0.3333 });
  });
});

describe('ReviewStatRows', () => {
  it('leaves a single contributor as a plain row', () => {
    renderRows([row(
      [{ regionPeril: 'US-FL-WS', el: 1, share: 1 }],
      [{ regionPeril: 'US-FL-WS', el: 1.2, share: 1 }],
    )]);
    expect(screen.queryByRole('button', { name: /Region and peril contributions/ })).toBeNull();
    expect(screen.queryByTestId('region-peril-contrib')).toBeNull();
  });

  it('expands a layer into its region-peril contributions', () => {
    renderRows([row(
      [
        { regionPeril: 'US-FL-WS', el: 0.4, share: 0.4 },
        { regionPeril: 'US-TX-WS', el: 0.6, share: 0.6 },
      ],
      [
        { regionPeril: 'US-FL-WS', el: 0.5, share: 0.25 },
        { regionPeril: 'US-TX-WS', el: 1.5, share: 0.75 },
      ],
    )]);

    const toggle = screen.getByRole('button', { name: 'Region and peril contributions for Layer A' });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(screen.queryByTestId('region-peril-contrib')).toBeNull();

    fireEvent.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const breakdown = screen.getByTestId('region-peril-breakdown-lyr-a');
    const contrib = screen.getAllByTestId('region-peril-contrib');
    expect(contrib.map((node) => node.textContent)).toEqual([
      expect.stringContaining('US-TX-WS'),
      expect.stringContaining('US-FL-WS'),
    ]);
    expect(breakdown.textContent).toContain('$1.500m');
    expect(breakdown.textContent).toContain('$0.400m');
    expect(breakdown.textContent).toContain('75.0%');
    expect(breakdown.textContent).toContain('25.0%');

    fireEvent.click(toggle);
    expect(screen.queryByTestId('region-peril-contrib')).toBeNull();
  });
});
