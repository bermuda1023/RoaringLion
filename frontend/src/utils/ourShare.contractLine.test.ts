import { describe, expect, it } from 'vitest';
import { displayedProgrammeRarc } from './layerRollup';
import { layerOurAmount, layerShare, programmeOurAmount } from './ourShare';

const layer = (params: object, nodeType = 'OCC_XL') => ({ nodeType, params: { occLimit: 100, ...params } });

/** The expected figures are those of backend/app/services/our_share.py for the same deals. */
describe('a layer with no line of its own', () => {
  it('uses the contract line as typed, not the average of the layers', () => {
    const deal = {
      status: 'BOUND',
      signedLine: 0.35,
      contractSignedLine: 0.2,
      graph: { nodes: [layer({}), layer({ placedShare: 0.5 })] },
    };
    expect(layerShare(deal, deal.graph.nodes[0])).toMatchObject({ share: 0.2, basis: 'SIGNED' });
    expect(programmeOurAmount(deal).ourLimit).toBe(70);
  });

  it('uses the contract written line as typed', () => {
    const deal = { status: 'QUOTED', signedLine: null, writtenLine: 0.6, contractSignedLine: null, contractWrittenLine: 0.4 };
    expect(layerShare(deal, layer({}))).toMatchObject({ share: 0.4, basis: 'WRITTEN' });
    expect(layerShare(deal, null)).toMatchObject({ share: 0.6, basis: 'WRITTEN' });
  });

  it('stays at 0 when no layer has a line and the deal was set to 0', () => {
    const deal = (other: object) => ({
      status: 'BOUND',
      signedLine: 0,
      contractSignedLine: 0.3,
      graph: { nodes: [layer({}), layer(other)] },
    });
    expect(layerShare(deal({}), layer({})).share).toBe(0);
    expect(layerShare(deal({ placedShare: 0 }), layer({})).share).toBe(0.3);
  });

  it('weights the rate change by the contract line too', () => {
    const nodes = [layer({ rarcPct: 10 }), layer({ rarcPct: 0, placedShare: 0.3 })];
    expect(displayedProgrammeRarc({ status: 'BOUND', signedLine: 0.2, contractSignedLine: 0.1, graph: { nodes } })).toBe(2.5);
  });
});

describe('100% limit', () => {
  it.each(['QUOTA_SHARE', 'AGG_QUOTA_SHARE'])('%s takes the event cap when there is no aggregate cap', (kind) => {
    const limit = (params: object) => layerOurAmount({ status: 'BOUND' }, { nodeType: kind, params: { placedShare: 0.5, ...params } });
    expect(limit({ eventCap: 40 })).toMatchObject({ limit100: 40, ourLimit: 20 });
    expect(limit({ eventCap: 40, aggCap: 60 })).toMatchObject({ limit100: 60, ourLimit: 30 });
    expect(limit({})).toMatchObject({ limit100: null, ourLimit: null });
  });
});
