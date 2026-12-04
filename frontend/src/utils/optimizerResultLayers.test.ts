import { describe, expect, it } from 'vitest';
import {
  RECOMMENDED_HEDGE_SHARE,
  frontierContributionLabels,
  frontierResultByLayer,
  frontierResultLayers,
  includeInFrontierResults,
  isProposedSyntheticHedge,
  isSyntheticHedgeCandidate,
} from './optimizerResultLayers';

interface Row {
  layerKey: string;
  layerName: string;
  currentShare: number;
  optimalShare: number;
}

function row(partial: Partial<Row> & Pick<Row, 'layerKey'>): Row {
  return {
    layerName: partial.layerName ?? partial.layerKey,
    currentShare: partial.currentShare ?? 0,
    optimalShare: partial.optimalShare ?? 0,
    ...partial,
  };
}

const SHARED_NAME = 'Retro Cat XL 25 xs 30.0';

describe('frontier result membership', () => {
  const book = [
    row({ layerKey: 'prog-farmers::L1', layerName: '1st Cat XL', currentShare: 0.5, optimalShare: 0.75 }),
    row({ layerKey: 'prog-unwind::L1', layerName: 'Cat XL', currentShare: 0.4, optimalShare: 0 }),
    row({ layerKey: 'prog-dormant::L1', layerName: 'Cat XL', currentShare: 0, optimalShare: 0 }),
    row({
      layerKey: 'prog-held-retro::L1',
      layerName: 'In-force UNL Retro',
      currentShare: 1,
      optimalShare: 0,
    }),
    row({
      layerKey: 'prog-steady-retro::L1',
      layerName: 'Steady UNL Retro',
      currentShare: 0.6,
      optimalShare: 0.6,
    }),
  ];

  const menu = [
    row({ layerKey: 'retro-mkt-occurrence-25-xs-30.0', layerName: SHARED_NAME, optimalShare: 0.5 }),
    row({ layerKey: 'retro-mkt-aggregate-25-xs-30.0', layerName: SHARED_NAME, optimalShare: 0 }),
    row({ layerKey: 'retro-mkt-occurrence-10-xs-20.0', layerName: 'Retro Cat XL 10 xs 20.0', optimalShare: 0 }),
    row({
      layerKey: 'retro-mkt-occurrence-5-xs-5.0',
      layerName: 'Retro Cat XL 5 xs 5.0',
      optimalShare: 0.0004,
    }),
    row({ layerKey: 'cand-retro-ilw-fl', layerName: 'Retro FL ILW', optimalShare: 0 }),
  ];

  it('drops zero synthetic candidates and keeps the purchase, the book, and hedge reductions', () => {
    const kept = frontierResultLayers([...book, ...menu]);
    expect(kept.map((layer) => layer.layerKey)).toEqual([
      'prog-farmers::L1',
      'prog-unwind::L1',
      'prog-dormant::L1',
      'prog-held-retro::L1',
      'prog-steady-retro::L1',
      'retro-mkt-occurrence-25-xs-30.0',
    ]);
  });

  it('judges repeated and colliding names by layer key, not by the label', () => {
    const collidingZero = menu[1];
    const collidingBuy = row({
      layerKey: 'retro-mkt-occurrence-25-xs-30.0',
      layerName: SHARED_NAME,
      optimalShare: 0.2,
    });
    const repeatedZero = menu[2];
    const repeatedBuy = row({
      layerKey: 'retro-mkt-occurrence-10-xs-20.0',
      layerName: 'Retro Cat XL 10 xs 20.0',
      optimalShare: 0.25,
    });
    const originalSameName = row({
      layerKey: 'prog-same-name::L1',
      layerName: SHARED_NAME,
      currentShare: 0.3,
      optimalShare: 0,
    });
    const kept = frontierResultLayers([
      collidingZero,
      collidingBuy,
      repeatedZero,
      repeatedBuy,
      originalSameName,
    ]);
    expect(kept.map((layer) => layer.layerKey)).toEqual([
      'retro-mkt-occurrence-25-xs-30.0',
      'retro-mkt-occurrence-10-xs-20.0',
      'prog-same-name::L1',
    ]);
    expect(kept.filter((layer) => layer.layerName === SHARED_NAME)).toHaveLength(2);
    expect(kept.filter((layer) => layer.layerName === 'Retro Cat XL 10 xs 20.0')).toHaveLength(1);
  });

  it('follows the selected point, so a cover bought on one point is absent on the next', () => {
    const point0 = frontierResultLayers([...book, ...menu]).map((layer) => layer.layerKey);
    const point1Menu = menu.map((layer) => {
      if (layer.layerKey === 'retro-mkt-occurrence-25-xs-30.0') return { ...layer, optimalShare: 0 };
      if (layer.layerKey === 'cand-retro-ilw-fl') return { ...layer, optimalShare: 0.2 };
      if (layer.layerKey === 'retro-mkt-occurrence-10-xs-20.0') return { ...layer, optimalShare: 0.8 };
      return layer;
    });
    const point1 = frontierResultLayers([...book, ...point1Menu]).map((layer) => layer.layerKey);
    expect(point0).toContain('retro-mkt-occurrence-25-xs-30.0');
    expect(point0).not.toContain('cand-retro-ilw-fl');
    expect(point1).not.toContain('retro-mkt-occurrence-25-xs-30.0');
    expect(point1).toEqual([
      ...book.map((layer) => layer.layerKey),
      'retro-mkt-occurrence-10-xs-20.0',
      'cand-retro-ilw-fl',
    ]);
  });

  it('keeps a market key that already has a held line, including a cut to zero', () => {
    const held = row({
      layerKey: 'retro-mkt-occurrence-50-xs-10.0',
      layerName: SHARED_NAME,
      currentShare: 0.8,
      optimalShare: 0,
    });
    expect(includeInFrontierResults(held)).toBe(true);
    expect(includeInFrontierResults({ ...held, currentShare: RECOMMENDED_HEDGE_SHARE })).toBe(false);
  });

  it('marks only a strictly positive synthetic as a proposal', () => {
    expect(isProposedSyntheticHedge(menu[0])).toBe(true);
    expect(isProposedSyntheticHedge(menu[1])).toBe(false);
    expect(isProposedSyntheticHedge(menu[3])).toBe(false);
    expect(isProposedSyntheticHedge(menu[4])).toBe(false);
    expect(
      isProposedSyntheticHedge(row({ layerKey: 'retro-mkt-occurrence-8-xs-12.0', optimalShare: RECOMMENDED_HEDGE_SHARE })),
    ).toBe(false);
    expect(
      isProposedSyntheticHedge(
        row({ layerKey: 'retro-mkt-occurrence-50-xs-10.0', currentShare: 0.8, optimalShare: 0 }),
      ),
    ).toBe(false);
    expect(isProposedSyntheticHedge(book[0])).toBe(false);
    expect(isProposedSyntheticHedge(book[3])).toBe(false);
  });

  it('uses the solver purchase cutoff and leaves the source vector untouched', () => {
    const source = [
      row({ layerKey: 'retro-mkt-occurrence-8-xs-12.0', optimalShare: RECOMMENDED_HEDGE_SHARE }),
      row({ layerKey: 'retro-mkt-occurrence-9-xs-12.0', optimalShare: RECOMMENDED_HEDGE_SHARE + 1e-6 }),
      row({ layerKey: 'cand-retro-ilw-fl', optimalShare: 0 }),
    ];
    const snapshot = source.map((layer) => ({ ...layer }));
    expect(frontierResultLayers(source).map((layer) => layer.layerKey)).toEqual([
      'retro-mkt-occurrence-9-xs-12.0',
    ]);
    expect(source).toEqual(snapshot);
    expect(isSyntheticHedgeCandidate({ layerKey: 'prog-farmers::L1' })).toBe(false);
    expect(isSyntheticHedgeCandidate({ layerKey: 'cand-retro-ilw-fl' })).toBe(true);
  });

  it('keeps contribution series for the results list when names collide', () => {
    const layers = [
      row({
        layerKey: 'prog-farmers::L1',
        layerName: 'Cat XL',
        currentShare: 0.5,
        optimalShare: 0,
      }),
      row({
        layerKey: 'retro-mkt-occurrence-10-xs-20.0',
        layerName: SHARED_NAME,
        optimalShare: 0,
      }),
      row({
        layerKey: 'retro-mkt-aggregate-10-xs-20.0',
        layerName: SHARED_NAME,
        optimalShare: 0.4,
      }),
    ].map((layer, index) => ({
      ...layer,
      cedentName: index === 0 ? 'Farmers Group' : 'Retro Market',
    }));
    expect(frontierContributionLabels(layers)).toEqual([
      'Cat XL',
      `Retro Market · ${SHARED_NAME}`,
      `Retro Market · ${SHARED_NAME} (retro-mkt-aggregate-10-xs-20.0)`,
    ]);
    const byLayer = {
      'Cat XL': 12,
      [`Retro Market · ${SHARED_NAME}`]: 0,
      [`Retro Market · ${SHARED_NAME} (retro-mkt-aggregate-10-xs-20.0)`]: 4,
      'Retro Cat XL 5 xs 5.0': 9,
    };
    expect(frontierResultByLayer(layers, byLayer)).toEqual({
      'Cat XL': 12,
      [`Retro Market · ${SHARED_NAME} (retro-mkt-aggregate-10-xs-20.0)`]: 4,
    });
  });
});
