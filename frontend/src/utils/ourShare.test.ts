import { describe, expect, it } from 'vitest';
import { layersLeftOutOfDealTotal, previewDealStatusChange, programmeOurAmount } from './ourShare';

describe('programmeOurAmount', () => {
  it('sums placed shares on a bound programme and keeps a real zero', () => {
    const total = programmeOurAmount({
      status: 'BOUND',
      signedLine: 0.5,
      writtenLine: 1,
      limit: 30,
      depositPremium: 4,
      graph: {
        nodes: [
          { nodeType: 'OCC_XL', params: { occLimit: 10, depositPremium: 1, placedShare: 0.25, status: 'BOUND' } },
          { nodeType: 'OCC_XL', params: { occLimit: 20, depositPremium: 3, placedShare: 0, status: 'BOUND' } },
        ],
      },
    });
    expect(total.ourLimit).toBe(2.5);
    expect(total.ourPremium).toBe(0.25);
    expect(total.share).toBeNull();
  });

  it('uses the estimated signed line when a quoted deal has one', () => {
    const total = programmeOurAmount({
      status: 'QUOTED',
      signedLine: null,
      estimatedSignedLine: 0.1,
      writtenLine: 0.4,
      graph: { nodes: [{ nodeType: 'OCC_XL', params: { occLimit: 50, depositPremium: 8, placedShare: null } }] },
    });
    expect(total.basis).toBe('ESTIMATED_SIGNED');
    expect(total.ourLimit).toBe(5);
    expect(total.ourPremium).toBe(0.8);
  });

  it('uses a positive signed line before the written line', () => {
    const total = programmeOurAmount({
      status: 'QUOTED',
      signedLine: 0.2,
      writtenLine: 1,
      graph: { nodes: [{ nodeType: 'AGG_XL', params: { aggLimit: 40, depositPremium: 6 } }] },
    });
    expect(total.ourLimit).toBe(8);
    expect(total.ourPremium).toBe(1.2);
  });

  it('does not invent a 100% share when no line is stored', () => {
    const total = programmeOurAmount({
      status: 'SUBMISSION',
      signedLine: null,
      estimatedSignedLine: null,
      writtenLine: null,
      limit: 25,
      depositPremium: 4,
      graph: { nodes: [{ nodeType: 'OCC_XL', params: { occLimit: 25 } }] },
    });
    expect(total.ourLimit).toBeNull();
    expect(total.ourPremium).toBeNull();
  });

  it('derives a surplus share 100% limit from lines times retention', () => {
    const total = programmeOurAmount({
      status: 'BOUND',
      signedLine: 0.25,
      graph: {
        nodes: [{ nodeType: 'SURPLUS_SHARE', params: { retentionLine: 25, numLines: 4, depositPremium: 3, placedShare: 0.25, status: 'BOUND' } }],
      },
    });
    expect(total.limit100).toBe(100);
    expect(total.ourLimit).toBe(25);
    expect(total.ourPremium).toBe(0.75);
  });

  it('keeps an explicit surplus limit ahead of lines times retention', () => {
    const total = programmeOurAmount({
      status: 'BOUND',
      signedLine: 1,
      graph: { nodes: [{ nodeType: 'SURPLUS_SHARE', params: { occLimit: 40, retentionLine: 25, numLines: 4, status: 'BOUND' } }] },
    });
    expect(total.limit100).toBe(40);
    expect(total.ourLimit).toBe(40);
  });

  it('ignores a canvas layer that prices another programme', () => {
    const total = programmeOurAmount({
      programmeId: 'prog-2027',
      status: 'BOUND',
      signedLine: 0.5,
      writtenLine: 1,
      limit: 35,
      depositPremium: 7.8,
      graph: {
        nodes: [
          { nodeId: 'lyr-own', nodeType: 'OCC_XL', params: { occLimit: 35, depositPremium: 7.8, placedShare: 0.5, status: 'BOUND' } },
          { nodeId: 'lyr-foreign', nodeType: 'OCC_XL', params: { occLimit: 50, depositPremium: 13.5, placedShare: 1 } },
          { nodeId: 'px-own', nodeType: 'PRICING_OUTPUT', params: { contractId: 'prog-2027', layerNodeId: 'lyr-own' } },
          { nodeId: 'px-foreign', nodeType: 'PRICING_OUTPUT', params: { contractId: 'prog-2026', layerNodeId: 'lyr-2026' } },
        ],
        edges: [
          { source: 'lyr-own', target: 'px-own' },
          { source: 'lyr-foreign', target: 'px-foreign' },
        ],
      },
    });
    expect(total.ourLimit).toBe(17.5);
    expect(total.ourPremium).toBe(3.9);
  });

  it('keeps an own layer that also prices another programme', () => {
    const total = programmeOurAmount({
      programmeId: 'prog-host',
      status: 'BOUND',
      signedLine: 1,
      writtenLine: 1,
      limit: 40,
      depositPremium: 8,
      graph: {
        nodes: [
          { nodeId: 'lyr-own', nodeType: 'OCC_XL', params: { occLimit: 40, depositPremium: 8, placedShare: 1, status: 'BOUND' } },
          { nodeId: 'px-own', nodeType: 'PRICING_OUTPUT', params: { contractId: 'prog-host', layerNodeId: 'lyr-own' } },
          { nodeId: 'px-foreign', nodeType: 'PRICING_OUTPUT', params: { contractId: 'prog-inwards', layerNodeId: 'lyr-inwards' } },
        ],
        edges: [
          { source: 'lyr-own', target: 'px-own' },
          { source: 'lyr-own', target: 'px-foreign' },
        ],
      },
    });
    expect(total.ourLimit).toBe(40);
    expect(total.ourPremium).toBe(8);
  });

  it('scales a programme that has no layers', () => {
    const total = programmeOurAmount({
      status: 'BOUND',
      signedLine: 0.25,
      limit: 20,
      depositPremium: 2,
      graph: { nodes: [] },
    });
    expect(total.ourLimit).toBe(5);
    expect(total.ourPremium).toBe(0.5);
  });

  it('counts only the bound layer once the deal is bound and keeps the other layer visible', () => {
    const deal = {
      status: 'BOUND',
      signedLine: 1,
      graph: {
        nodes: [
          { nodeId: 'L1', nodeType: 'OCC_XL', params: { layerCode: 'L1', labelName: 'Working', occLimit: 20, depositPremium: 4, placedShare: 1, status: 'BOUND' } },
          { nodeId: 'L2', nodeType: 'OCC_XL', params: { layerCode: 'L2', labelName: 'Top', occLimit: 20, depositPremium: 2, placedShare: 1, status: 'FIRM_ORDER' } },
        ],
      },
    };
    const total = programmeOurAmount(deal);
    expect(total.limit100).toBe(20);
    expect(total.premium100).toBe(4);
    expect(total.ourLimit).toBe(20);
    expect(total.ourPremium).toBe(4);
    expect(layersLeftOutOfDealTotal(deal).map((row) => row.label)).toEqual(['L2 Top']);
  });

  it('leaves declined, NTU, and expired layers out before any layer is bound', () => {
    const deal = {
      status: 'QUOTED',
      signedLine: 1,
      graph: {
        nodes: [
          { nodeId: 'L1', nodeType: 'OCC_XL', params: { layerCode: 'L1', occLimit: 20, depositPremium: 4, placedShare: 1, status: 'QUOTED' } },
          { nodeId: 'L2', nodeType: 'OCC_XL', params: { layerCode: 'L2', occLimit: 20, depositPremium: 2, placedShare: 1, status: 'DECLINED' } },
          { nodeId: 'L3', nodeType: 'OCC_XL', params: { layerCode: 'L3', occLimit: 10, depositPremium: 1, placedShare: 1, status: 'NTU' } },
          { nodeId: 'L4', nodeType: 'OCC_XL', params: { layerCode: 'L4', occLimit: 5, depositPremium: 1, placedShare: 1, status: 'EXPIRED' } },
        ],
      },
    };
    const total = programmeOurAmount(deal);
    expect(total.limit100).toBe(20);
    expect(total.premium100).toBe(4);
    expect(layersLeftOutOfDealTotal(deal)).toHaveLength(3);
  });
});

describe('previewDealStatusChange', () => {
  const deal = {
    status: 'QUOTED',
    graph: {
      nodes: [
        { nodeId: 'L1', nodeType: 'OCC_XL', params: { status: 'QUOTED' } },
        { nodeId: 'L2', nodeType: 'OCC_XL', params: { status: 'FIRM_ORDER' } },
        { nodeId: 'L3', nodeType: 'OCC_XL', params: { status: 'DECLINED' } },
        { nodeId: 'L4', nodeType: 'OCC_XL', params: { status: 'BOUND' } },
      ],
    },
  };

  it('counts open layers and leaves closed and bound layers', () => {
    const preview = previewDealStatusChange(deal, 'AUTHORIZED');
    expect(preview.changing).toBe(2);
    expect(preview.refused).toBe(false);
    expect(preview.message).toBe('Saving will change 2 layers to Authorized.');
  });

  it('refuses a closed status while a layer is still bound', () => {
    const preview = previewDealStatusChange(deal, 'DECLINED');
    expect(preview.refused).toBe(true);
    expect(preview.changing).toBe(0);
    expect(preview.message).toMatch(/still Bound/);
  });

  it('counts bound layers when leaving Bound for an open status', () => {
    const preview = previewDealStatusChange({ ...deal, status: 'BOUND' }, 'QUOTED');
    expect(preview.refused).toBe(false);
    expect(preview.changing).toBe(2);
    expect(preview.message).toBe('Saving will change 2 layers to Quoted.');
  });
});
