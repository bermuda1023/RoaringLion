// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import type { GraphSpec, NodeViewMetrics, PricingEconomics } from '../types/contracts';
import { PricingOutputPanel } from './OutputNodePanels';

const graph: GraphSpec = {
  graphId: 'g',
  name: 'g',
  version: 1,
  currency: 'USD',
  nodes: [
    { nodeId: 'px', nodeType: 'PRICING_OUTPUT', label: 'Pricing', params: { contractId: 'owner', layerNodeId: 'lyr' }, position: { x: 0, y: 0 } },
  ],
  edges: [],
  contentHash: 'test',
};

const metrics = (currency?: string): NodeViewMetrics => ({
  nodeId: 'px', nodeLabel: 'Pricing', nodeType: 'PRICING_OUTPUT', view: 'ADJUSTED', currency: 'USD',
  el: 5.13, sd: 0, maxOcc: 0, maxYear: 0, expectedRip: 0, elr: 0.2, epPoints: [],
  pricing: {
    source: 'LINKED', currency, contractId: 'owner', contractCode: '', contractName: 'Owner', layerNodeId: 'lyr', layerLabel: 'A',
    premium: 8, writtenLine: 0.25, signedLine: 0.25, ourPremium: 2, brokeragePct: 0.07, brokerage: 0.14, netPremium: 1.86,
    expectedLoss: 4.04, expectedRip: 0, expectedProfit: -2.18, tvar250: 0,
  } as PricingEconomics,
});

const text = () => screen.getByTestId('pricing-output-panel').textContent ?? '';

describe('pricing output panel, layer owned by a deal in another currency', () => {
  afterEach(() => cleanup());

  it('shows the price block in the currency it states and the modelled loss in the model currency', () => {
    render(<PricingOutputPanel node={graph.nodes[0]} graph={graph} adjusted={metrics('GBP')} />);
    expect(text()).toContain('GBP 8.00m');
    expect(text()).toContain('GBP 2.00m');
    expect(text()).toContain('GBP 2.18m');
    expect(text()).toContain('EL $5.13m');
    expect(text()).not.toContain('$8.00m');
  });

  it('falls back to the node currency for a block with none', () => {
    render(<PricingOutputPanel node={graph.nodes[0]} graph={graph} adjusted={metrics('')} />);
    expect(text()).toContain('$8.00m');
    expect(text()).toContain('$2.00m');
  });
});
